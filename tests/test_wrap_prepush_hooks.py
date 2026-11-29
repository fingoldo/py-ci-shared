"""``wrap_prepush_hooks``: heavy pre-push hooks go behind the host gate lock, everything else stays byte for byte."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from py_ci_shared import wrap_prepush_hooks as wph

_LOCK = "python -m py_ci_shared.host_gate_lock"

_CONFIG = """\
repos:
  - repo: local
    hooks:
      # Whole-project type check; blocks every push.
      - id: mypy-full
        name: "mypy (whole project)"
        entry: python -m py_ci_shared.mypy_gate --min-files 100 src/pkg
        language: system
        stages: [pre-push]
      - id: unit-smoke
        name: smoke tests
        entry: pytest tests/smoke -x -q
        language: system
        stages: [pre-push]
      - id: lint
        name: ruff on commit
        entry: python -m ruff check src
        language: system
        stages: [pre-commit]
      - id: heavy-on-commit-only
        name: pytest at commit
        entry: pytest tests/fast
        language: system
        stages: [pre-commit]
      - id: vulture
        name: dead code
        entry: python -m vulture src
        language: system
        stages: [pre-push]
"""


def _entries(text: str) -> dict[str, str]:
    cfg = yaml.safe_load(text)
    return {h["id"]: " ".join(str(h["entry"]).split()) for repo in cfg["repos"] for h in repo["hooks"]}


def test_only_the_heavy_pre_push_hooks_are_wrapped() -> None:
    new, report = wph.wrap_text(_CONFIG)
    entries = _entries(new)
    assert report.done == ["mypy-full", "unit-smoke"] and report.skipped == []
    assert entries["mypy-full"] == f"{_LOCK} --label mypy-full --min-headroom-gib 30 -- python -m py_ci_shared.mypy_gate --min-files 100 src/pkg"
    assert entries["unit-smoke"].endswith("-- pytest tests/smoke -x -q")
    assert entries["lint"] == "python -m ruff check src", "a pre-commit hook must never queue: it would hold git's index lock hostage"
    assert entries["heavy-on-commit-only"] == "pytest tests/fast"
    assert entries["vulture"] == "python -m vulture src", "a light pre-push hook does not need the queue"


def test_nothing_but_the_entries_changes() -> None:
    new, _ = wph.wrap_text(_CONFIG)
    kept = [line for line in _CONFIG.splitlines() if not line.lstrip().startswith("entry:") or "vulture" in line or "ruff" in line or "tests/fast" in line]
    assert all(line in new.splitlines() for line in kept), "comments, names and stages are kept byte for byte"
    assert "# Whole-project type check; blocks every push." in new


def test_a_second_pass_changes_nothing() -> None:
    once, _ = wph.wrap_text(_CONFIG)
    twice, report = wph.wrap_text(once)
    assert twice == once and report.done == []


def test_a_long_command_is_folded_and_still_parses_to_the_same_command() -> None:
    long_cmd = "pytest " + " ".join(f"tests/test_module_number_{n}.py" for n in range(14))
    text = f"repos:\n  - repo: local\n    hooks:\n      - id: big\n        entry: {long_cmd}\n        language: system\n        stages: [pre-push]\n"
    new, report = wph.wrap_text(text)
    assert report.done == ["big"]
    assert max(len(line) for line in new.splitlines()) <= 140, "yamllint's line limit still holds"
    assert _entries(new)["big"] == f"{_LOCK} --label big --min-headroom-gib 30 -- {long_cmd}"


def test_an_existing_folded_entry_gets_the_wrapper_as_its_first_line() -> None:
    text = (
        "repos:\n  - repo: local\n    hooks:\n      - id: locked-smoke\n        entry: >-\n"
        "          python scripts/run_it.py tests/a.py\n          tests/b.py -q\n        language: system\n        stages: [pre-push]\n"
    )
    new, report = wph.wrap_text(text, also=("run_it.py",))
    assert report.done == ["locked-smoke"]
    assert _entries(new)["locked-smoke"] == f"{_LOCK} --label locked-smoke --min-headroom-gib 30 -- python scripts/run_it.py tests/a.py tests/b.py -q"


@pytest.mark.parametrize("entry", ['"pytest tests/a"', "'pytest tests/a'", "|\n          pytest tests/a\n          pytest tests/b"])
def test_a_quoted_or_literal_entry_is_reported_not_guessed(entry: str) -> None:
    text = f"repos:\n  - repo: local\n    hooks:\n      - id: odd\n        entry: {entry}\n        language: system\n        stages: [pre-push]\n"
    new, report = wph.wrap_text(text)
    assert new == text and report.done == [] and report.skipped and report.skipped[0].startswith("odd:")
    assert wph.find_unwrapped(text) == ["odd"], "a heavy hook that cannot be wrapped automatically still counts as outside the lock"


def test_a_hook_already_behind_a_local_lock_script_is_left_alone() -> None:
    text = "repos:\n  - repo: local\n    hooks:\n      - id: m\n        entry: python scripts/host_gate_lock.py --label m -- pytest tests\n        stages: [pre-push]\n"
    assert wph.wrap_text(text)[0] == text


def test_find_unwrapped_names_the_hooks_outside_the_lock() -> None:
    assert wph.find_unwrapped(_CONFIG) == ["mypy-full", "unit-smoke"]
    assert wph.find_unwrapped(wph.wrap_text(_CONFIG)[0]) == []


def test_the_assertion_names_the_hooks_and_the_fix(tmp_path: Path) -> None:
    path = tmp_path / ".pre-commit-config.yaml"
    path.write_bytes(_CONFIG.encode("utf-8"))
    with pytest.raises(AssertionError, match=r"mypy-full.*unit-smoke.*wrap_prepush_hooks"):
        wph.assert_pre_push_hooks_under_lock(path)
    path.write_bytes(wph.wrap_text(_CONFIG)[0].encode("utf-8"))
    wph.assert_pre_push_hooks_under_lock(path)


def test_the_command_line_prints_a_diff_and_writes_only_with_write(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / ".pre-commit-config.yaml"
    path.write_bytes((_CONFIG + "# uses py_ci_shared in its other hooks\n").encode("utf-8"))
    before = path.read_bytes()
    assert wph.main([str(tmp_path)]) == 0
    assert path.read_bytes() == before and "dry run" in capsys.readouterr().out
    assert wph.main([str(tmp_path), "--write"]) == 0
    assert b"host_gate_lock" in path.read_bytes()


def test_a_config_that_never_mentions_py_ci_shared_is_not_touched(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / ".pre-commit-config.yaml"
    bare = _CONFIG.replace("py_ci_shared.mypy_gate", "mypy")
    path.write_bytes(bare.encode("utf-8"))
    assert wph.main([str(tmp_path), "--write"]) == 2
    assert path.read_bytes() == bare.encode("utf-8")
    assert "never mentions py_ci_shared" in capsys.readouterr().err
