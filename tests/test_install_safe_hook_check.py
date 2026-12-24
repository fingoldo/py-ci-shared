"""``install_safe_hook``: it refuses to patch a hook whose interpreter cannot run the wrapper, and ``--check`` reports a clone whose hooks are
missing or not patched without writing anything."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from _git_repo_helper import make_repo

from py_ci_shared import cli, safe_precommit
from py_ci_shared import install_safe_hook as mod

REPO_ROOT = Path(__file__).resolve().parents[1]
MISSING = "/nonexistent-py-ci-shared-test/python3"

_TEMPLATE = f"""#!/bin/sh
INSTALL_PYTHON='{MISSING}'
ARGS=(hook-impl --config=.pre-commit-config.yaml --hook-type=pre-commit)
if [ -x "$INSTALL_PYTHON" ]; then
    exec "$INSTALL_PYTHON" -mpre_commit "${{ARGS[@]}}"
fi
"""


def _hooks(tmp_path, monkeypatch, text=_TEMPLATE):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text(text, encoding="utf-8")
    monkeypatch.setattr(mod, "_hooks_dir", lambda repo=None: hooks)
    monkeypatch.chdir(tmp_path)  # not a repository, so no .pre-commit-config.yaml says which hooks are in use
    return hooks / "pre-commit"


def test_the_probe_names_an_interpreter_that_cannot_import_the_wrapper(tmp_path, monkeypatch):
    py = tmp_path / "python"
    py.write_text("", encoding="utf-8")
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, b"", b"No module named 'py_ci_shared'"))
    problem = mod._interpreter_problem(_TEMPLATE.replace(MISSING, str(py)))
    assert problem and str(py) in problem and "pre-commit install -f" in problem


def test_a_missing_interpreter_is_left_to_pre_commit_fallback():
    assert mod._interpreter_problem(_TEMPLATE) is None


def test_main_refuses_to_patch_when_the_probe_fails(tmp_path, monkeypatch):
    hook = _hooks(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "_interpreter_problem", lambda text: "the hook's interpreter cannot run the wrapper")
    assert mod.main([]) == 1
    assert "-mpre_commit" in hook.read_text(encoding="utf-8")


def test_check_reports_an_unpatched_hook(tmp_path, monkeypatch, capsys):
    _hooks(tmp_path, monkeypatch)
    assert mod.main(["--check"]) == 1
    assert "pre-commit" in capsys.readouterr().out


def test_check_passes_once_the_hook_is_patched(tmp_path, monkeypatch):
    _hooks(tmp_path, monkeypatch)
    assert mod.main([]) == 0
    assert mod.main(["--check"]) == 0


def test_the_wrapper_names_the_missing_pre_commit(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "pre_commit.main", None)
    monkeypatch.setattr(safe_precommit, "patch_stash_restore", lambda committing=False: False)
    assert safe_precommit.main([]) == 1
    assert "pre-commit is not installed in" in capsys.readouterr().err


def test_the_hook_manifest_declares_the_check_as_manual_only():
    text = (REPO_ROOT / ".pre-commit-hooks.yaml").read_text(encoding="utf-8")
    block = text[text.index("id: py-ci-shared-hooks-patched") :]
    block = block[: block.find("\n- id:", 1) if "\n- id:" in block[1:] else len(block)]
    assert "install_safe_hook --check" in block and "stages: [manual]" in block


def _clone(tmp_path: Path, config: str, *hooks: str) -> Path:
    repo = make_repo(tmp_path / "clone", {".pre-commit-config.yaml": config})
    hooks_dir = repo / ".git" / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    for name in hooks:
        (hooks_dir / name).write_bytes(_TEMPLATE.encode("utf-8"))
    return repo


def _command_line(repo: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    return subprocess.run([sys.executable, "-m", "py_ci_shared.install_safe_hook", *args], cwd=repo, env=env, capture_output=True, text=True, check=False, timeout=60)


@pytest.mark.parametrize("args, code", [(["--check"], 1), (["--bogus"], 2), (["--check", "extra"], 2)])
def test_the_arguments_of_the_command_line_are_read_and_none_of_these_writes(tmp_path: Path, args: list[str], code: int) -> None:
    """``main()`` without a list used to ignore them: ``--check`` patched the hook and exited 0."""
    repo = _clone(tmp_path, "repos: []\n", "pre-commit")
    done = _command_line(repo, *args)
    assert done.returncode == code, done.stdout + done.stderr
    assert (repo / ".git" / "hooks" / "pre-commit").read_bytes() == _TEMPLATE.encode("utf-8")
    assert _command_line(repo).returncode == 0
    assert _command_line(repo, "--check").returncode == 0


_PUSH_HOOK = "repos:\n  - repo: local\n    hooks:\n      - id: a\n        name: a\n        entry: a\n        language: system\n        stages: {stages}\n"


@pytest.mark.parametrize(
    "config, missing",
    [
        ("repos: []\n", []),
        ("default_install_hook_types: [pre-commit, pre-push]\nrepos: []\n", ["pre-push"]),
        ("default_stages: [pre-push]\nrepos: []\n", ["pre-push"]),
        (_PUSH_HOOK.format(stages="[pre-push]"), ["pre-push"]),
        (_PUSH_HOOK.format(stages="[push, commit-msg]"), ["pre-push", "commit-msg"]),
        (_PUSH_HOOK.format(stages="\n          - pre-merge-commit\n          - manual"), ["pre-merge-commit"]),
        (_PUSH_HOOK.format(stages="[manual]"), []),
    ],
)
def test_check_names_the_hooks_that_the_configuration_uses_and_the_clone_lacks(tmp_path: Path, monkeypatch, capsys, config: str, missing: list[str]) -> None:
    repo = _clone(tmp_path, config, "pre-commit")
    monkeypatch.chdir(repo)
    assert mod.main([]) == 0
    capsys.readouterr()
    assert mod.main(["--check"]) == (1 if missing else 0)
    out = capsys.readouterr().out
    flags = " ".join(f"--hook-type {name}" for name in missing)
    assert (f"`python -m pre_commit install {flags}`" in out) is bool(missing), out
    for name in missing:
        (repo / ".git" / "hooks" / name).write_bytes(_TEMPLATE.encode("utf-8").replace(b"-mpre_commit", b"-m py_ci_shared.safe_precommit"))
    assert mod.main(["--check"]) == 0


def test_a_clone_without_any_hook_is_reported_once_with_one_command(tmp_path: Path, monkeypatch, capsys) -> None:
    repo = _clone(tmp_path, "default_install_hook_types: [pre-commit, pre-push]\nrepos: []\n")
    monkeypatch.chdir(repo)
    assert mod.main(["--check"]) == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and "pre_commit install --hook-type pre-commit --hook-type pre-push" in out[0]


def test_missing_hooks_problem_is_silent_when_there_is_nothing_to_install(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert mod.missing_hooks_problem(plain) is None
    (plain / ".pre-commit-config.yaml").write_text("repos: []\n", encoding="utf-8")
    assert mod.missing_hooks_problem(plain) is None, "not a git repository"
    assert mod.missing_hooks_problem(_clone(tmp_path, "repos: []\n", "pre-commit")) is None


def test_a_clone_that_uses_other_hooks_only_needs_no_pre_commit_hook(tmp_path: Path, monkeypatch, capsys) -> None:
    config = "default_install_hook_types: [pre-push]\ndefault_stages: [pre-push]\nrepos: []\n"
    monkeypatch.chdir(_clone(tmp_path, config, "pre-push"))
    monkeypatch.delenv("GIT_DIR", raising=False)
    assert mod.main([]) == 0
    assert mod.main(["--check"]) == 0
    said = capsys.readouterr()
    assert "does not exist" not in said.out + said.err and "pre-push is patched" in said.out


@pytest.mark.parametrize("repos", ["\n  -\n  - repo: local\n    hooks:\n      -\n      - {id: a, stages: [pre-push]}\n", " abc\n", "\n  - repo: local\n    hooks: abc\n"])
def test_a_config_with_an_odd_entry_ends_nothing(tmp_path: Path, repos: str) -> None:
    """``py-ci-shared run-all`` asks this for a warning only, and it ended with a traceback before its first gate."""
    problem = mod.missing_hooks_problem(_clone(tmp_path, f"repos:{repos}", "pre-commit"))
    assert (problem is not None and "pre-push" in problem) is ("pre-push" in repos)


def test_run_all_warns_about_missing_hooks_except_on_ci(tmp_path: Path, monkeypatch, capsys) -> None:
    config = "default_install_hook_types: [pre-push]\nrepos: []\n"
    repo = _clone(tmp_path, config)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1"\n[tool.py_ci_shared]\nenable = ["debris"]\n', encoding="utf-8")
    monkeypatch.delenv("CI", raising=False)
    code = cli.main(["run-all", "--repo", str(repo)])
    assert "WARNING" in (err := capsys.readouterr().err) and "--hook-type pre-push" in err
    monkeypatch.setenv("CI", "true")
    assert cli.main(["run-all", "--repo", str(repo)]) == code, "a warning does not change the result"
    assert "--hook-type" not in capsys.readouterr().err


def _hook_text(repo: Path, name: str) -> str:
    return (repo / ".git" / "hooks" / name).read_text(encoding="utf-8")


def test_every_hook_that_pre_commit_installs_is_patched_and_checked(tmp_path: Path, monkeypatch, capsys) -> None:
    """``pre-push`` stayed on plain pre-commit, which stashes there too: a push whose gates had passed failed on another session's commit."""
    from pre_commit.clientlib import HOOK_TYPES

    assert sorted(mod._HOOK_NAMES) == sorted(HOOK_TYPES)
    repo = _clone(tmp_path, "repos: []\n", *HOOK_TYPES)
    monkeypatch.chdir(repo)
    assert mod.main(["--check"]) == 1
    out = capsys.readouterr().out
    assert all(f"{name} is NOT patched" in out for name in HOOK_TYPES)
    assert mod.main([]) == 0
    assert all("-m py_ci_shared.safe_precommit" in _hook_text(repo, name) and "-mpre_commit" not in _hook_text(repo, name) for name in HOOK_TYPES)
    assert mod.main(["--check"]) == 0


def test_a_hook_of_another_tool_is_neither_patched_nor_reported(tmp_path: Path, monkeypatch, capsys) -> None:
    repo = _clone(tmp_path, "repos: []\n", "pre-commit")
    lfs = '#!/bin/sh\ngit lfs pre-push "$@"\n'
    (repo / ".git" / "hooks" / "pre-push").write_text(lfs, encoding="utf-8")
    monkeypatch.chdir(repo)
    assert mod.main([]) == 0 and mod.main(["--check"]) == 0
    assert _hook_text(repo, "pre-push") == lfs and "pre-push" not in "".join(capsys.readouterr())


def test_patching_names_the_right_hook_that_is_still_to_be_installed(tmp_path: Path, monkeypatch, capsys) -> None:
    """The text offered ``pre-merge-commit`` in every clone, and said nothing of the ``pre-push`` hook that the configuration uses."""
    repo = _clone(tmp_path, _PUSH_HOOK.format(stages="[pre-push]"), "pre-commit")
    monkeypatch.chdir(repo)
    assert mod.main([]) == 0
    said = "".join(capsys.readouterr())
    assert "`python -m pre_commit install --hook-type pre-push`" in said and "pre-merge-commit" not in said
    (repo / ".git" / "hooks" / "pre-commit").unlink()
    assert mod.main([]) == 1


def test_a_configuration_that_cannot_be_read_stops_neither_mode(tmp_path: Path, monkeypatch, caplog) -> None:
    repo = _clone(tmp_path, "repos: [\n", "pre-commit")
    monkeypatch.chdir(repo)
    assert mod.main([]) == 0 and mod.main(["--check"]) == 0
    assert mod.missing_hooks_problem(repo) is None
    assert ".pre-commit-config.yaml cannot be read" in caplog.text
