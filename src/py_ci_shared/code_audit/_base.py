"""(internal) part of py_ci_shared.code_audit; see package __init__ for docs."""

from __future__ import annotations
import logging

import ast
import os
import re
import threading
from fnmatch import fnmatch
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable, Iterable, Iterator
from typing import Optional

from .._core.lockstep import in_step, once_in_step, paced
from .._core.corpus import _prefix_relative, git_ignored, one_path, refuse_unlistable, relative_posix
from .._core.errors import CorpusError
from .._core.markers import marker_texts
from .._core.node_index import child_nodes as child_nodes, walk as walk_nodes  # the scanners take both from here
from .._core.shared_helpers import argument, final_name, constant_of, is_test_path, module_statements, stored_targets
from .._core.source import SourceParseError, SourceReadError, parse_file, parse_source, read_bytes_cached, spelled_out, stat_once, words_of
from .._core.visit_cache import visit_files
from .._core.node_index import dotted_name as dotted_name  # the one copy lives in _core
from .._core import ImportAliases, nodes_of
from .._core.aliases import file_in_tree as file_in_tree  # the scanners look a module up through this module
from .._core.scopes import function_nodes

# Parse trees live in ONE cache, ``_core.source`` (see ``_safe_parse``); this module keeps only the source-line cache below.

# Files whose lines stay split at a time. The scanners go over the files in step and share a file's lines, and splitting a file again costs far less than parsing it, so the
# lines of a whole corpus (hundreds of megabytes on a few thousand files) are never held at once.
_SRC_LINES_CACHE_MAX_FILES = 256
_CACHED_FILES_IN_STEP = 16  # all scanners of a shared pass read a file one after another


# Keyed on (path, mtime_ns, size) and bounded (LRU) like the parse cache once was, for the source TEXT the scanners quote in their snippets: the tree cache
# keeps no line table, so every scanner that wanted a snippet re-read and re-split the whole corpus itself.
_SRC_LINES_CACHE: "OrderedDict[tuple[str, int, int], list[str]]" = OrderedDict()

# Guards both caches: a hit is move_to_end-then-read and a miss is insert-then-evict, and a scan run from a thread
# pool interleaves them (a popitem between another thread's membership test and its read raised KeyError).
_CACHE_LOCK = threading.Lock()


logger = logging.getLogger(__name__)


def clear_parse_cache() -> None:
    """Drop every cached parse tree and cached source text. Call it when a long-lived process is done with a scan."""
    from .._core.source import clear_parse_cache as clear_core_parse_cache

    with _CACHE_LOCK:
        _SRC_LINES_CACHE.clear()
    clear_core_parse_cache()


# --- public types --------------------------------------------------------


# The ONE definition of the severity vocabulary and of its ordering. ``Finding.__post_init__``
# rejects anything outside it, ``severity_rank`` orders it, and the CLI filters on that rank -- so a
# stray literal can no longer make a whole scanner's output invisible (a ``severity="Medium"`` did
# exactly that: it sorted below ``Low`` and every ``--min-severity`` setting dropped it).
SEVERITIES = ("P0", "P1", "P2", "Low")
_SEVERITY_RANK = {name: i for i, name in enumerate(SEVERITIES)}

# An unrecognised severity ranks ABOVE P0, so it renders first and gates everything, instead of
# sorting to the bottom and being filtered away unseen.
UNKNOWN_SEVERITY_RANK = -1


def severity_rank(severity: str) -> int:
    """Sort/filter rank of ``severity``: 0..3 for P0/P1/P2/Low, ``UNKNOWN_SEVERITY_RANK`` otherwise."""
    return _SEVERITY_RANK.get(severity, UNKNOWN_SEVERITY_RANK)


@dataclass(frozen=True)
class Finding:
    """One audit hit.

    ``check`` is the scanner name (``"mutable_default"``,
    ``"late_binding_closure"``, ``"default_via_or"``,
    ``"broad_except_swallow"``).

    ``severity`` follows the project audit convention (P0/P1/P2/Low).

    ``file`` is relative to the audit root; ``line`` is the 1-based
    line number of the offending node. ``snippet`` is the source line
    text (one line, stripped) for context. ``detail`` is a short
    free-text reason.
    """

    check: str
    severity: str
    file: str
    line: int
    snippet: str
    detail: str

    def __post_init__(self) -> None:
        """Reject a severity outside ``SEVERITIES`` at construction, where the stray literal is."""
        if self.severity not in _SEVERITY_RANK:
            raise ValueError(f"Finding.severity must be one of {SEVERITIES}, got {self.severity!r} (check={self.check!r})")

    def as_md_row(self) -> str:
        """Render this finding as one Markdown table row (``| severity | check | file:line | snippet | detail |``), escaping pipe characters in the snippet and detail."""
        snip = self.snippet.replace("|", "\\|")
        detail = self.detail.replace("|", "\\|")
        return f"| {self.severity} | {self.check} | {self.file}:{self.line} | " f"`{snip}` | {detail} |"


# --- helpers -------------------------------------------------------------


_PY_EXTS = (".py",)
_DEFAULT_EXCLUDE_DIRS = frozenset(
    {
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        "env",
        ".env",
        ".tox",
        "build",
        "dist",
        "node_modules",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".idea",
        ".vscode",
        "htmlcov",
        # Hypothesis's local example database: thousands of extensionless `constants` files, each opened for a shebang by every scanner.
        ".hypothesis",
        # `.claude` holds Claude Code's agent worktrees, each a COMPLETE checkout of the repo being audited.
        # Without this, every scanner reports each violation once for the real tree and once more per nested
        # worktree - measured on autopsia with 49 of them, which turned 12 meta-ratchet tests red with findings
        # whose paths all read `<repo>/.claude/worktrees/agent-*/...`. A nested checkout is never the code under
        # audit, and its own tests do not run from here.
        ".claude",
    }
)


# The ONE set of decorator names that count as "this function memoizes its result". Two scanners
# each carried their own, one of them two names long, so widening it after a false positive fixed
# one scanner and left the other reporting the same function.
CACHING_DECORATOR_NAMES = frozenset({"lru_cache", "cache", "cached_property", "cached", "memoize", "once"})


def is_cached(func: "ast.FunctionDef | ast.AsyncFunctionDef", aliases: ImportAliases) -> bool:
    """True if ``func`` carries a decorator that memoizes its result (``@lru_cache``, ``@functools.lru_cache(maxsize=1)``), so repeated calls cost nothing."""
    return any(aliases.is_called(decorator, CACHING_DECORATOR_NAMES) for decorator in func.decorator_list)


def is_locals_or_globals_call(node: ast.expr) -> bool:
    """True for a bare, no-argument ``locals()``/``globals()`` call node."""
    return isinstance(node, ast.Call) and not node.args and not node.keywords and isinstance(node.func, ast.Name) and node.func.id in ("locals", "globals")


def setattr_names(tree: ast.Module) -> "set[str]":
    """The attribute names that ``setattr(anything, "name", value)`` or ``__setattr__`` binds somewhere in *tree*."""
    calls = (call for call in nodes_of(tree, ast.Call) if final_name(call.func) in ("setattr", "__setattr__"))
    # ``super().__setattr__("name", value)`` names no object in front of the name.
    named = (constant_of(argument(call, 0 if final_name(call.func) == "__setattr__" and len(call.args) == 2 else 1), tree) for call in calls)
    return {name.value for name in named if name is not None and isinstance(name.value, str)}


def _is_namespace(node: ast.AST) -> bool:
    """``anything.__dict__`` or ``vars(anything)``: the mapping that holds the attributes of an object."""
    if isinstance(node, ast.Attribute):
        return node.attr == "__dict__"
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "vars" and len(node.args) == 1


def names_put_into_dict(tree: ast.Module) -> "set[str]":
    """The attribute names that *tree* binds in the namespace of an object: ``x.__dict__["name"] = v``, ``vars(x).update(name=v)``, ``.setdefault("name", v)``."""
    keys: "list[Optional[ast.expr]]" = [
        node.slice for node in nodes_of(tree, ast.Subscript) if isinstance(node.ctx, ast.Store) and _is_namespace(node.value)  # type: ignore[misc]
    ]
    names: set[str] = set()
    for call in nodes_of(tree, ast.Call):
        if not isinstance(call.func, ast.Attribute) or call.func.attr not in ("update", "setdefault") or not _is_namespace(call.func.value):
            continue
        if call.func.attr == "setdefault":
            keys += call.args[:1]
        else:
            names.update(keyword.arg for keyword in call.keywords if keyword.arg is not None)
            keys += [key for given in call.args if isinstance(given, ast.Dict) for key in given.keys]
    named = (constant_of(key, tree) for key in keys)
    return names | {name.value for name in named if name is not None and isinstance(name.value, str)}


def module_level_names(tree: "ast.Module | ast.ClassDef") -> "frozenset[str]":
    """Every name bound at module scope, or in the body of a class: assignments, imports, and def/class names.

    Tells a write into a shared module-level structure (``_inflight[key] = ...``) apart from one
    into a function-local (``local_map[key] = ...``).
    """
    names: set[str] = set()
    for node in module_statements(tree.body):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(a.asname if a.asname is not None else a.name.split(".")[0] for a in node.names)
        else:
            targets = [node.target] if isinstance(node, ast.AnnAssign) else stored_targets(node)  # `_lock: Lock` alone declares the name too
            names.update(target.id for target in targets if isinstance(target, ast.Name))
    return frozenset(names)


def is_test_file(path: "Path | str", root: Optional[Path] = None, extra_test_globs: Iterable[str] = ()) -> bool:
    """Whether ``path`` is test code. ONE definition, called from every scanner that needs it.

    True when ``_core.shared_helpers.is_test_path`` says so (either pytest naming convention, a ``conftest.py``,
    a directory component named ``tests``/``test``) OR its name matches one of ``extra_test_globs`` (the escape
    hatch for a project whose tests are named something else, e.g. ``("check_*.py",)``).

    Thirteen scanners each grew their own version of this predicate, with six mutually incompatible
    semantics -- name-prefix only, prefix-or-suffix, prefix-or-``tests``-in-parts, and so on. The
    cost is invisible: a project whose tests live in ``tests/check_pricing.py`` was scanned by some
    of the test-focused catalogue and skipped entirely by the rest, with no error either way, so
    coverage and cleanliness looked identical. Same reason ``_is_excluded`` is one function.

    ``root``, when given, makes the directory test RELATIVE to the scan root: ``Path.parts`` is
    absolute, so a checkout living anywhere beneath a directory named ``tests`` would otherwise
    classify the whole tree, production modules included, as test code. ``str`` paths are taken to
    be root-relative posix paths already.
    """
    if isinstance(path, Path):
        parts = path.parts
        if root is not None:
            try:
                parts = path.relative_to(root).parts
            except ValueError:
                pass
    else:
        parts = tuple(str(path).replace("\\", "/").split("/"))
    if not parts:
        return False
    return is_test_path("/".join(parts)) or any(fnmatch(parts[-1], pattern) for pattern in extra_test_globs)


def _iter_py_files(root: Path, exclude_dirs: frozenset[str]) -> Iterable[Path]:
    """The files of :func:`_walk_py_files`, handed out in step with the other gates of a shared pass (see ``_core.lockstep``)."""
    return paced(_walk_py_files(root, exclude_dirs), lambda path: path)


def each_py_file(root: Path, exclude_dirs: frozenset[str], visit: "Callable[[Path], None]") -> None:
    """Call *visit* for each of the files of :func:`_iter_py_files`; in a shared pass only for those that changed since the last one.

    *visit* is a function in the scanner that adds what it finds to the lists, sets and dictionaries of the scanner, and does not look at what is there: what it
    added for a file is remembered (``_core.visit_cache``). What needs two files is worked out after the call."""
    visit_files(_walk_py_files(root, exclude_dirs), visit, root)


def _walk_py_files(root: Path, exclude_dirs: frozenset[str]) -> "tuple[Path, ...]":
    """The files of :func:`_find_py_files`: one list for all the scanners of a shared pass, looked for again on every call outside of one.

    Eighty scanners that each kept their own list of mlframe's 4,181 modules took 200 MB for it."""
    return once_in_step((_walk_py_files, root, exclude_dirs), lambda: tuple(_find_py_files(root, exclude_dirs)))


def _find_py_files(root: Path, exclude_dirs: frozenset[str]) -> Iterable[Path]:
    """Yield every ``.py`` file under ``root`` in a stable, sorted-by-path order, skipping
    files whose path BELOW ``root`` has a component matching ``exclude_dirs``. Where the root
    itself lives is never a reason to skip anything - see the comment on the check below.
    A file that git ignores is skipped too: a scratch file made the local verdict differ from
    that of CI, which does not have it. A ``root`` that is no folder is an error.

    ``Path.rglob`` iteration order is filesystem-dependent (not guaranteed, and differs
    between platforms/filesystems in practice) -- scanners that compare files pairwise
    (e.g. duplicate_function_body, near_duplicate_function_body) pick whichever file they
    see first as the "reference" and flag the other as the duplicate. Without a stable
    order, which file gets flagged is nondeterministic across machines/CI runners, breaking
    reproducible findings and any test asserting on which file a finding names.
    """
    # A PRUNED ``os.walk``, not ``root.rglob("*")`` + ``p.is_file()`` + a per-file ``_is_excluded``.
    # The old shape descended INTO every excluded directory and rejected its files one at a time,
    # each rejection paying a ``path.resolve()`` -- so a repo carrying nested ``.claude`` worktrees
    # (each a complete checkout) resolved every file of every checkout only to throw it away. This
    # walk never enters them, and everything ``os.walk`` yields is already below ``root``, so no
    # ``resolve()`` is needed to decide exclusion at all. Repeated once per scanner, ~74 times per
    # ``run_all()``: 0.173 s -> 0.006 s over src/pyutilz's 242 files, same 242 paths in the same
    # order. NOT memoised across calls outside a shared pass: a scanner's own test writes a file into a tmp
    # tree and rescans within one process, and a stale file list would silently miss it.
    require_folder(root)
    candidates: dict[str, str] = {}
    above = len(os.fspath(root))
    for dirpath, dirnames, filenames in os.walk(root, onerror=refuse_unlistable(root)):
        dirnames[:] = [d for d in dirnames if d not in exclude_dirs]
        folder = dirpath[above:].replace(os.sep, "/").strip("/")
        for name in filenames:
            path = os.path.join(dirpath, name)
            if name.lower().endswith(_PY_EXTS) or _is_python_script(path, name):
                candidates[f"{folder}/{name}" if folder else name] = path
    ignored = git_ignored(root, candidates)
    yield from map(one_path, sorted((path for name, path in candidates.items() if name not in ignored), key=lambda p: p.replace(os.sep, "/")))


_last_rel: "list[tuple[Optional[Path], Optional[Path], str]]" = [(None, None, "")]


def _rel(py: Path, root: Path) -> str:
    """*py* below *root* with forward slashes: a hundred scanners ask it of the same file one after another, so the last answer is kept."""
    path, base, rel = _last_rel[0]
    if path is not py or base is not root:
        inside = _prefix_relative(os.fspath(py), os.fspath(root))
        rel = py.relative_to(root).as_posix() if inside is None else inside
        _last_rel[0] = (py, root, rel)
    return rel


def require_folder(root: Path) -> None:
    """``CorpusError`` for a *root* that is no folder: a scan of nothing finds nothing, and a moved source folder turned every check off."""
    if not os.path.isdir(root):
        raise CorpusError(f"the code audit has no folder to read at {os.fspath(root)!r}")


def not_ignored(root: Path, paths: Iterable[Path]) -> "list[Path]":
    """*paths* without those that git ignores, for a scanner that walks *root* by itself."""
    names = {relative_posix(path, root): path for path in paths}
    ignored = git_ignored(root, names)
    return [path for name, path in names.items() if name not in ignored]


_SHEBANG_PYTHON = re.compile(rb"^#!.*\bpython[0-9.]*\b")


def _is_python_script(path: str, name: str) -> bool:
    """An extensionless file whose first line is a ``python`` shebang (``bin/deploy``): shipped Python with no suffix to match."""
    if "." in name:
        return False
    try:
        with open(path, "rb") as fh:
            first = fh.readline(256)
    except OSError:
        return False
    return bool(_SHEBANG_PYTHON.match(first.removeprefix(b"\xef\xbb\xbf")))


def _holds_all(py: Path, *texts: str) -> bool:
    """Whether the source holds each of *texts* in any case. For a rule about SQL: most files hold none, and
    putting their strings together to see that is the dear part."""
    source = spelled_out(parse_source(py)[0]).lower()
    return all(text in source for text in texts)


def _words(py: Path, tree: ast.Module) -> "frozenset[str]":
    """Every word of the file *tree* was parsed from: a rule whose names are not among them has nothing to look for there."""
    return words_of(tree, parse_source(py)[0])


def _safe_parse(path: Path) -> Optional[ast.Module]:
    """The tree of ``path`` from the one process-wide parse cache (``_core.source.parse_source``), or None when the file cannot be read, decoded or parsed.

    Decoding is the interpreter's own (BOM, PEP 263 cookie), so a file saved with a BOM parses here exactly as it does for every other gate; this layer used to keep a second cache
    keyed on (path, mtime_ns, size) and read plain UTF-8, which could disagree with ``_core`` about whether a file parses and parsed every file twice per run.
    """
    try:
        return parse_file(path)
    except (SourceReadError, SourceParseError) as exc:
        # Also a syntactically VALID file with a deeply nested expression (a generated parser table, a long `a + a + ...`): one input's
        # parser-resource failure is handled like an unparsable file instead of killing the whole run (and, under the process pool, an
        # opaque worker death naming no file).
        logger.debug("_safe_parse: %s skipped by the code audit: %s", path, exc)
        return None


class ParsedFiles:
    """The parsable files of *root* as ``(path, tree)`` pairs, for a scanner that goes over them more than once.

    Every loop asks the parse cache for each tree again and none is kept here, so the scanner holds one file at a time whatever the size
    of the corpus. Two loops may see two different trees of one file: remember names and lines between loops, never ``id(node)``.
    """

    def __init__(self, root: Path, exclude_dirs: frozenset[str]) -> None:
        self._files = list(_walk_py_files(root, exclude_dirs))

    def __iter__(self) -> Iterator[tuple[Path, ast.Module]]:
        for py in paced(self._files, lambda path: path):
            tree = _safe_parse(py)
            if tree is not None:
                yield py, tree


def walk_tree(tree: ast.AST) -> list[ast.AST]:
    """``list(ast.walk(tree))``, computed once per tree and shared with every other gate (``_core.node_index``); callers must not mutate the list."""
    return list(walk_nodes(tree))


def _read_src_lines(path: Path) -> list[str]:
    """Read ``path`` and split it into lines the way CPython's tokenizer numbers them.

    ``str.splitlines()`` also breaks on ``\x0b``, ``\x0c`` (form feed - a conventional Python
    section separator), ``\x1c``-``\x1e``, ``\x85``, ``\u2028`` and ``\u2029``, none of which
    advance ``lineno``. Using it shifts every snippet after such a character by one line per
    occurrence while ``Finding.line`` stays right, so the report cites the wrong source text.
    Returns ``[]`` if the file cannot be read.

    Memoised per (path, mtime_ns, size), and for the same reason as the parse cache: 77 of
    the scanner modules call this, so one ``run_all()`` re-read and re-split every file of the
    corpus once per scanner -- I/O and decoding the process had already done dozens of times over.
    The returned list is shared between callers; scanners only ever index into it (via
    ``_line_text``), never mutate it.
    """
    try:
        stat = stat_once(os.fspath(path))
    except OSError as exc:
        logger.warning("_read_src_lines: stat failed, file skipped by the code audit: %s: %s", type(exc).__name__, exc)
        return []
    cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _CACHE_LOCK:
        try:
            cached = _SRC_LINES_CACHE[cache_key]
        except KeyError:
            pass
        else:
            _SRC_LINES_CACHE.move_to_end(cache_key)
            return cached
    try:
        src = read_bytes_cached(path).decode("utf-8", errors="replace")  # the bytes the parse reads too: one open per file and process
    except OSError as exc:
        logger.warning("_read_src_lines: read failed, file skipped by the code audit: %s: %s", type(exc).__name__, exc)
        return []
    lines = split_src_lines(src)
    with _CACHE_LOCK:
        _SRC_LINES_CACHE[cache_key] = lines
        while len(_SRC_LINES_CACHE) > (_CACHED_FILES_IN_STEP if in_step() else _SRC_LINES_CACHE_MAX_FILES):
            _SRC_LINES_CACHE.popitem(last=False)
    return lines


def split_src_lines(src: str) -> list[str]:
    """Split already-read source text on the line terminators the tokenizer counts (``\n`` / ``\r\n`` / ``\r``)."""
    return src.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _line_text(src_lines: list[str], lineno: int) -> str:
    """Return the stripped text of 1-based line ``lineno`` from ``src_lines``, or ``""`` if out of range."""
    if 1 <= lineno <= len(src_lines):
        return src_lines[lineno - 1].strip()
    return ""


# Inline exemption marker: ``# audit-exempt: <check_id> -- <reason>`` on the finding's own line, one comment for each check.
# The reason is mandatory and has at least 20 characters; a marker with a shorter one is not an exemption.
_EXEMPT_RE = re.compile(r"(?P<check>\w+)\s*--\s*(?P<reason>\S.{18,}\S)")


def is_line_exempt(src_lines: list[str], lineno: int, check: str) -> bool:
    """Whether 1-based line ``lineno`` carries a valid ``audit-exempt`` marker naming ``check``.

    A marker for a different check does not suppress, and a marker whose reason is missing or shorter than
    20 characters does not suppress either. Scanners call this on the line they would report, so the exemption
    lives beside the code it excuses and survives edits elsewhere in the file. A line that two checks report
    carries two markers, ``# audit-exempt: a -- ...  # audit-exempt: b -- ...``.
    """
    if not 1 <= lineno <= len(src_lines):
        return False
    markers = map(_EXEMPT_RE.fullmatch, marker_texts(src_lines[lineno - 1], "audit-exempt"))
    return any(marker is not None and marker.group("check") == check for marker in markers)


def _arg_names(func_node: ast.AST) -> list[str]:
    """Extract every parameter name from a FunctionDef / AsyncFunctionDef."""
    args: list[str] = []
    if not isinstance(func_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return args
    a = func_node.args
    args.extend(arg.arg for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs))
    if a.vararg:
        args.append(a.vararg.arg)
    if a.kwarg:
        args.append(a.kwarg.arg)
    return args


def _subscript_index(node: ast.Subscript) -> ast.expr:
    """The expression inside ``obj[...]``, on every supported python.

    Up to 3.8 the parser wrapped a plain subscript in ``ast.Index``
    (``Subscript(slice=Index(value=Constant("k")))``); 3.9 removed the wrapper and stores the
    expression on ``.slice`` directly (bpo-34822). A scanner that reads ``.slice`` and expects a
    ``Constant`` therefore matched nothing at all on 3.8 -- no error, just a rule that quietly
    stopped firing. Shared so every scanner unwraps the same way instead of each rediscovering it.
    """
    index = node.slice
    if index.__class__.__name__ == "Index":  # ast.Index exists only pre-3.9
        return getattr(index, "value", index)  # type: ignore[no-any-return]
    return index


def _dotted_module_path(rel: str) -> str:
    """The dotted module path a repo-relative file corresponds to.

    Shared so `spy_arity` and `patch_target_is_a_reexport` (which both resolve a scanned file
    back to the module name a patch target / call site would spell) agree on the mapping instead
    of carrying copies that can drift apart.
    """
    stem = rel[:-3] if rel.endswith(".py") else rel
    if stem.endswith("/__init__"):
        stem = stem[: -len("/__init__")]
    return stem.replace("/", ".")


def _own_nodes(func: ast.AST) -> "list[ast.AST]":
    """The nodes of ``func``'s own body without those of a nested ``def``/``lambda`` scope, collected once per function (do not mutate).

    A nested function is its own function, visited in its own right: descending into it both
    double-reports every finding inside it and leaks names out of the nested scope into the
    enclosing one, so an unrelated same-named outer variable gets flagged.
    """
    return function_nodes(func)


_SQL_FROM = re.compile(r"\bFROM\s+([A-Za-z_][\w.\"]*)", re.I)


def _sql_table_of(sql: str) -> "Optional[str]":
    """The table a statement reads, as written after FROM. Shared: two scanners had copies of it."""
    match = _SQL_FROM.search(sql)
    return match.group(1).strip('"').lower() if match else None
