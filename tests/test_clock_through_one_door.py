"""A module asks for the date and the time through ``_core.inputs.utc_now``, which notes it as an input of the running gate.

``run-all`` replays a remembered PASS while the files are unchanged. A gate that called ``datetime.now`` or ``time.time`` itself passed once and was then
replayed for ever, although its fact table or its comment had expired since. Git has the same rule (``_core.git.run_git``, held by ``test_core_git.py``).
"""

from __future__ import annotations

import ast
from pathlib import Path

from py_ci_shared._core import ImportAliases, parse_file

SRC = Path(__file__).resolve().parents[1] / "src" / "py_ci_shared"
_CLOCKS = frozenset(
    {
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
        "datetime.datetime.today",
        "datetime.date.today",
        "time.time",
        "time.time_ns",
        "time.localtime",
        "time.gmtime",
    }
)
EXEMPT = {
    "_core/cache_files.py": "ages of cache files, which only decide whether one is kept",
    "_core/folders.py": "as _core/source.py",
    "_core/inputs.py": "the door itself",
    "_core/visit_cache.py": "as _core/source.py, and the last use of a remembered file",
    "_core/source.py": "compares a file's age with the clock to decide whether its stat can be trusted; no verdict depends on the date",
    "_repo_symbol_scan.py": "as _core/source.py",
    "_unstaged_files.py": "names a patch file",
    "code_audit/_scan_cache.py": "as _core/source.py",
    "corpus_drift.py": "stamps the report it writes",
    "host_gate_lock.py": "ages of tickets in the lock queue; a tool, not a gate",
}


def _clock_reads(tree: ast.Module) -> "list[int]":
    """The lines that name a clock, called there or handed on (``clock: Callable = time.time``)."""
    aliases = ImportAliases.from_tree(tree)
    return sorted(node.lineno for node in ast.walk(tree) if isinstance(node, (ast.Name, ast.Attribute)) and aliases.qualified_name(node) in _CLOCKS)


def test_only_the_listed_modules_read_the_clock_themselves():
    found = {path.relative_to(SRC).as_posix(): _clock_reads(parse_file(path)) for path in sorted(SRC.rglob("*.py"))}
    asking = {rel: lines for rel, lines in found.items() if lines}
    assert {rel: lines for rel, lines in asking.items() if rel not in EXEMPT} == {}, "ask _core.inputs.utc_now() instead"
    assert sorted(EXEMPT) == sorted(rel for rel in asking if rel in EXEMPT), "an exemption that is no longer needed"


def test_the_check_sees_every_spelling():
    source = "import time as t\nfrom datetime import date, datetime as D\nt.time()\ndate.today()\nD.now()\nt.monotonic()\nD.fromtimestamp(0)\nclock = t.time\n"
    assert _clock_reads(ast.parse(source)) == [3, 4, 5, 8]
