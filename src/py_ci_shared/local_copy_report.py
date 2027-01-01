"""Local meta-tests that duplicate a central gate: a list to migrate, and a ratchet so the list only shrinks.

A consumer that copied a meta-test before it was centralised keeps the copy: the central fix never reaches it and the
two drift (the module-reload copies in llm_bench, pyutilz and autopsia each grew their own exemptions). This module
names the copies. A local test FILE is reported against a central gate when it does not import ``py_ci_shared`` (or
pyutilz's ``code_audit``, whose scanners ``code_audit_meta`` runs centrally) and either

* its name says the same thing and it walks a corpus (``ast.walk``/``rglob``/...): the tokens of the gate's name, minus
  generic words, are contained in the file's name tokens and make up at least 80% of them (``test_no_import_cycles.py``
  -> ``import_cycles``); plural and singular forms match; or
* its content matches EVERY regex of a signature the caller or the built-in :data:`CONTENT_SIGNATURES` table gives for
  that gate (the rule's subject together with the AST walk that implements it).

Only test files under a meta-test directory (:data:`META_DIRS`) are judged by default, and a central name must keep two
specific tokens to match by name (``cli`` or ``registry`` alone would match any test). Every ``conftest.py`` is judged by
content as well (:data:`CONFTEST_SIGNATURES`, e.g. a hand-rolled autouse stream guard that ``resource_leak_checks``
replaces); ``include_conftest=False`` turns that off.

It is a REPORT: whether a local copy can be replaced is a judgement (it may check a repo-specific rule under a shared
name). :func:`assert_local_copies_do_not_grow` ratchets the list with a baseline, so a NEW copy fails while the known
ones are migrated.

Usage::

    from py_ci_shared.local_copy_report import assert_local_copies_do_not_grow

    def test_no_new_local_copies_of_central_gates(request):
        assert_local_copies_do_not_grow(REPO, baseline_path=HERE / "_local_copies_baseline.json", request=request)
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Optional, Union

from ._core import DEFAULT_EXCLUDE, Finding, ImportAliases, ParsedFile, ScanResult, nodes_of
from ._core.perfile import FileCheck, run_check
from ._gate_run import enforce_findings

__all__ = [
    "CODE_AUDIT_SCANNERS",
    "CONFTEST_SIGNATURES",
    "CONTENT_SIGNATURES",
    "REFRESH_FLAG",
    "assert_local_copies_do_not_grow",
    "central_gate_names",
    "META_DIRS",
    "find_local_copies",
]

REFRESH_FLAG = "--refresh-local-copies-baseline"
GATE = "local-copies"
RULE = "local-copy"

#: Words that say nothing about which rule a file checks.
_GENERIC = frozenset(
    {"test", "tests", "no", "new", "not", "any", "all", "the", "a", "an", "of", "in", "on", "is", "are", "be", "must", "never", "without", "meta"}
    | {"unsafe", "safety", "safe", "gate", "gates", "check", "checks", "module", "modules", "level", "code", "py", "only", "has"}
    | {"audit", "audits", "fix", "fixes", "regression", "regressions", "integrity", "parity", "coverage", "consistency", "hygiene"}
)
#: A central name must keep this many specific tokens to be matched by name: ``cli``/``registry`` would match everything.
_MIN_NAME_TOKENS = 2
#: ...and share this fraction of the local name's specific tokens (Jaccard), so a long, site-specific name is not a copy.
_MIN_NAME_OVERLAP = 0.8
#: A copy of a gate WALKS a corpus; a per-site regression test named after the rule (``test_default_via_or_trap_gpu``)
#: calls the fixed function and walks nothing, so a name match also needs one of these.
#: What a test that scans source files uses, by its last name or by its full one.
_CORPUS_METHODS = frozenset({"glob", "rglob", "NodeVisitor"})
_CORPUS_CALLS = frozenset({"ast.walk", "ast.parse", "os.walk"})


def _scans_a_corpus(f: ParsedFile) -> bool:
    """Whether the file walks a tree of files or of syntax nodes itself, whatever the import is called."""
    aliases = ImportAliases.from_tree(f.tree)
    names = [name for node in nodes_of(f.tree, ast.Name, ast.Attribute) for name in (*aliases.qualified_names(node), getattr(node, "attr", ""))]
    return any(name in _CORPUS_CALLS or name.startswith("tokenize.") or name.rpartition(".")[2] in _CORPUS_METHODS for name in names)

#: pyutilz code_audit scanners a consumer runs through ``code_audit_meta``: a local copy of one is as redundant as a copy
#: of a py_ci_shared module. Name -> the central target to report.
CODE_AUDIT_SCANNERS: dict[str, str] = {
    "bare_except": "code_audit_meta:bare_except",
    "broad_except": "code_audit_meta:broad_except_swallow",
    "console_unicode": "code_audit_meta:console_unicode",
    "unicode_in_console_output": "code_audit_meta:console_unicode",
    "stale_source_citations": "code_audit_meta:stale_source_citation",
    "mutable_defaults": "code_audit_meta:mutable_defaults",
    "mutable_default_arguments": "code_audit_meta:mutable_defaults",
    "wall_clock_assertion": "code_audit_meta:wall_clock_assertion",
    "unpicklable_resource_state": "code_audit_meta:unpicklable_resource_state",
    "default_via_or": "code_audit_meta:default_via_or",
}

#: Central target -> regexes that must ALL match for a file to be a copy of that rule: each set pairs the rule's subject
#: with the AST walk that implements it, so a test that merely USES the thing (calls ``importlib.reload``) is not a copy.
CONTENT_SIGNATURES: dict[str, tuple[str, ...]] = {
    "module_reload_safety": (r"ast\.walk\(", r"[\"']reload[\"']"),
    "source_text_claims": (r"ast\.walk\(", r"[\"']getsource[\"']"),
    "import_cycles": (r"strongly[_ ]connected|\bstrongconnect\b|\btarjan\b|partially[ -]initiali[sz]ed", r"ast\.(ImportFrom|Import)\b"),
    "nondiscriminating_shapes": (r"ast\.walk\(", r"wide[-_ ]literal[-_ ]range|envelope[-_ ]assert|median[-_ ]roundtrip|late[-_ ]skip|nonempty[-_ ]only"),
    "code_audit_meta:mutable_defaults": (r"ast\.(List|Dict|Set)\b", r"mutable[_ ]default"),
    "code_audit_meta:console_unicode": (r"ast\.walk\(", r"[\"']print[\"']", r"UnicodeEncodeError|non-ASCII|ord\(\w+\)\s*>\s*127"),
}
#: Signatures judged only in a ``conftest.py`` (``include_conftest=True``): plugin-shaped copies live in fixtures, not in
#: test files. A hand-rolled stream guard (mlframe's ``_restore_closed_standard_streams``) is an autouse fixture that
#: snapshots ``sys.stdout``/``sys.stderr``, compares identity after the test and puts the old object back, which is what
#: the ``streams`` check of ``resource_leak_checks`` (run by the ``resource_leak_guard`` plugin) does centrally.
CONFTEST_SIGNATURES: dict[str, tuple[str, ...]] = {
    "resource_leak_checks:streams": (
        r"@pytest\.fixture\([^)]*autouse\s*=\s*True",
        r"\bsys\.(?:stdout|stderr)\b[^\n]*\bis\s+not\b|\bis\s+not\b[^\n]*\bsys\.(?:stdout|stderr)\b",
        r"(?m)^\s*sys\.(?:stdout|stderr)\s*(?:,\s*sys\.(?:stdout|stderr)\s*)?=(?!=)",
    ),
}
#: Directory names a local meta-test lives under; ``None`` in :func:`find_local_copies` scans every test file.
META_DIRS = ("test_meta", "meta", "meta_tests")


def _tokens(name: str) -> set[str]:
    out = set()
    for tok in re.split(r"[^a-z0-9]+", name.lower()):
        if tok and tok not in _GENERIC:
            out.add(tok[:-1] if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss") else tok)
    return out


def central_gate_names(package_dir: Optional[Path] = None) -> list[str]:
    """Public module names of this package (``import_cycles``, ...): every one is a central gate a copy could shadow."""
    here = package_dir or Path(__file__).resolve().parent
    return sorted(p.stem for p in here.glob("*.py") if not p.stem.startswith("_"))


def _imports_central(f: ParsedFile) -> bool:
    aliases = ImportAliases.from_tree(f.tree)
    targets = set(aliases.mapping.values())
    return any(t == "py_ci_shared" or t.startswith(("py_ci_shared.", "pyutilz.dev.code_audit")) for t in targets)


def _name_matches(stem: str, catalogue: Mapping[str, str]) -> list[str]:
    local = _tokens(stem)
    hits: list[str] = []
    for name, target in catalogue.items():
        want = _tokens(name)
        if len(want) >= _MIN_NAME_TOKENS and want <= local and len(want) / len(local) >= _MIN_NAME_OVERLAP and target not in hits:
            hits.append(target)
    return hits


def _content_matches(source: str, signatures: Mapping[str, Iterable[str]]) -> list[str]:
    return [t for t, patterns in signatures.items() if all(re.search(p, source, re.IGNORECASE) for p in patterns)]


def _conftest_copies(f: ParsedFile, signatures: Mapping[str, Iterable[str]]) -> list[Finding]:
    imported = set(ImportAliases.from_tree(f.tree).mapping.values())
    out: list[Finding] = []
    for target in _content_matches(f.source, signatures):
        module = "py_ci_shared." + target.split(":", 1)[0]
        if any(t == module or t.startswith(module + ".") for t in imported):
            continue
        out.append(Finding(f.rel, 1, RULE, f"duplicates central `{target}` (matched by content in a conftest); it does not use {module}"))
    return out


def _test_file_copies(f: ParsedFile, catalogue: Mapping[str, str], signatures: Mapping[str, Iterable[str]]) -> list[Finding]:
    if _imports_central(f):
        return []
    by_name = _name_matches(f.path.stem, catalogue)
    if by_name and not _scans_a_corpus(f):
        by_name = []
    by_content = [t for t in _content_matches(f.source, signatures) if t not in by_name]
    return [
        Finding(f.rel, 1, RULE, f"duplicates central `{target}` (matched by {how}); it does not import py_ci_shared")
        for target, how in [*((t, "name") for t in by_name), *((t, "content") for t in by_content)]
    ]


def find_local_copies(
    repo_root: Union[str, Path],
    *,
    test_dirs: Iterable[str] = ("tests",),
    meta_dirs: Optional[Iterable[str]] = META_DIRS,
    central: Optional[Iterable[str]] = None,
    extra_central: Optional[Mapping[str, str]] = None,
    signatures: Optional[Mapping[str, Iterable[str]]] = None,
    exclude_parts: Iterable[str] = (),
    use_git: Optional[bool] = None,
    include_conftest: bool = True,
) -> tuple[list[Finding], list[ScanResult]]:
    """``(findings, scans)``: one finding per (local test file, central target it duplicates).

    *central* defaults to every public module of this package; *extra_central* adds ``name -> target`` pairs on top of
    :data:`CODE_AUDIT_SCANNERS`; *signatures* replaces :data:`CONTENT_SIGNATURES`. Only files under a directory named in
    *meta_dirs* are judged (``None``: every ``test_*.py``); the floor still counts every parsed file.

    *include_conftest* also judges every ``conftest.py`` under *test_dirs* (wherever it sits: a conftest is not a meta
    test, so *meta_dirs* does not apply), by content only, against :data:`CONFTEST_SIGNATURES` and the content
    *signatures*. A conftest imports ``py_ci_shared`` for other reasons, so only an import of the target's own module
    (``py_ci_shared.resource_leak_checks``) clears it. On by default (no consumer ran this report when it was added, so no
    baseline could grow); ``False`` restores the test-file-only scan.
    """
    exclude_parts = list(exclude_parts)  # consumed on more than one path below; a generator would be empty the second time
    meta = None if meta_dirs is None else frozenset(meta_dirs)
    root = Path(repo_root)
    catalogue: dict[str, str] = {n: n for n in (central if central is not None else central_gate_names())}
    catalogue.update(CODE_AUDIT_SCANNERS)
    catalogue.update(extra_central or {})
    sigs = {target: tuple(patterns) for target, patterns in (CONTENT_SIGNATURES if signatures is None else signatures).items()}
    conftest_sigs = {**CONFTEST_SIGNATURES, **sigs}
    findings: list[Finding] = []

    def visit(f: ParsedFile) -> None:
        if f.path.name == "conftest.py":
            if include_conftest:
                findings.extend(_conftest_copies(f, conftest_sigs))
        elif f.path.name.startswith("test_") and (meta is None or meta & set(Path(f.rel).parts[:-1])):
            findings.extend(_test_file_copies(f, catalogue, sigs))

    exclude = DEFAULT_EXCLUDE | frozenset(exclude_parts)
    # the scans go to the caller, who counts their files
    scans: list[ScanResult] = [
        run_check(FileCheck(root / sub, visit, lambda scan: scan, rel_root=root, exclude=exclude, use_git=use_git, keep_files=True)) for sub in test_dirs
    ]
    findings.sort(key=lambda x: (x.path, x.message))
    return findings, scans


def assert_local_copies_do_not_grow(
    repo_root: Union[str, Path],
    *,
    baseline_path: Optional[Union[str, Path]],
    test_dirs: Iterable[str] = ("tests",),
    meta_dirs: Optional[Iterable[str]] = META_DIRS,
    central: Optional[Iterable[str]] = None,
    extra_central: Optional[Mapping[str, str]] = None,
    signatures: Optional[Mapping[str, Iterable[str]]] = None,
    exclude_parts: Iterable[str] = (),
    min_files: int = 1,
    allow_unparsed: bool = False,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
    include_conftest: bool = True,
) -> None:
    """Fail on a local copy not in *baseline_path* (and on a stale entry: a migrated copy must leave the baseline).

    ``baseline_path=None`` fails on every copy. A missing baseline fails; refresh with ``REFRESH_FLAG`` or
    ``PY_CI_SHARED_REFRESH=local-copies``.
    """
    findings, scans = find_local_copies(
        repo_root,
        test_dirs=test_dirs,
        meta_dirs=meta_dirs,
        central=central,
        extra_central=extra_central,
        signatures=signatures,
        exclude_parts=exclude_parts,
        use_git=use_git,
        include_conftest=include_conftest,
    )
    if allow_unparsed:
        for scan in scans:
            scan.unparsed = []
    enforce_findings(
        findings,
        scans,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="replace the local copy with a call to the central gate (keep only repo-specific configuration locally)",
    )
