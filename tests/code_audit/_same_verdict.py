"""Every sample of a scanner's own tests, given to the scanner once more in another form (tests/code_audit/conftest.py records the samples).

Three questions, all asked with copies of the folder that the test scanned:

* **the same code in another everyday spelling** (tests/_canary_spellings.py says how): the findings stay, as many per file as before, and a sample without a
  finding stays without one. A scanner that asks for ``time.sleep`` and not for ``sleep`` passes its own tests and misses the same bug one import later;
* **comments and docstrings that hold the words the scanner looks for**: they are no evidence, so nothing changes;
* **the exemption marker on each reported line**: with a reason of 20 characters the finding is accepted, with 19 characters or none it is reported.

A scanner brings its samples with its tests, so a new one is covered without a line written here. A sample of a test that several tests share is judged once.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import inspect
import shutil
import tempfile
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional

from _canary_spellings import REWRITES, TEXTS, noted, own_words, plain, respelled

from py_ci_shared import code_audit
from py_ci_shared.code_audit_meta import _exempt_by_marker

Scanner = Callable[..., "list[code_audit.Finding]"]

#: ``(scanner, rewrite)`` that changes the verdict, with the reason why that is right. test_same_verdict.py holds a sample for each: remove a pair that no
#: longer changes anything.
KNOWN = {
    ("broad_except_swallow", "prose"): "documented: a comment in the handler gives the reason",
    ("comment_cites_absolute_line", "strings"): "a rule about a docstring as it is written in the file",
    ("duplicate_function_body", "inline"): "a body of one statement is too short to be a copy",
    ("getattr_unknown_attribute", "local"): "an import inside a function gives the module no such name",
    ("near_duplicate_function_body", "inline"): "the statements that go away make the copied part a larger share of the function",
    ("possibly_dead_import", "local"): "judges the imports of the module, not those of a function",
    ("stale_test_spy_arity", "alias"): "a patch names the attribute it replaces: a renamed import is another attribute",
    ("stale_test_spy_arity", "from"): "a patch of a module reaches the calls through the module, not a copy that another file imported",
    ("stale_test_spy_arity", "from-as"): "as for from and alias",
    ("stale_test_spy_arity", "local"): "an import inside a function looks the name up where it comes from, so another patch reaches the call",
    ("stale_source_citation", "strings"): "a rule about a docstring as it is written in the file",
    ("timing_literal_in_call", "extract"): "a wait that has a name is what the rule asks for",
    ("undeclared_import", "local"): "an import inside a function is a lazy one, which the rule accepts",
    ("unit_suffix_mismatch", "inline"): "the name with the unit is the evidence",
    ("vacuous_empty_pattern_match", "inline"): "judges a collection that has a name: nothing can have checked one that is written into the call",
}

#: Scanners that honour the marker themselves, for callers that use them directly. The gate (code_audit_meta) does it for every other one.
READS_THE_MARKER = frozenset(
    {
        "additive_epsilon_denominator",
        "typeerror_retry_with_fewer_arguments",
        "bare_except",
        "comment_names_missing_symbol",
        "credential_shaped_log_arg",
        "default_via_or",
        "duplicate_function_body",
        "except_skip_masks_call_under_test",
        "hardcoded_absolute_path_in_test",
        "import_cycle",
        "near_duplicate_function_body",
        "non_neutral_except_fallback",
        "nondiscriminating_test",
        "resource_handle_safety",
        "retry_loop",
        "salted_hash_seed",
        "sentinel_guard_mismatch",
        "source_text_assertion",
        "sql_limit_without_order_by",
        "unguarded_optional_test_import",
        "unpicklable_resource_state",
        "unread_declared_field",
        "unthrottled_hot_loop_log",
        "wall_clock_assertion",
    }
)

_REASONS = {" -- " + "x" * 20: True, " -- " + "x" * 19: False, " --": False}
_MAX_FILES, _MAX_BYTES = 12, 60_000
_judged_before: "set[str]" = set()


class Sample(NamedTuple):
    """One call of a scanner in a test: the files of the folder it was given, and the other arguments."""

    key: str
    scanner: Scanner
    folder: str
    files: "dict[str, bytes]"
    options: "dict[str, Any]"

    def digest(self) -> str:
        text = repr((self.key, self.folder, sorted(self.files.items()), sorted((name, repr(value)) for name, value in self.options.items())))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


def registered() -> "dict[str, Scanner]":
    """``{registry key: scanner}``. Where the registry binds arguments to a scanner, the function itself: that is what its tests call, with their own arguments."""
    return {key: scanner.func if isinstance(scanner, functools.partial) else scanner for key, scanner in code_audit.get_scanners().items()}


def sample_of(key: str, scanner: Scanner, args: "tuple[Any, ...]", options: "dict[str, Any]") -> Optional[Sample]:
    """The call as a sample; None for a folder that cannot be copied faithfully (a git repository, other folders among the arguments, many files)."""
    if len(args) != 1 or not isinstance(args[0], Path) or not args[0].is_dir() or (args[0] / ".git").exists():
        return None
    if any(isinstance(value, (Path, list, tuple)) for value in options.values()):
        return None
    paths = [path for path in sorted(args[0].rglob("*")) if path.is_file()]
    if not 0 < len(paths) <= _MAX_FILES or sum(path.stat().st_size for path in paths) > _MAX_BYTES:
        return None
    files = {path.relative_to(args[0]).as_posix(): path.read_bytes().replace(b"\r\n", b"\n") for path in paths}  # write_text on Windows makes CRLF
    return Sample(key, scanner, args[0].name, files, options)


class _Scans:
    """The scanner of one sample on copies of its folder that hold other text. The same text is scanned once."""

    def __init__(self, sample: Sample, parent: Path) -> None:
        self._sample, self._parent = sample, parent
        self._done: "dict[tuple[tuple[str, bytes], ...], tuple[Path, list[code_audit.Finding]]]" = {}

    def __call__(self, files: "dict[str, bytes]") -> "tuple[Path, list[code_audit.Finding]]":
        """A folder with *files* in it, and what the scanner reports there."""
        content = tuple(sorted(files.items()))
        if content not in self._done:
            root = self._parent / str(len(self._done)) / self._sample.folder
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes(text)
            self._done[content] = root, list(self._sample.scanner(root, **self._sample.options))
        return self._done[content]


def _decoded(content: bytes) -> Optional[str]:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _python(files: "dict[str, bytes]") -> "dict[str, str]":
    """The text of the Python files among *files* that can be read."""
    texts = {rel: _decoded(content) for rel, content in files.items() if rel.endswith(".py")}
    return {rel: text for rel, text in texts.items() if text is not None}


def _rewritten(files: "dict[str, bytes]", kind: str) -> "dict[str, bytes]":
    """*files* written the way *kind* names; a file that has nothing to rewrite stays as it is."""
    texts = {rel: respelled(kind, text) for rel, text in _python(files).items()}
    return {**files, **{rel: text.encode("utf-8") for rel, text in texts.items() if text is not None}}


def _with_notes(files: "dict[str, bytes]", scanner: Scanner) -> "dict[str, bytes]":
    """*files* with the words of the scanner's own module in comments and docstrings."""
    note = own_words(Path(inspect.getsourcefile(inspect.unwrap(scanner)) or ""))
    return {**files, **{rel: noted(text, note).encode("utf-8") for rel, text in _python(files).items()}}


def _counted(found: "Iterable[code_audit.Finding]", with_lines: bool) -> "Counter[tuple[str, str, int]]":
    return Counter((finding.check, finding.file, finding.line if with_lines else 0) for finding in found)


def _changed_verdicts(sample: Sample, scan: _Scans) -> "dict[str, str]":
    """``{rewrite: what the scanner says differently}``. A text rewrite keeps every line, so it must keep every finding; a tree rewrite and ``prose`` keep
    their number."""
    texts = {**sample.files, **{rel: plain(text).encode("utf-8") for rel, text in _python(sample.files).items()}}
    out: "dict[str, str]" = {}
    for kind in [*REWRITES, *TEXTS, "prose"]:
        start = texts if kind in REWRITES else sample.files
        files = _with_notes(start, sample.scanner) if kind == "prose" else _rewritten(start, kind)
        was, now = (_counted(scan(content)[1], kind in TEXTS) for content in (start, files))
        lost, new = was - now, now - was if kind not in REWRITES or not was else Counter()
        if lost or new:
            shown = "\n".join(f"--- {rel}\n{text}" for rel, text in _python(files).items())
            out[kind] = f"lost {sorted(lost.elements())}, new {sorted(new.elements())} in\n{shown[:1500]}"
    return out


def _same_tree(one: bytes, other: bytes) -> bool:
    try:
        return ast.dump(ast.parse(one)) == ast.dump(ast.parse(other))
    except (SyntaxError, ValueError):
        return False


def _marked(files: "dict[str, bytes]", found: "list[code_audit.Finding]", reason: str) -> "Optional[dict[str, bytes]]":
    """*files* with the marker behind each reported line; None when a line cannot take a comment (inside a string, before a backslash, two checks at once)."""
    out = dict(files)
    checks: "dict[tuple[str, int], str]" = {}
    for finding in found:
        if checks.setdefault((finding.file, finding.line), finding.check) != finding.check:
            return None
    for (rel, number), check in checks.items():
        lines = out.get(rel, b"").decode("utf-8", errors="replace").split("\n")
        if not rel.endswith(".py") or not 1 <= number <= len(lines) or "#" in lines[number - 1]:
            return None
        lines[number - 1] += f"  # audit-exempt: {check}{reason}"
        out[rel] = "\n".join(lines).encode("utf-8")
    return out if all(_same_tree(out[rel], files[rel]) for rel, _ in checks) else None


def _marker_problems(sample: Sample, scan: _Scans) -> "list[str]":
    """Where the marker on the reported lines is refused with a full reason, or accepted without one."""
    _, found = scan(sample.files)
    problems = []
    for reason, valid in _REASONS.items():
        files = _marked(sample.files, found, reason) if found else None
        if files is None:
            return []
        root, by_scanner = scan(files)
        by_gate = [finding for finding in by_scanner if not _exempt_by_marker(root, finding)]
        if valid and by_gate:
            problems.append(f"accepted by the marker and still reported: {[(f.check, f.file, f.line) for f in by_gate]}")
        elif valid and bool(by_scanner) == (sample.key in READS_THE_MARKER):
            problems.append(f"{sample.key} {'does not read' if by_scanner else 'reads'} the marker itself: correct READS_THE_MARKER")
        elif not valid and _counted(by_gate, True) != _counted(found, True):
            problems.append(f"a marker with the reason {reason[4:]!r} changes what is reported: {[(f.check, f.file, f.line) for f in by_gate]}")
    return problems


def judge(sample: Sample) -> "tuple[dict[str, str], list[str]]":
    """``({rewrite: what the scanner says differently}, [what is wrong with the marker])``."""
    parent = tempfile.mkdtemp(prefix="sample_")
    try:
        scan = _Scans(sample, Path(parent))
        return _changed_verdicts(sample, scan), _marker_problems(sample, scan)
    finally:
        shutil.rmtree(parent, ignore_errors=True)


def problems(sample: Sample) -> "list[str]":
    """What :func:`judge` finds without the pairs in ``KNOWN``; nothing for a sample that was judged before."""
    digest = sample.digest()
    if digest in _judged_before:
        return []
    _judged_before.add(digest)
    changed, marker = judge(sample)
    unknown = {kind: text for kind, text in changed.items() if (sample.key, kind) not in KNOWN}
    where = "(tests/_canary_spellings.py)"
    return [f"{sample.key} judges its own sample otherwise after the rewrite {kind!r} {where}: {text}" for kind, text in unknown.items()] + marker
