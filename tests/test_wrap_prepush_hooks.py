"""``wrap_prepush_hooks``: heavy pre-push hooks go behind the host gate lock, everything else stays byte for byte."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from py_ci_shared import wrap_prepush_hooks as wph

_LOCK = "python -m host_gate_lock"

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


_HOOK = """\
repos:
  - repo: local
    hooks:
      - id: t
        entry: {entry}
        language: system
{stages}
"""


@pytest.mark.parametrize(
    "stages",
    [
        "        stages: [pre-push]",
        "        stages:\n          - pre-push",
        "        stages:\n        - pre-push",
        '        stages: ["pre-push"]',
        "        stages: [push]",
        "        stages: [\n          pre-push,\n          manual,\n        ]",
        "default_stages: [pre-push]",
        "default_stages:\n  - push",
    ],
)
def test_every_yaml_spelling_of_the_stage_is_read(stages: str) -> None:
    """Only ``stages: [pre-push]`` on one line used to count, and the meta test then passed for a heavy hook outside the lock."""
    text = _HOOK.format(entry="pytest tests", stages=stages)
    assert wph.find_unwrapped(text) == ["t"]
    new, report = wph.wrap_text(text)
    assert report == wph.Wrapped(done=["t"], skipped=[])
    assert _entries(new) == {"t": f"{_LOCK} --label t --min-headroom-gib 30 -- pytest tests"}
    assert wph.find_unwrapped(new) == []


def test_all_lines_of_a_plain_entry_are_the_command() -> None:
    """The continuation lines used to be dropped, so the gate silently ran a smaller command."""
    text = _HOOK.format(entry="pytest tests/a\n          tests/b\n          -q  # all of it", stages="        stages: [pre-push]")
    new, report = wph.wrap_text(text)
    assert report.done == ["t"]
    assert _entries(new)["t"] == f"{_LOCK} --label t --min-headroom-gib 30 -- pytest tests/a tests/b -q"
    assert "# all of it" in new


def test_a_trailing_comment_stays_a_comment_when_the_command_is_folded() -> None:
    command = "pytest " + " ".join(f"tests/test_module_number_{n}.py" for n in range(14))
    new, _ = wph.wrap_text(_HOOK.format(entry=f"{command}  # slow", stages="        stages: [pre-push]"))
    assert _entries(new)["t"] == f"{_LOCK} --label t --min-headroom-gib 30 -- {command}"
    assert "entry: >-  # slow\n" in new


def test_a_blank_first_line_of_a_folded_entry_does_not_set_the_indentation() -> None:
    new, report = wph.wrap_text(_HOOK.format(entry=">-\n\n          pytest tests/a\n          -q", stages="        stages: [pre-push]"))
    assert report.done == ["t"]
    assert _entries(new)["t"] == f"{_LOCK} --label t --min-headroom-gib 30 -- pytest tests/a -q"


@pytest.mark.parametrize("stages", ["        stages: [pre-commit, pre-push]", "        stages: [push, commit-msg]", "default_install_hook_types: [pre-commit, pre-push]"])
def test_a_heavy_hook_that_also_runs_at_commit_is_reported_not_wrapped(stages: str) -> None:
    """``git commit`` holds the index lock while its hooks run, so a hook that queues there blocks every other session in the clone."""
    text = _HOOK.format(entry="pytest tests", stages=stages)
    new, report = wph.wrap_text(text)
    assert new == text and report.done == []
    assert len(report.skipped) == 1 and report.skipped[0].startswith("t: ") and "stages: [pre-push]" in report.skipped[0]
    assert wph.find_unwrapped(text) == ["t"]


def test_a_hook_without_stages_is_not_a_pre_push_hook_where_no_pre_push_hook_is_installed() -> None:
    assert wph.find_unwrapped(_HOOK.format(entry="pytest tests", stages="")) == []


def test_an_alias_or_anchor_is_left_for_a_hand_edit() -> None:
    text = _HOOK.format(entry="&run pytest tests", stages="        stages: [pre-push]") + "      - id: u\n        entry: *run\n        stages: [pre-push]\n"
    new, report = wph.wrap_text(text)
    assert new == text and [note.split(":")[0] for note in report.skipped] == ["t", "u"]


def test_every_line_keeps_its_own_ending() -> None:
    long_cmd = "pytest " + " ".join(f"tests/test_module_number_{n}.py" for n in range(14))
    text = _HOOK.format(entry="pytest tests/a  # c", stages="        stages: [pre-push]")
    text += f"      - id: long\n        entry: {long_cmd}\n        stages: [pre-push]\n      - id: folded\n        entry: >-\n          pytest tests/b\n        stages: [pre-push]\n"
    crlf, _ = wph.wrap_text(text.replace("\n", "\r\n"))
    unix, report = wph.wrap_text(text)
    assert report.done == ["t", "long", "folded"]
    assert crlf == unix.replace("\n", "\r\n")
    mixed = "# made on Linux\n" + text.replace("\n", "\r\n")
    assert wph.wrap_text(mixed)[0] == "# made on Linux\n" + crlf


def test_write_keeps_the_line_endings_of_the_file(tmp_path: Path) -> None:
    path = tmp_path / ".pre-commit-config.yaml"
    path.write_bytes(_CONFIG.replace("\n", "\r\n").encode("utf-8"))
    assert wph.main([str(tmp_path), "--write"]) == 0
    written = path.read_bytes()
    assert b"host_gate_lock" in written and written.count(b"\n") == written.count(b"\r\n") == _CONFIG.count("\n")


def test_a_config_that_is_not_yaml_is_an_error_not_a_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / ".pre-commit-config.yaml"
    path.write_bytes(b"repos: [py_ci_shared\n")
    assert wph.main([str(tmp_path), "--write"]) == 2
    assert "not valid YAML" in capsys.readouterr().err
    assert path.read_bytes() == b"repos: [py_ci_shared\n"
    with pytest.raises(yaml.YAMLError):
        wph.assert_pre_push_hooks_under_lock(path)


_FLOW = """\
repos:
  - repo: local
    hooks:
      - {{id: tests, name: my tests, {entry}, language: system, stages: [pre-push], pass_filenames: false, always_run: true}}
      - {{id: lint, name: lint, entry: ruff check, language: system}}
"""
_BLOCK = """\
repos:
  - repo: local
    hooks:
      - id: {id}
        name: my tests
        {entry}
        language: system
        stages: [pre-push]
"""


def _wrapped_entry(old: str) -> str:
    """The entry of the first hook of *old* once it is wrapped; everything else must be as it was."""
    new, report = wph.wrap_text(old)
    assert len(report.done) == 1 and report.skipped == []
    before, after = yaml.safe_load(old), yaml.safe_load(new)
    entry = after["repos"][0]["hooks"][0].pop("entry")
    before["repos"][0]["hooks"][0].pop("entry")
    assert before == after
    return str(entry)


@pytest.mark.parametrize("command", ["python -m pytest tests -q -p no:randomly", "pytest tests -q " + "-k " + "a_long_name_" * 12])
def test_a_hook_in_braces_keeps_its_entry_on_the_line(command: str) -> None:
    """A folded block cannot stand in braces: the config was no YAML any more, and no commit and no push worked."""
    assert _wrapped_entry(_FLOW.format(entry=f"entry: {command}")) == f"{_LOCK} --label tests --min-headroom-gib 30 -- {command}"


@pytest.mark.parametrize("filler", ["", "tests/some/longer/path " * 6])
def test_a_space_before_the_colon_and_two_spaces_in_quotes_stay_what_they_are(filler: str) -> None:
    command = f'pytest {filler}-k "a  b" tests'
    assert _wrapped_entry(_BLOCK.format(id="tests", entry=f"entry : {command}")) == f"{_LOCK} --label tests --min-headroom-gib 30 -- {command}"


def test_an_id_with_a_space_is_one_argument_of_the_lock() -> None:
    assert _wrapped_entry(_BLOCK.format(id="run tests", entry="entry: pytest -q")).startswith(f"{_LOCK} --label 'run tests' --min")


def test_an_edit_that_would_change_something_else_is_left_to_a_person() -> None:
    """The id goes into the entry, where a ``#`` behind a space starts a comment."""
    text = _BLOCK.format(id='"a #1"', entry="entry: pytest -q")
    new, report = wph.wrap_text(text)
    assert new == text and report.done == [] and "wrap it by hand" in report.skipped[0]
