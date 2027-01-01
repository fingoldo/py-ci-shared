"""Gates reach the tree through the shared traversal helpers, not through a walk of their own.

A gate that calls ``ast.walk`` / ``ast.iter_child_nodes``, subclasses ``NodeVisitor`` / ``NodeTransformer``, or parses a module with ``ast.parse`` or
``quiet_parse`` repeats work every other gate already paid for: the parse cache hands all of them the same tree, ``nodes_of`` / ``tree_memo`` / ``tree_cached``
/ ``iter_scopes`` / ``qualified_functions`` / ``parent_map`` keep what one walk found next to it, and a hand-written walk per gate is what made a full
meta-suite run take most of an hour (one gate alone: 180 s in three body walks per function). No module outside ``_core`` may use them. Parsing a short
expression string (``mode="eval"``, an annotation or a config check) is not a module parse and is not counted.

The one exemption is a module that must NOT share trees, with its reason: a mutation harness builds and edits private trees, so a shared, read-only one would be corrupted.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

from py_ci_shared.gate_rules import rule_breaks_in

SRC = Path(__file__).resolve().parents[1] / "src" / "py_ci_shared"
EXEMPT = {
    "_mutation_operators.py": "parses and mutates private trees; a shared tree must never be edited",
    "drifted_duplicate_functions.py": "parses the text of one function at a time, which no other gate asks for, and drops the tree at once",
}
# The code_audit package holds the scanners themselves: parsing source is their job, and the rule protects the gate modules.
SCANNER_PACKAGE = "code_audit/"
SCANNER_PACKAGE_REASON = "scanner package: its job is to parse source; gate modules are what the rule protects"


def _breaks(path: Path, *rules: str) -> "list[str]":
    """Where the module breaks one of *rules*, by the list that the repositories are held to as well."""
    return [where for _, rule, where in rule_breaks_in(ast.parse(path.read_bytes())) if rule in rules]


def _current() -> "dict[str, int]":
    """Per-module counts for every module outside ``_core`` (the helpers themselves) that has at least one site."""
    out: "dict[str, int]" = {}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith("_core/") or rel.startswith(SCANNER_PACKAGE):
            continue
        count = len(_breaks(path, "own-walk", "own-parse"))
        if count:
            out[rel] = count
    return out


def test_no_module_has_a_walk_of_its_own():
    """A gate uses the shared helpers; any other module with a site fails, whatever it was before."""
    found = {rel: n for rel, n in _current().items() if rel not in EXEMPT}
    assert not found, (
        f"hand-rolled AST traversal or module parse in {found}: use py_ci_shared._core nodes_of / tree_cached / iter_scopes / qualified_functions / parent_map / TreeVisitor / "
        "parse_file / parse_text, which share one walk and one parse across every gate"
    )


def test_every_exemption_still_needs_its_reason():
    """An exempt module that no longer has a site, or a missing reason, is removed from the list."""
    now = _current()
    stale = sorted(rel for rel in EXEMPT if rel not in now)
    assert not stale, f"exempt modules without a site: {stale}"
    assert all(reason.strip() for reason in EXEMPT.values())
    assert SCANNER_PACKAGE_REASON.strip()


# Raw ``ast.walk`` / ``ast.iter_child_nodes`` calls left in the scanner package (35-F1). They were 183 and 20; each re-traversed what the memoised walk already held (32 percent of a pyutilz scan).
# Shrink-only: a new scanner walks through ``walk_nodes`` / ``walk_tree`` / ``child_nodes`` from ``code_audit._base``.
SCANNER_RAW_TRAVERSAL_BASELINE = 0


def _raw_scanner_traversals() -> "dict[str, int]":
    out: "dict[str, int]" = {}
    for path in sorted((SRC / "code_audit").glob("*.py")):
        n = 0
        for node in ast.walk(ast.parse(path.read_bytes())):
            f = node.func if isinstance(node, ast.Call) else None
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "ast" and f.attr in ("walk", "iter_child_nodes"):
                n += 1
        if n:
            out[path.name] = n
    return out


def test_scanner_package_has_no_raw_ast_walk():
    """Shrink-only ratchet: the count may fall, never rise above the baseline."""
    found = _raw_scanner_traversals()
    assert (
        sum(found.values()) <= SCANNER_RAW_TRAVERSAL_BASELINE
    ), f"raw ast.walk / ast.iter_child_nodes in code_audit scanners: {found}; use walk_nodes / child_nodes from ._base"


_WORKFLOWS = "workflows and hook settings: a repository has a handful of them, whatever its size"
#: ``module: function`` -> why its loop may read every file it lists.
MAY_READ_IN_A_LOOP = {
    "_mutation_runner.py: _plugins_named_in": "the conftest files of a mutation run, which is no gate",
    "adoption_matrix.py: find_module_usage": "a report over other repositories that a person asks for",
    "adoption_matrix.py: find_silent_skips": "a report over other repositories that a person asks for",
    "edge_function_hygiene.py: find_edge_function_problems": "judges the sources of one deployed function together, and a project has a few of them",
    "embedded_postgres.py: _reap_orphans": "the pid files of throwaway servers, no gate",
    "gate_rules.py: find_plugin_switched_off": _WORKFLOWS,
    "guard_population.py: find_guards_with_empty_population": "starts each guard anyway, which costs far more than reading it",
    "hook_setup_consistency.py: _setup_texts": _WORKFLOWS,
    "meta_test_utils.py: consumer_corpus": "returns the text of all files, which is what its callers ask for",
    "nginx_location_headers.py: _expand": "the files that one nginx configuration includes",
    "required_variables_are_called_required.py: _required": "the Dockerfiles of the repository",
    "sibling_floor_skew.py: find_install_sites": _WORKFLOWS,
    "stale_baseline_sweep.py: _gate_test_files": "walks a fresh copy of the repository, no gate",
    "test_partition_reachability.py: find_unstarted_browser_suites": "one package.json beside each Playwright configuration",
}


def _gate_modules() -> "Iterator[tuple[str, Path]]":
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if not rel.startswith("_core/"):
            yield rel, path


def test_no_gate_reads_every_file_in_a_loop_of_its_own():
    found = {f"{rel}: {name}" for rel, path in _gate_modules() for name in _breaks(path, "reads-in-a-loop")}
    new, stale = sorted(found - MAY_READ_IN_A_LOOP.keys()), sorted(MAY_READ_IN_A_LOOP.keys() - found)
    assert not new, (
        "these functions open every file that they list, in every run. Python files go through findings_over(), collected_over() or run_check(FileCheck(...)), text files "
        "through facts_of_files(), text_facts() or facts_of_texts(): in a run where nothing changed those open no file:\n  " + "\n  ".join(new)
    )
    assert not stale, "these no longer read in a loop, take them out of MAY_READ_IN_A_LOOP:\n  " + "\n  ".join(stale)


def test_no_gate_parses_a_whole_repository_beside_the_shared_pass():
    """``scan_python`` hands over every tree at once: they do not fit into memory for a big repository, and nothing of them is remembered."""
    own = sorted(rel for rel, path in _gate_modules() if _breaks(path, "whole-repository"))
    assert not own, f"scan_python() in {own}: use findings_over(), collected_over() or run_check(FileCheck(...)), which visit one file at a time"
