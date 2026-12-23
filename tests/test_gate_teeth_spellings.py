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
from _canary_spellings import REWRITES, TEXTS, plain, respelled
from test_gate_teeth import CANARIES, _materialize, _normalized, _outcome

_AT = re.compile(r"([\w./-]+\.py):(\d+)")

#: ``(gate, rewrite)`` that changes the verdict, with the reason why that is right or known. An entry that no longer changes it fails the test: remove it.
KNOWN = {
    ("ci_install_covers_entry_imports", "local"): "an import inside a function is a lazy one, which the gate accepts",
    ("cuda_kernel_names", "strings"): "a kernel is searched for in the source text, where a finding needs its line",
    ("cuda_launch_bounds_literal", "strings"): "a rule about kernel text as it is written in the file",
    ("cuda_profile_records", "unpack"): "the shared kernel extractor reads plain assignments only",
    ("doc_identifier_parity", "strings"): "looks a documented name up in the source text",
    ("guard_without_fixture", "strings"): "looks the name of a guard script up in the text of the tests",
    ("ktc_sweep_tolerances", "extract"): "documented: only a tolerance written as a literal is judged",
    ("optional_imports_guarded", "local"): "an import inside a function is a lazy one, which the gate accepts",
    ("patch_target_read_at_call", "from"): "the rewrite changes which name the patched module reads",
    ("patch_target_read_at_call", "from-as"): "the rewrite changes which name the patched module reads",
    ("patch_target_read_at_call", "local"): "the rewrite changes when the patched name is read",
    ("stale_source_citations", "strings"): "a rule about citations as they are written in the file",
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
            start = path.read_text(encoding="utf-8") if kind in TEXTS else plain(path.read_text(encoding="utf-8"))
            new = respelled(kind, start)
            changed = changed or new is not None
            path.write_bytes((start if new is None else new).encode("utf-8"))
        return _run(self.gate, corpus) if changed else None

    def original(self, variant: str, kind: str) -> str:
        """What the gate says about the text that *kind* starts from: the canary itself, or its tree unparsed."""
        base = "text" if kind in TEXTS else "tree"
        if (variant, base) not in self.before:
            corpus = _materialize(self.gate, variant, self.tmp_path / f"{variant}-{base}")
            for path in sorted(corpus.rglob("*.py")) if base == "tree" else ():
                path.write_bytes(plain(path.read_text(encoding="utf-8")).encode("utf-8"))
            self.before[variant, base] = _run(self.gate, corpus)
        return self.before[variant, base]


def _lost(kind: str, before: str, now: str) -> "list[object]":
    """The findings of *before* that *now* lacks: by line where the text keeps its lines, by number per file where it does not."""
    if kind in TEXTS:
        return sorted(_places(before) ^ _places(now)) or (["every finding"] if bool(before) != bool(now) else [])
    return sorted((_per_file(before) - _per_file(now)).items())


def _problems(gate: str, tmp_path: Path) -> "dict[str, str]":
    """Each rewrite that changes the verdict, with what was lost or reported."""
    corpora, out = _Corpora(gate, tmp_path), {}
    for kind in [*REWRITES, *TEXTS]:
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
    assert not {kind for _, kind in KNOWN} - {*REWRITES, *TEXTS}
    assert all(len(reason) >= 20 for reason in KNOWN.values())


#: One line per rewrite: what it makes of the text, so that a rewrite that stopped rewriting cannot pass for a gate that reads every spelling.
SHOWN = {
    "alias": ("import os\nos.getcwd()\n", "import os as _al_os\n_al_os.getcwd()\n"),
    "from": ("import os\nos.getcwd()\n", "from os import getcwd\ngetcwd()\n"),
    "from-as": ("import os\nos.getcwd()\n", "from os import getcwd as _al_getcwd\n_al_getcwd()\n"),
    "local": ("import os\ndef f():\n    os.getcwd()\n", "def f():\n    import os\n    os.getcwd()\n"),
    "annotate": ("x = 1\n", "x: object = 1\n"),
    "unpack": ("x = 1\n", "(x, _pad) = (1, None)\n"),
    "keyword": ("import json\njson.dumps(1)\n", "import json\njson.dumps(obj=1)\n"),
    "extract": ("def f():\n    g(seed=42)\n", "def f():\n    seed = 42\n    g(seed=seed)\n"),
    "names": ("get = 1\n", "\uff47et = 1\n"),
    "strings": ("x = 'ab'  # note\n", "x = '\\x61\\x62'  # note\n"),
}


@pytest.mark.parametrize("kind", [*REWRITES, *TEXTS])
def test_each_rewrite_does_what_its_name_says(kind: str) -> None:
    before, after = SHOWN[kind]
    new = respelled(kind, before if kind in TEXTS else plain(before))
    assert new is not None and plain(new) == plain(after)
    if kind in TEXTS:
        assert new == after
