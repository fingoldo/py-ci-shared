"""workflow_installs_pinned: a CI step that clones or pip-installs a first-party repo from git must pin a commit (mlframe X_CICD_DEPENDENCIES-1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError
from py_ci_shared.workflow_installs_pinned import (
    RULE,
    assert_workflow_installs_pinned,
    find_workflow_installs_pinned,
)

SHA = "6b512f2b6f7c9e353ee1831d0130b8b194c1706d"  # pragma: allowlist secret (a git commit id, not a credential)


def _wf(tmp_path: Path, body: str, name: str = "ci.yml") -> Path:
    d = tmp_path / ".github" / "workflows"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(body, encoding="utf-8")
    return d


def test_an_unpinned_clone_in_a_multiline_run_block_is_reported(tmp_path):
    d = _wf(
        tmp_path,
        "steps:\n" "  - run: |\n" "      git clone https://github.com/example/shared-lib.git\n" "      pip install ./shared-lib\n",
    )
    found = find_workflow_installs_pinned(d)
    assert [(f.path, f.line, f.rule) for f in found] == [("ci.yml", 3, RULE)]


def test_a_clone_followed_by_a_sha_checkout_in_the_same_block_is_clean(tmp_path):
    d = _wf(
        tmp_path,
        "steps:\n" "  - run: |\n" "      git clone https://github.com/example/shared-lib.git\n" f"      git -C shared-lib checkout {SHA}\n",
    )
    assert find_workflow_installs_pinned(d) == []


def test_a_clone_checked_out_at_a_variable_is_clean(tmp_path):
    d = _wf(
        tmp_path,
        "steps:\n" "  - run: |\n" "      git clone https://github.com/example/shared-lib.git\n" "      git -C shared-lib checkout ${SHARED_SHA}\n",
    )
    assert find_workflow_installs_pinned(d) == []


def test_a_checkout_in_a_later_step_does_not_pin_an_earlier_clone(tmp_path):
    d = _wf(
        tmp_path,
        "steps:\n" "  - run: git clone https://github.com/example/shared-lib.git\n" "  - run: |\n" f"      git -C shared-lib checkout {SHA}\n",
    )
    found = find_workflow_installs_pinned(d)
    assert [f.line for f in found] == [2]


def test_an_unpinned_git_pip_install_is_reported_and_a_pinned_one_is_clean(tmp_path):
    d = _wf(
        tmp_path,
        "steps:\n"
        '  - run: pip install "pyutilz @ git+https://github.com/fingoldo/pyutilz.git"\n'
        f'  - run: pip install "pyutilz @ git+https://github.com/fingoldo/pyutilz.git@{SHA}"\n'
        '  - run: pip install "pyutilz @ git+https://github.com/fingoldo/pyutilz.git@${PYUTILZ_SHA}"\n',
    )
    assert [f.line for f in find_workflow_installs_pinned(d)] == [2]


def test_a_reasoned_marker_accepts_the_line(tmp_path):
    d = _wf(tmp_path, "steps:\n  # unpinned-ok: tracking the default branch on purpose, reviewed\n  - run: git clone https://x.example/repo.git\n")
    assert find_workflow_installs_pinned(d) == []


def test_a_marker_without_a_reason_is_itself_a_finding(tmp_path):
    d = _wf(tmp_path, "steps:\n  - run: git clone https://x.example/repo.git  # unpinned-ok:\n")
    found = find_workflow_installs_pinned(d)
    assert len(found) == 1 and "needs a reason" in found[0].message


def test_an_empty_workflow_directory_fails_the_floor(tmp_path):
    d = tmp_path / ".github" / "workflows"
    d.mkdir(parents=True)
    with pytest.raises(EmptyScanError):
        assert_workflow_installs_pinned(d)


def test_the_assert_names_the_finding(tmp_path):
    d = _wf(tmp_path, "steps:\n  - run: git clone https://x.example/repo.git\n")
    with pytest.raises(AssertionError, match=r"ci\.yml:2"):
        assert_workflow_installs_pinned(d)


def test_a_clone_in_a_non_run_block_scalar_is_pinned_by_its_own_block(tmp_path):
    """A reusable-workflow input (install-command: |) is a command block too; its checkout pins the clone."""
    d = _wf(
        tmp_path,
        "jobs:\n"
        "  x:\n"
        "    with:\n"
        "      install-command: |\n"
        "        git clone https://github.com/fingoldo/pyutilz.git\n"
        f"        git -C pyutilz checkout {SHA}\n",
    )
    assert find_workflow_installs_pinned(d) == []


def test_a_git_url_inside_a_yaml_comment_is_not_an_install(tmp_path):
    d = _wf(tmp_path, "steps:\n  # name @ git+https://github.com/x/y.git would fail on PyPI\n  - run: echo ok\n")
    assert find_workflow_installs_pinned(d) == []


CLONE = "git clone https://github.com/example/lib.git"

PINNED = {
    "a quoted variable": [f"{CLONE}", 'git -C lib checkout "$LIB_SHA"'],
    "a quoted variable in braces": [f"{CLONE}", 'git -C lib checkout "${LIB_SHA}"'],
    "a workflow expression": [f"{CLONE}", "git -C lib checkout ${{ env.LIB_SHA }}"],
    "a quoted workflow expression": [f"{CLONE}", "git -C lib checkout '${{ env.LIB_SHA }}'"],
    "a quiet checkout": [f"{CLONE}", f"git -C lib checkout -q {SHA}"],
    "a detached checkout": [f"{CLONE}", f"git -C lib checkout --detach {SHA}"],
    "a checkout over two lines": [f"{CLONE}", "git -C lib \\", f"  checkout {SHA}"],
    "switch": [f"{CLONE}", f"git -C lib switch --detach {SHA}"],
    "reset": [f"{CLONE}", f"git -C lib reset --hard {SHA}"],
    "fetch": [f"{CLONE} --depth 1", f"cd lib && git fetch --depth 1 origin {SHA} && git checkout FETCH_HEAD"],
    "a clone of one revision": [f"git clone --revision={SHA} https://github.com/example/lib.git"],
    "both in one inner script": [f'bash -c "{CLONE} && git -C lib checkout {SHA}"'],
    "another program that has the words": ['echo "git clone is not needed here"'],
}

FLOATING = {
    "a header option": ["git -c http.extraheader=x clone https://github.com/example/lib.git"],
    "another folder": ["git -C deps clone https://github.com/example/lib.git"],
    "an inner script": [f'bash -lc "{CLONE}"'],
    "a condition": [f"if ! {CLONE}; then exit 1; fi"],
    "an assignment": [f"OUT=$({CLONE} 2>&1)"],
    "two lines": ["git \\", "  clone https://github.com/example/lib.git"],
    "a branch": [f"{CLONE}", "git -C lib checkout main"],
    "a file taken back": [f"{CLONE}", 'git -C lib checkout -- "$FILE"'],
}
#: Lines in front of a clone that a shell does not read as commands.
NO_COMMANDS = {
    "an apostrophe in a comment": ["# that's what the tests need"],
    "an apostrophe behind a command": ["set -e  # don't go on after a failure"],
    "a comment that ends in a backslash": ["# C:\\deps\\"],
    "a heredoc with an apostrophe": ["cat <<'EOF'", "it's text", "EOF"],
    "a heredoc in a substitution": ["note=\"$(cat <<'EOF'", "it's text", "EOF", ')"'],
    "an array over two lines": ["DEPS=(numpy", "  'pandas')"],
}


def _step(*commands: str) -> str:
    return "steps:\n  - run: |\n" + "".join(f"      {command}\n" for command in commands) + "    shell: bash\n"


@pytest.mark.parametrize("commands", PINNED.values(), ids=PINNED)
def test_a_clone_that_goes_to_a_commit_is_clean_in_every_spelling(tmp_path, commands):
    assert find_workflow_installs_pinned(_wf(tmp_path, _step(*commands))) == []


@pytest.mark.parametrize("commands", FLOATING.values(), ids=FLOATING)
def test_a_clone_that_floats_is_reported_in_every_spelling(tmp_path, commands):
    found = find_workflow_installs_pinned(_wf(tmp_path, _step(*commands)))
    assert [finding.line for finding in found] == [3]


@pytest.mark.parametrize("before", NO_COMMANDS.values(), ids=NO_COMMANDS)
def test_a_floating_clone_is_found_behind_lines_that_are_no_commands(tmp_path, before):
    found = find_workflow_installs_pinned(_wf(tmp_path, _step(*before, CLONE)))
    assert [finding.line for finding in found] == [3 + len(before)]


@pytest.mark.parametrize("key", ["run: ", "run: >\n        ", "run: >-\n        "])
def test_a_value_that_yaml_folds_is_one_command(tmp_path, key):
    d = _wf(tmp_path, f"steps:\n  - {key}{CLONE} &&\n        git -C lib\n        checkout {SHA}\n")
    assert find_workflow_installs_pinned(d) == []


@pytest.mark.parametrize(
    "url, shown",
    [
        ("git+ssh://git@github.com/example/lib.git", "git+ssh://github.com/example/lib.git"),
        ("git+git://github.com/example/lib.git@main", "git+git://github.com/example/lib.git"),
        ("git+http://github.com/example/lib.git", "git+http://github.com/example/lib.git"),
        ("git+https://x-access-token:${{ secrets.PAT }}@github.com/example/lib.git", "git+https://github.com/example/lib.git"),
        ("git+https://${TOKEN}@github.com/example/lib.git@v1.2", "git+https://github.com/example/lib.git"),
    ],
)
def test_a_floating_install_is_reported_for_every_scheme_without_its_user_part(tmp_path, url, shown):
    found = find_workflow_installs_pinned(_wf(tmp_path, f'steps:\n  - run: pip install "lib @ {url}"\n'))
    assert len(found) == 1 and found[0].message.startswith(f"`{shown}` installs from git")


@pytest.mark.parametrize(
    "url",
    [
        f"git+ssh://git@github.com/example/lib.git@{SHA}",
        "git+https://github.com/example/lib.git@${{ env.LIB_SHA }}",
        "git+https://x-access-token:${{ secrets.PAT }}@github.com/example/lib.git@${{ env.LIB_SHA }}#subdirectory=py",
        "git+file:///opt/lib",
    ],
)
def test_a_pinned_or_local_install_is_clean(tmp_path, url):
    assert find_workflow_installs_pinned(_wf(tmp_path, f'steps:\n  - run: pip install "lib @ {url}"\n')) == []
