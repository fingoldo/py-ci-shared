"""A gate judges what code does, not how it is written: every canary keeps its verdict in another everyday spelling.

Each Python file of a canary is rewritten (tests/_canary_spellings.py says how) and the gate runs again. The seeded defects must still be found, as many per
file as before, and the clean control must stay clean. A gate that asks for ``ast.Assign`` alone, compares a call with the text ``np.random.seed`` or looks
for a word in the source text passes its own tests and goes blind as soon as somebody annotates a variable or renames an import.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest
from _canary_kernels import KERNELS
from _canary_spellings import REWRITES, TEXTS, plain, respelled
from test_gate_teeth import CANARIES, _materialize, _normalized, _outcome

_AT = re.compile(r"([\w./-]+\.py):(\d+)")

#: Rewrites that leave every line where it is, so the findings must keep their lines too.
_IN_PLACE = {*TEXTS, *KERNELS}
_ALL = [*REWRITES, *TEXTS, *KERNELS]

#: ``(gate, rewrite)`` that changes the verdict, with the reason why that is right or known. An entry that no longer changes it fails the test: remove it.
KNOWN = {
    ("ci_install_covers_entry_imports", "local"): "an import inside a function is a lazy one, which the gate accepts",
    ("cuda_hw_tuned_literals", "inline"): "two defects on one line are reported one at a time, the most specific first",
    ("cuda_kernel_names", "strings"): "a kernel is searched for in the source text, where a finding needs its line",
    ("cuda_launch_bounds_literal", "strings"): "a rule about kernel text as it is written in the file",
    ("doc_identifier_parity", "split"): "looks a documented name up in the source text",
    ("doc_identifier_parity", "strings"): "looks a documented name up in the source text",
    ("guard_without_fixture", "split"): "looks the name of a guard script up in the text of the tests",
    ("guard_without_fixture", "strings"): "looks the name of a guard script up in the text of the tests",
    ("ktc_sweep_tolerances", "extract"): "documented: only a tolerance written as a literal is judged",
    ("loop_invariant_cast", "inline"): "a copy handed straight to a call may be what the callee is allowed to change",
    ("ml_api_contracts", "inline"): "the name (n_estimators = model.best_iteration) is the evidence",
    ("optional_imports_guarded", "local"): "an import inside a function is a lazy one, which the gate accepts",
    ("patch_target_read_at_call", "from"): "the rewrite changes which name the patched module reads",
    ("patch_target_read_at_call", "from-as"): "the rewrite changes which name the patched module reads",
    ("patch_target_read_at_call", "local"): "the rewrite changes when the patched name is read",
    ("secret_assertion_operands", "inline"): "a name for the result is the fix: pytest prints the operands of a call",
    ("stale_source_citations", "strings"): "a rule about citations as they are written in the file",
    ("survivorship_scoring", "inline"): "the name of the reported fraction is the evidence",
    ("unexecuted_function_bodies", "inline"): "compares with the line numbers of a coverage report",
    ("unresolved_module_attributes", "from"): "unresolved_imports judges `from module import name`",
    ("unresolved_module_attributes", "from-as"): "unresolved_imports judges `from module import name`",
}


def _run(gate: str, corpus: Path) -> str:
    return _normalized(_outcome(lambda: CANARIES[gate].run(corpus)) or "", corpus).replace("<corpus>/", "")


def _places(text: str) -> "set[tuple[str, int]]":
    return {(match[1].lstrip("./"), int(match[2])) for match in _AT.finditer(text)}


def _per_file(text: str) -> "Counter[str]":
    return Counter(match[1].lstrip("./") for match in _AT.finditer(text))


class _Corpora:
    """The canary of one gate, written once per rewrite."""

    def __init__(self, gate: str, tmp_path: Path) -> None:
        self.gate, self.tmp_path = gate, tmp_path
        self.before: "dict[tuple[str, str], str]" = {}

    def rewritten(self, variant: str, kind: str) -> "str | None":
        """What the gate says about *variant* rewritten as *kind*; None when the rewrite changes no file."""
        corpus, changed = _materialize(self.gate, variant, self.tmp_path / f"{variant}-{kind}"), False
        for path in sorted(corpus.rglob("*.py")):
            start = path.read_text(encoding="utf-8") if kind in _IN_PLACE else plain(path.read_text(encoding="utf-8"))
            new = respelled(kind, start)
            changed = changed or new is not None
            path.write_bytes((start if new is None else new).encode("utf-8"))
        return _run(self.gate, corpus) if changed else None

    def original(self, variant: str, kind: str) -> str:
        """What the gate says about the text that *kind* starts from: the canary itself, or its tree unparsed."""
        base = "text" if kind in _IN_PLACE else "tree"
        if (variant, base) not in self.before:
            corpus = _materialize(self.gate, variant, self.tmp_path / f"{variant}-{base}")
            for path in sorted(corpus.rglob("*.py")) if base == "tree" else ():
                path.write_bytes(plain(path.read_text(encoding="utf-8")).encode("utf-8"))
            self.before[variant, base] = _run(self.gate, corpus)
        return self.before[variant, base]


def _lost(kind: str, before: str, now: str) -> "list[object]":
    """The findings of *before* that *now* lacks: by line where the text keeps its lines, by number per file where it does not."""
    if kind in _IN_PLACE:
        return sorted(_places(before) ^ _places(now)) or (["every finding"] if bool(before) != bool(now) else [])
    return sorted((_per_file(before) - _per_file(now)).items())


def _problems(gate: str, tmp_path: Path) -> "dict[str, str]":
    """Each rewrite that changes the verdict, with what was lost or reported."""
    corpora, out = _Corpora(gate, tmp_path), {}
    for kind in _ALL:
        seeded, control = corpora.rewritten("violation", kind), corpora.rewritten("clean", kind)
        lost = _lost(kind, corpora.original("violation", kind), seeded) if seeded is not None else []
        if lost:
            out[kind] = f"the seeded violation is judged differently: {lost}"
        if control and not corpora.original("clean", kind):
            out[kind] = f"the clean control is reported:\n{control[:600]}"
    return out


@pytest.mark.parametrize("gate", sorted(CANARIES))
def test_a_canary_keeps_its_verdict_in_another_spelling(gate: str, tmp_path: Path) -> None:
    problems = _problems(gate, tmp_path)
    known = {kind for name, kind in KNOWN if name == gate}
    assert not set(problems) - known, f"{gate} goes by the spelling of the code:\n" + "\n".join(f"  {kind}: {text}" for kind, text in sorted(problems.items()))
    assert not known - set(problems), f"{gate} no longer minds {sorted(known - set(problems))}: remove the entry from KNOWN"


def test_every_known_exception_names_a_canary_and_a_rewrite_and_gives_a_reason() -> None:
    assert not {gate for gate, _ in KNOWN} - set(CANARIES)
    assert not {kind for _, kind in KNOWN} - set(_ALL)
    assert all(len(reason) >= 20 for reason in KNOWN.values())


def _kernel(*bodies: str) -> "tuple[str, ...]":
    return tuple(f"K = '''__global__ void k({{REAL}}* x) {{ {body}\n}}'''\n" for body in bodies)


#: One line per rewrite: what it makes of the text, so that a rewrite that stopped rewriting cannot pass for a gate that reads every spelling.
SHOWN = {
    "alias": ("import os\nos.getcwd()\n", "import os as _al_os\n_al_os.getcwd()\n"),
    "from": ("import os\nos.getcwd()\n", "from os import getcwd\ngetcwd()\n"),
    "from-as": ("import os\nos.getcwd()\n", "from os import getcwd as _al_getcwd\n_al_getcwd()\n"),
    "local": ("import os\ndef f():\n    os.getcwd()\n", "def f():\n    import os\n    os.getcwd()\n"),
    "annotate": ("x = 1\n", "x: object = 1\n"),
    "unpack": ("x = 1\n", "(x, _pad) = (1, None)\n"),
    "keyword": ("import json\njson.dumps(1)\n", "import json\njson.dumps(obj=1)\n"),
    "position": ("import json\njson.dumps(obj=1)\n", "import json\njson.dumps(1)\n"),
    "extract": ("def f():\n    g(seed=42)\n", "def f():\n    seed = 42\n    g(seed=seed)\n"),
    "extract-position": ("def f():\n    g(42, x)\n", "def f():\n    value_1 = 42\n    g(value_1, x)\n"),
    "hold": ("def f():\n    if C(x).m().n:\n        g()\n", "def f():\n    held_1 = C(x)\n    if held_1.m().n:\n        g()\n"),
    "inline": ("def f():\n    a = 1\n    b = a + 1\n    with g(b):\n        h(b=2)\n", "def f():\n    with g(1 + 1):\n        h(b=2)\n"),
    "names": ("get = 1\n", "\uff47et = 1\n"),
    "strings": ("x = 'ab'  # note\n", "x = '\\x61\\x62'  # note\n"),
    "split": ("x = 'abc'  # note\n", "x = 'a' 'bc'  # note\n"),
    "c-local": _kernel("x[threadIdx.x] = {A};", "int _tid = threadIdx.x; x[_tid] = {A};"),
    "c-cast": _kernel("int t = threadIdx.x;", "int t = (int)threadIdx.x;"),
    "c-shift": _kernel("int w = t / 32, l = t % 32;", "int w = t >> 5, l = t & 31;"),
    "c-divide": _kernel("int w = t >> 5, l = t & 31;", "int w = t / 32, l = t % 32;"),
    "c-suffix": _kernel("int w = t / 32, l = t & 31;", "int w = t / 32u, l = t & 31u;"),
    "c-const": _kernel("int i = 1; int j = 2; j += i;", "const int i = 1; int j = 2; j += i;"),
    "c-east-const": _kernel("const float* p = x;", "float const* p = x;"),
    "c-not": _kernel("if ((t & 31) == 0) x[0] = 1;", "if (!(t & 31)) x[0] = 1;"),
    "c-yoda": _kernel("if (t == 0) x[0] = 1;", "if (0 == t) x[0] = 1;"),
    "c-braces": _kernel("if (f(t)) x[0] = 1;", "if (f(t)) { x[0] = 1; }"),
    "c-space": ("K = '''__global__ void k(int* x) { if (x) f(x); }  // f(x)'''\n", "K = '''__global__ void k (int* x) { if (x) f (x); }  // f(x)'''\n"),
    "c-tight": _kernel("if (t) x[0] = 1;", "if(t) x[0] = 1;"),
    "c-dense": _kernel("x[0] = a + b; // a + b", "x[0]=a+b; // a + b"),
}


@pytest.mark.parametrize("kind", _ALL)
def test_each_rewrite_does_what_its_name_says(kind: str) -> None:
    before, after = SHOWN[kind]
    new = respelled(kind, before if kind in _IN_PLACE else plain(before))
    assert new is not None and plain(new) == plain(after)
    if kind in _IN_PLACE:
        assert new == after
