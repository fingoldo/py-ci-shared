"""Tests for py_ci_shared.cuda_memory_share_gates."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.cuda_memory_share_gates import RULE, assert_cuda_memory_share_gates, find_cuda_memory_share_gates

BOM = b"\xef\xbb\xbf"


def _find(root, **kw):
    return find_cuda_memory_share_gates(root, use_git=False, **kw)


def _corpus(tmp_path: Path, files: dict) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


def _found(tmp_path: Path, body: str, head: str = ""):
    src = head + "\n\ndef run(free, room, need, per_col, free_b, other):\n" + "".join("    " + line + "\n" for line in body.splitlines())
    return _find(_corpus(tmp_path, {"m.py": src.encode()}))


def test_a_share_of_the_free_memory_is_reported(tmp_path):
    found = _found(tmp_path, "return need <= 0.5 * free")
    assert [(f.line, f.rule) for f in found] == [(4, RULE)] and "0.5" in found[0].message


def test_a_share_on_either_side_and_a_called_room_figure_are_reported(tmp_path):
    found = _found(tmp_path, "a = free_b * 0.35\nb = (0.25 * device_room(cp)) // per_col")
    assert [f.line for f in found] == [4, 5]


def test_an_integer_division_of_the_room_is_reported(tmp_path):
    found = _found(tmp_path, "a = room // 5\nb = free / 4")
    assert [f.line for f in found] == [4, 5] and "divided by 5" in found[0].message


def test_a_module_constant_named_as_a_fraction_is_resolved(tmp_path):
    assert len(_found(tmp_path, "return _BUDGET_FRACTION * free", "_BUDGET_FRACTION = 0.25")) == 1
    assert _found(tmp_path, "return _RETRY_BACKOFF * free", "_RETRY_BACKOFF = 0.25") == []


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    body = "\n".join(
        [
            "a = need * 1.1 + (5 << 20) <= free",
            "b = (room - (5 << 20)) // per_col",
            "c = free * 2",
            "d = free / 1",
            "e = other * 0.5",
            "f = other // 5",
            "g = max(0.5, 0.25) * need",
        ]
    )
    assert _found(tmp_path, body) == []


def test_the_marker_with_a_reason_suppresses_and_an_empty_one_does_not(tmp_path):
    assert _found(tmp_path, "a = free * 0.6  # share-ok: the configured pool limit") == []
    assert len(_found(tmp_path, "a = free * 0.6  # share-ok:")) == 1


def test_a_marker_on_any_line_of_the_statement_counts(tmp_path):
    assert _found(tmp_path, "a = (\n    free * 0.6  # share-ok: the configured pool limit\n)") == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    src = b"def f(need, free):\n    return need <= 0.5 * free\n"
    plain = _find(_corpus(tmp_path / "a", {"m.py": src}))
    bom = _find(_corpus(tmp_path / "b", {"m.py": BOM + src}))
    assert [(f.line, f.rule) for f in plain] == [(2, RULE)] and [(f.line, f.rule) for f in bom] == [(2, RULE)]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"broken.py": b"def broken(:\n", "ok.py": b"x = 1\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken.py"):
        _find(root)
    assert _find(root, allow_unparsed=True) == []


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        _find(_corpus(tmp_path, {"notes.txt": b"x"}), min_files=1)


def test_assert_message_and_baseline(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")
    root = _corpus(tmp_path / "src", {"m.py": b"def f(need, free):\n    return need <= 0.5 * free\n"})
    with pytest.raises(AssertionError, match=r"m.py:2.*share-ok"):
        assert_cuda_memory_share_gates(root, use_git=False)
    baseline = tmp_path / "baseline.json"
    with pytest.raises(pytest.skip.Exception):
        assert_cuda_memory_share_gates(root, baseline_path=baseline, refresh=True, use_git=False)
    data = json.loads(baseline.read_text(encoding="utf-8"))
    for key, entry in data["entries"].items():
        entry["note"] = (
            f"The finding {key} is seeded by tests/test_cuda_memory_share_gates.py::test_assert_message_and_baseline to exercise the baseline branch of the gate, and it is not a defect in repo code."
        )
    baseline.write_bytes(json.dumps(data, indent=2, sort_keys=True).encode("utf-8"))
    assert_cuda_memory_share_gates(root, baseline_path=baseline, use_git=False)
    (root / "n.py").write_bytes(b"def f(need, room):\n    return need <= 0.25 * room\n")
    with pytest.raises(pytest.fail.Exception):
        assert_cuda_memory_share_gates(root, baseline_path=baseline, use_git=False)


@pytest.mark.parametrize(
    "block",
    ["async for x in xs:", "for x in xs:", "async with lock:", "with lock:", "while xs:", pytest.param("match xs:\n        case _:", marks=pytest.mark.skipif(not hasattr(ast, "Match"), reason="3.10+"))],
)
def test_the_marker_of_another_statement_does_not_cover_the_block(tmp_path, block):
    indent = "    " * (3 if "match" in block else 2)
    body = f"async def f(free, xs, lock):\n    {block}\n{indent}a = 1  # share-ok: a pool limit\n{indent}if a > free * 0.5:\n{indent}    b = 2\n"
    assert len(_find(_corpus(tmp_path, {"m.py": body.encode()}))) == 1
    assert _find(_corpus(tmp_path, {"m.py": body.replace("0.5:", "0.5:  # share-ok: measured").encode()})) == []
