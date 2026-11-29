"""The drifted-duplicate-function check must find copies that moved apart and ignore ordinary polymorphism."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.drifted_duplicate_functions import (
    assert_no_drifted_duplicate_functions,
    find_drifted_duplicate_functions,
)

NEWLINE = chr(10)


def _write(tmp_path: Path, name: str, body_lines) -> None:
    """Write one module from a list of source lines."""
    (tmp_path / name).write_bytes((NEWLINE.join(body_lines) + NEWLINE).encode("utf-8"))


def _baseline(extra: str = "") -> list:
    """A helper long enough that one changed statement still leaves the copies highly similar."""
    head = [
        "def _fit_baseline(x, y, task, seed):",
        "    n = len(x)",
        "    total = 0",
        "    for i in range(n):",
        "        total += x[i] * y[i]",
        "    mean = total / n",
        "    spread = sum((v - mean) ** 2 for v in x)",
        "    scaled = spread / max(n - 1, 1)",
    ]
    tail = ["    return mean, scaled"]
    return head + ([extra] if extra else []) + tail


def test_a_copy_that_drifted_is_reported(tmp_path: Path):
    """One statement added to one copy: the shape that let an out-of-fold fix reach four modules of eight."""
    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "b.py", _baseline("    scaled = scaled * 2"))
    groups = find_drifted_duplicate_functions([tmp_path])
    assert len(groups) == 1, [str(g) for g in groups]
    assert groups[0].name == "_fit_baseline"
    assert groups[0].variants == 2
    assert sorted(p.name for p, _ in groups[0].sites) == ["a.py", "b.py"]


def test_identical_copies_are_not_reported(tmp_path: Path):
    """Plain duplication is a different problem with different tools; this check is about DRIFT."""
    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "b.py", _baseline())
    assert find_drifted_duplicate_functions([tmp_path]) == []


def test_a_docstring_difference_alone_is_not_drift(tmp_path: Path):
    """Re-wording a docstring must not read as a diverged body, or the check becomes noise."""
    quote = chr(34) * 3
    a = _baseline()
    b = _baseline()
    a.insert(1, "    " + quote + "One wording." + quote)
    b.insert(1, "    " + quote + "A different wording entirely, at some length." + quote)
    _write(tmp_path, "a.py", a)
    _write(tmp_path, "b.py", b)
    assert find_drifted_duplicate_functions([tmp_path]) == []


def test_unrelated_functions_sharing_a_name_are_not_reported(tmp_path: Path):
    """Two implementations that merely share a name are not copies of each other."""
    _write(tmp_path, "a.py", ["def run(x):", "    return x + 1"])
    _write(
        tmp_path,
        "b.py",
        ["def run(x):", "    total = 0", "    for i in x:", "        total += i * i", "    return sorted(set(x)), total"],
    )
    assert find_drifted_duplicate_functions([tmp_path]) == []


def test_methods_are_out_of_scope(tmp_path: Path):
    """Methods sharing a name and signature are an interface, not a copy.

    On a ~3500-module repository this restriction is what takes the report from 250 groups to 14:
    `predict`, `forward` and `__repr__` alone accounted for most of the noise.
    """
    _write(tmp_path, "a.py", ["class A:", "    def predict(self, x):", "        return x + 1"])
    _write(tmp_path, "b.py", ["class B:", "    def predict(self, x):", "        return x + 2"])
    assert find_drifted_duplicate_functions([tmp_path]) == []


def test_a_different_signature_is_a_different_function(tmp_path: Path):
    """Same name, different arguments: not a copy that drifted."""
    _write(tmp_path, "a.py", ["def f(x, y):", "    return x + y"])
    _write(tmp_path, "b.py", ["def f(x, y, z):", "    return x + y"])
    assert find_drifted_duplicate_functions([tmp_path]) == []


def test_the_similarity_floor_is_honoured(tmp_path: Path):
    """Raising the floor past the measured similarity must silence the group, and lowering it restore it."""
    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "b.py", _baseline("    scaled = scaled * 2"))
    measured = find_drifted_duplicate_functions([tmp_path])[0].similarity
    assert find_drifted_duplicate_functions([tmp_path], similarity=measured + 0.01) == []
    assert find_drifted_duplicate_functions([tmp_path], similarity=measured - 0.01) != []


def test_the_assertion_names_every_site(tmp_path: Path):
    """A reader has to be able to open the copies; a count sends them searching."""
    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "b.py", _baseline("    scaled = scaled * 2"))
    with pytest.raises(AssertionError) as exc:
        assert_no_drifted_duplicate_functions([tmp_path])
    message = str(exc.value)
    assert "a.py:1" in message and "b.py:1" in message
    assert "_fit_baseline" in message


def test_an_allowed_name_is_not_reported(tmp_path: Path):
    """A group judged legitimately separate can be listed by name."""
    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "b.py", _baseline("    scaled = scaled * 2"))
    assert_no_drifted_duplicate_functions([tmp_path], allow=["_fit_baseline"])


def test_excluded_paths_are_skipped(tmp_path: Path):
    """A frozen baseline copy is meant to keep the shape it was frozen with."""
    frozen = tmp_path / "_baselines"
    frozen.mkdir()
    _write(tmp_path, "a.py", _baseline())
    _write(frozen, "b.py", _baseline("    scaled = scaled * 2"))
    assert find_drifted_duplicate_functions([tmp_path]) != []
    assert find_drifted_duplicate_functions([tmp_path], exclude=("_baselines",)) == []


def test_a_file_that_does_not_parse_is_skipped_rather_than_raising(tmp_path: Path):
    """A scanner that dies on one unparseable file takes the whole gate down with it."""
    _write(tmp_path, "broken.py", ["def f(:"])
    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "b.py", _baseline("    scaled = scaled * 2"))
    assert len(find_drifted_duplicate_functions([tmp_path])) == 1


def test_an_unparsable_file_fails_the_assertion(tmp_path: Path):
    """find() stays usable on a tree with a broken file, but the gate refuses to vouch for what it did not read."""
    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "c.py", ["def other():", "    return 1"])
    assert_no_drifted_duplicate_functions([tmp_path])
    _write(tmp_path, "broken.py", ["def f(:"])
    with pytest.raises(AssertionError, match=r"broken.py"):
        assert_no_drifted_duplicate_functions([tmp_path])


def test_a_bom_file_is_compared(tmp_path: Path):
    _write(tmp_path, "b.py", _baseline("    scaled = scaled * 2"))
    (tmp_path / "a.py").write_bytes(b"\xef\xbb\xbf" + (NEWLINE.join(_baseline()) + NEWLINE).encode("utf-8"))
    assert [g.name for g in find_drifted_duplicate_functions([tmp_path])] == ["_fit_baseline"]


def test_async_copies_that_drifted_are_reported(tmp_path: Path):
    _write(tmp_path, "a.py", ["async " + line if line.startswith("def ") else line for line in _baseline()])
    _write(tmp_path, "b.py", ["async " + line if line.startswith("def ") else line for line in _baseline("    scaled = scaled * 2")])
    assert [g.name for g in find_drifted_duplicate_functions([tmp_path])] == ["_fit_baseline"]
    _write(tmp_path, "b.py", ["async " + line if line.startswith("def ") else line for line in _baseline()])
    assert find_drifted_duplicate_functions([tmp_path]) == []


def test_a_drifted_default_is_compared_not_split(tmp_path: Path):
    _write(tmp_path, "a.py", [line.replace("seed)", "seed, n=5)") for line in _baseline()])
    _write(tmp_path, "b.py", [line.replace("seed)", "seed, n=10)") for line in _baseline()])
    groups = find_drifted_duplicate_functions([tmp_path])
    assert [(g.name, len(g.sites)) for g in groups] == [("_fit_baseline", 2)]
    _write(tmp_path, "b.py", [line.replace("seed)", "seed, n=5)") for line in _baseline()])
    assert find_drifted_duplicate_functions([tmp_path]) == []


def test_a_fallback_def_under_try_is_collected(tmp_path: Path):
    fallback = ["try:", "    from fast import _fit_baseline", "except ImportError:"] + ["    " + line for line in _baseline("    scaled = scaled * 2")]
    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "b.py", fallback)
    assert [g.name for g in find_drifted_duplicate_functions([tmp_path])] == ["_fit_baseline"]


def test_a_stale_allow_entry_fails(tmp_path: Path):
    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "b.py", _baseline())
    with pytest.raises(AssertionError, match="no longer name a drifted group"):
        assert_no_drifted_duplicate_functions([tmp_path], allow=["_fit_baseline"])
    assert_no_drifted_duplicate_functions([tmp_path])


def test_an_empty_corpus_fails(tmp_path: Path):
    with pytest.raises(AssertionError, match="parsed"):
        assert_no_drifted_duplicate_functions([tmp_path])


def test_overload_stubs_are_not_copies_of_each_other(tmp_path: Path):
    """The @overload stubs of one function share a name and differ in their annotations, not in their behaviour."""
    _write(
        tmp_path,
        "api.py",
        [
            "from typing import overload",
            "@overload",
            "def build_prompt(x: int) -> str: ...",
            "@overload",
            "def build_prompt(x: str) -> str:",
            "    '''Stub for strings.'''",
            "    ...",
            "@overload",
            "def build_prompt(x: bytes) -> str:",
            "    ...",
            "def build_prompt(x):",
            "    return str(x)",
        ],
    )
    assert find_drifted_duplicate_functions([tmp_path]) == []


_KEY_OF_SPPAS = [
    "import unicodedata",
    "",
    "",
    "def key_of(word: str) -> str:",
    '    """The join key of a spelling: lower case, no accent mark."""',
    '    plain = unicodedata.normalize("NFD", word.lower())',
    '    return "".join(ch for ch in plain if unicodedata.category(ch) != "Mn")',
]
_KEY_OF_PHONITALIA = [
    "import unicodedata",
    "",
    "",
    "def key_of(word: str) -> str:",
    '    """The join key of a spelling: lower case, no apostrophe accent, no accent mark."""',
    '    plain = unicodedata.normalize("NFD", word.lower().replace("\'", ""))',
    '    return "".join(ch for ch in plain if unicodedata.category(ch) != "Mn")',
]


def test_known_glossum_pair_groups_at_the_threshold(tmp_path: Path):
    """The key_of copies of glossum's sppas_it and phonitalia_it differ by one ``.replace`` call.

    Their similarity came out at 0.93 on Python 3.14 and 0.44 on Python 3.11, because ``ast.dump`` spells the
    empty ``args``/``keywords`` lists differently across versions. Pinned here so the grouping cannot depend on the
    interpreter again.
    """
    _write(tmp_path, "sppas_it.py", _KEY_OF_SPPAS)
    _write(tmp_path, "phonitalia_it.py", _KEY_OF_PHONITALIA)
    groups = find_drifted_duplicate_functions([tmp_path])
    assert [g.name for g in groups] == ["key_of"], [str(g) for g in groups]
    assert groups[0].similarity >= 0.90


def test_body_dump_is_the_same_text_on_every_interpreter():
    """Pins the canonical rendering: it must not carry an empty ``args=[]`` or ``keywords=[]`` that one version omits."""
    import ast

    from py_ci_shared.drifted_duplicate_functions import _body_dump

    fn = ast.parse("def f(x):\n    return g(x)\n").body[0]
    assert isinstance(fn, ast.FunctionDef)
    assert _body_dump(fn) == "[][Return(value=Call(func=Name(id='g'),args=[Name(id='x')]))]"


def test_the_report_names_each_copy_by_its_path_under_the_root_not_the_absolute_path(tmp_path):
    body = "def helper(x):\n    y = x + 1\n    z = y * 2\n    w = z - 3\n    v = w * w\n    u = v + y\n    return u\n"
    (tmp_path / "a.py").write_text(body, encoding="utf-8")
    (tmp_path / "b.py").write_text(body.replace("- 3", "- 4"), encoding="utf-8")
    with pytest.raises(AssertionError) as raised:
        assert_no_drifted_duplicate_functions([tmp_path])
    message = str(raised.value)
    assert "a.py:1" in message and "b.py:1" in message
    assert tmp_path.as_posix() not in message.replace("\\", "/")


def test_only_functions_that_share_a_name_and_signature_are_rendered(tmp_path: Path, monkeypatch):
    """The canonical rendering of a body is the cost of this gate (14.8 s on mlframe); a function nobody else shares a name with needs none."""
    from py_ci_shared import drifted_duplicate_functions as gate

    _write(tmp_path, "a.py", [*_baseline(), "", "def only_here(x):", "    return x + 1"])
    _write(tmp_path, "b.py", [*_baseline("    n += 0"), "", "def also_only_here(x):", "    return x + 2"])
    rendered: list[str] = []
    real = gate._body_dump

    def counting(fn):
        rendered.append(fn.name)
        return real(fn)

    monkeypatch.setattr(gate, "_body_dump", counting)
    groups = find_drifted_duplicate_functions([tmp_path])
    assert [g.name for g in groups] == ["_fit_baseline"]
    assert sorted(rendered) == ["_fit_baseline", "_fit_baseline"]


def test_the_display_path_is_computed_only_for_a_reported_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every module-level function of the tree used to get its display path up front; only the members of a reported group need one."""
    from py_ci_shared import drifted_duplicate_functions as module

    _write(tmp_path, "a.py", _baseline())
    _write(tmp_path, "b.py", _baseline("    total += 1"))
    for i in range(30):
        _write(tmp_path, f"solo{i}.py", [f"def only_{i}(x):", f"    return x + {i}"])
    asked: list[int] = []
    real = module._under_roots
    monkeypatch.setattr(module, "_under_roots", lambda path, roots: asked.append(1) or real(path, roots))
    groups = find_drifted_duplicate_functions([tmp_path])
    assert [g.name for g in groups] == ["_fit_baseline"]
    assert len(asked) == 2  # the two members of the one reported group
