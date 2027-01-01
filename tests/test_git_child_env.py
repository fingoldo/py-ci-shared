"""git_child_env: a test that spawns git without scrubbing GIT_* is found; a scrubbed env, or no git spawn, is not."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import py_ci_shared.git_child_env as gce
from py_ci_shared.git_child_env import assert_no_new_unscrubbed_git_spawns, find_unscrubbed_git_spawns


def _tree(root: Path, rel: str, text: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return root


BAD_PY = 'import subprocess\n\ndef run(repo):\n    subprocess.run(["git", "commit", "-m", "x"], cwd=repo, check=True)\n'
BAD_PY_ENV = 'import os, subprocess\n\ndef run(repo):\n    subprocess.run(["git", "status"], cwd=repo, env={**os.environ, "LANG": "C"})\n'
GOOD_PY = 'import subprocess\nfrom py_ci_shared._core.git import git_env\n\ndef run(repo):\n    subprocess.run(["git", "status"], cwd=repo, env=git_env())\n'
GOOD_PY_LITERAL = (
    "import os, subprocess\n\ndef run(repo):\n"
    '    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}\n'
    '    subprocess.run(["git", "status"], cwd=repo, env=env)\n'
)
BAD_DART = "Future<void> run() async {\n  await Process.run('git', ['status'], workingDirectory: dir);\n}\n"
GOOD_DART = "Future<void> run() async {\n  await Process.run('git', ['status'], environment: _cleanEnv(), includeParentEnvironment: false);\n}\n"
# Scrubbed, but Dart merges it into the parent's environment, which still holds the hook's GIT_DIR.
MERGED_DART = "Future<void> run() async {\n  await Process.run('git', ['status'], environment: _cleanEnv());\n}\n"
# A map literal with no nested call: the body used to end at the closing quote of 'git', so this read as no environment.
LITERAL_DART = (
    "void run() {\n  Process.runSync(\n    'git',\n    ['status'],\n"
    "    environment: {for (final e in env.entries) if (!e.key.startsWith('GIT_')) e.key: e.value},\n"
    "    includeParentEnvironment: false,\n  );\n}\n"
)


@pytest.mark.parametrize("body", [BAD_PY, BAD_PY_ENV], ids=["no-env", "env-without-GIT"])
def test_python_git_spawn_without_scrubbed_env_is_found(tmp_path: Path, body: str) -> None:
    found = find_unscrubbed_git_spawns(_tree(tmp_path, "tests/test_repo.py", body))
    assert len(found) == 1
    assert next(iter(found)).startswith("tests/test_repo.py: subprocess.run(")


@pytest.mark.parametrize("body", [GOOD_PY, GOOD_PY_LITERAL], ids=["helper", "literal"])
def test_python_git_spawn_with_scrubbed_env_is_not_found(tmp_path: Path, body: str) -> None:
    assert find_unscrubbed_git_spawns(_tree(tmp_path, "tests/test_repo.py", body)) == {}


def test_dart_git_spawn_without_environment_is_found_and_with_it_is_not(tmp_path: Path) -> None:
    assert len(find_unscrubbed_git_spawns(_tree(tmp_path, "test/repo_test.dart", BAD_DART))) == 1
    assert find_unscrubbed_git_spawns(_tree(tmp_path, "test/repo_test.dart", GOOD_DART)) == {}


def test_a_git_spawn_outside_a_test_file_is_not_found(tmp_path: Path) -> None:
    assert find_unscrubbed_git_spawns(_tree(tmp_path, "src/release.py", BAD_PY), min_files=0) == {}


def test_a_recorded_spawn_passes_and_a_new_one_fails(tmp_path: Path) -> None:
    _tree(tmp_path, "tests/test_repo.py", BAD_PY)
    with pytest.raises(AssertionError):
        assert_no_new_unscrubbed_git_spawns(tmp_path)
    key = next(iter(find_unscrubbed_git_spawns(tmp_path)))
    _tree(tmp_path, "tool/meta/baselines/git_child_env.json", json.dumps({"accepted": {key: "runs in a tmp repo with no hooks"}}))
    assert_no_new_unscrubbed_git_spawns(tmp_path)


def test_dart_scrubbed_environment_merged_into_the_parent_is_found(tmp_path: Path) -> None:
    (description,) = find_unscrubbed_git_spawns(_tree(tmp_path, "test/repo_test.dart", MERGED_DART)).values()
    assert "includeParentEnvironment: false" in description


def test_dart_scrubbed_map_literal_without_a_nested_call_is_not_found(tmp_path: Path) -> None:
    assert find_unscrubbed_git_spawns(_tree(tmp_path, "test/repo_test.dart", LITERAL_DART)) == {}
    unscrubbed = LITERAL_DART.replace("if (!e.key.startsWith('GIT_')) ", "")
    (description,) = find_unscrubbed_git_spawns(_tree(tmp_path, "test/repo_test.dart", unscrubbed)).values()
    assert "neither drops GIT_*" in description


def test_a_helper_that_scrubs_git_by_name_or_by_its_returned_env_is_recognised(tmp_path):
    # audit 37-F27: `_without_git_hook_env` scrubs GIT_* and is not named like git_env/clean_env/scrub/strip
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_helper.py").write_text(
        "import os\n"
        "import subprocess\n"
        "\n"
        "def _without_git_hook_env():\n"
        "    return {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}\n"
        "\n"
        "def _hook_free():\n"
        "    return {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}\n"
        "\n"
        "def test_a():\n"
        "    subprocess.run(['git', 'status'], env=_without_git_hook_env())\n"
        "\n"
        "def test_b():\n"
        "    subprocess.run(['git', 'status'], env=_hook_free())\n",
        encoding="utf-8",
    )
    assert gce.find_unscrubbed_git_spawns(tmp_path) == {}


def test_a_helper_that_keeps_git_variables_is_still_flagged(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_helper.py").write_text(
        "import os\nimport subprocess\n\ndef _make_env():\n    return dict(os.environ)\n\n"
        "def test_a():\n    subprocess.run(['git', 'status'], env=_make_env())\n",
        encoding="utf-8",
    )
    assert len(gce.find_unscrubbed_git_spawns(tmp_path)) == 1


def test_a_repo_without_a_baseline_directory_fails_only_on_a_finding(tmp_path):
    # audit 37-F19: an absent tool/meta/baselines is fine when clean; a real unscrubbed spawn still fails
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_clean.py").write_text("def test_a():\n    assert 1 == 1\n", encoding="utf-8")
    gce.assert_no_new_unscrubbed_git_spawns(tmp_path)
    (tests / "test_spawn.py").write_text("import subprocess\n\ndef test_a():\n    subprocess.run(['git', 'status'])\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        gce.assert_no_new_unscrubbed_git_spawns(tmp_path)


def test_a_test_file_that_does_not_parse_is_a_finding_not_a_traceback(tmp_path):
    """Audit 41-T2: a syntax-error test file raised SourceParseError out of the gate; it must be reported like other unparsed files."""
    _tree(tmp_path, "tests/test_broken.py", "def run(:\n")
    found = find_unscrubbed_git_spawns(tmp_path)
    assert any("test_broken.py" in key for key in found)


@pytest.mark.parametrize(
    "helper",
    [
        'def _env():\n    """GIT_DIR of a hook stays in here."""\n    return dict(os.environ)\n',
        "def _env():\n    # GIT_DIR of a hook stays in here\n    return dict(os.environ)\n",
    ],
    ids=["docstring", "comment"],
)
def test_a_helper_that_only_talks_about_the_variables_drops_none(tmp_path: Path, helper: str) -> None:
    body = f"import os, subprocess\n\n\n{helper}\n\ndef run(repo):\n    subprocess.run(['git', 'status'], cwd=repo, env=_env())\n"
    (description,) = find_unscrubbed_git_spawns(_tree(tmp_path, "tests/test_repo.py", body)).values()
    assert "neither drops GIT_*" in description


@pytest.mark.parametrize("prefix", ["GIT_", "GIT"])
def test_a_helper_that_drops_the_variables_is_accepted_with_or_without_the_underscore(tmp_path: Path, prefix: str) -> None:
    helper = f"def _env():\n    return {{k: v for k, v in os.environ.items() if not k.startswith('{prefix}')}}\n"
    body = f"import os, subprocess\n\n\n{helper}\n\ndef run(repo):\n    subprocess.run(['git', 'status'], cwd=repo, env=_env())\n"
    assert find_unscrubbed_git_spawns(_tree(tmp_path, "tests/test_repo.py", body)) == {}


@pytest.mark.parametrize("binding", ["env: dict = {scrubbed}", "env, other = {scrubbed}, 1"], ids=["annotated", "unpacked"])
def test_an_environment_is_judged_by_its_value_however_it_is_assigned(tmp_path: Path, binding: str) -> None:
    for scrubbed, count in (("{k: v for k, v in os.environ.items() if k[:4] != 'GIT_'}", 0), ("dict(os.environ)", 1)):
        assignment = binding.replace("{scrubbed}", scrubbed)
        body = f"import os, subprocess\n\n\ndef run(repo):\n    {assignment}\n    subprocess.run(['git', 'status'], cwd=repo, env=env)\n"
        assert len(find_unscrubbed_git_spawns(_tree(tmp_path, "tests/test_repo.py", body))) == count


def test_python_files_are_read_by_the_walk_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Preparing the check reads no Python source: in a shared walk that would hold the bytes of the whole tree beside it."""
    from py_ci_shared._core import source

    _tree(tmp_path, "tests/test_spawn.py", "import subprocess\n\n\ndef test_a():\n    subprocess.run(['git', 'status'])\n")
    (tmp_path / "tests" / "test_latin.py").write_bytes("# caf\u00e9\n".encode("latin-1"))
    read: "list[str]" = []
    real = source.read_bytes_cached
    monkeypatch.setattr(source, "read_bytes_cached", lambda path: read.append(Path(path).name) or real(path))
    check = gce.assert_no_new_unscrubbed_git_spawns.per_file(tmp_path)
    assert read == []
    assert sorted(find_unscrubbed_git_spawns(tmp_path)) == ["tests/test_latin.py: unreadable", "tests/test_spawn.py: subprocess.run(['git', 'status'])"]
    assert sorted(find_unscrubbed_git_spawns(tmp_path, allow_unparsed=True)) == ["tests/test_spawn.py: subprocess.run(['git', 'status'])"]
    assert len(list(check.files_or_root)) == 2


def test_no_source_is_cut_out_for_a_file_that_spawns_no_git(monkeypatch):
    """The text of every value assigned in every test file was built up front: 61 s of a 13-minute run on mlframe."""
    import ast

    from py_ci_shared import git_child_env as gate

    cut = []
    real = gate.code_text
    monkeypatch.setattr(gate, "code_text", lambda *given: cut.append(1) or real(*given))
    found: "dict[str, str]" = {}
    for source in ("env = {}\nx = env\n", "import subprocess\nenv = {}\nsubprocess.run(['ls'], env=env)\n"):
        gate._python_spawns("test_a.py", source, ast.parse(source), found)
    assert (cut, found) == ([], {})
    source = "import subprocess\nother = 1\nenv = clean_env()\nsubprocess.run(['git', 'log'], env=env)\n"
    gate._python_spawns("test_a.py", source, ast.parse(source), found)
    assert (cut, found) == ([1], {})
