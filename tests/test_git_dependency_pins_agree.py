"""Tests for pin agreement and for an installed copy that includes its pin (git_dependency_pins, v1.14)."""

from __future__ import annotations

import re
import subprocess
import sys

import pytest

from py_ci_shared.git_dependency_pins import assert_installed_includes_pin, assert_pins_agree, installed_pin_problem, pinned_shas
from py_ci_shared._core.git import git_env

A = "a" * 40
B = "b" * 40


class TestPinsAgree:
    def _files(self, tmp_path, second_sha=A):
        (tmp_path / "requirements.txt").write_text(f"pyutilz[web] @ git+https://github.com/fingoldo/pyutilz.git@{A}\n", encoding="utf-8")
        (tmp_path / "ci.yml").write_text(
            f"      - uses: x/install-pyutilz@{'c' * 40}\n        with:\n          pyutilz-ref: {A}  # pragma\n"
            f"        git -C pyutilz checkout {second_sha}\n",
            encoding="utf-8",
        )
        (tmp_path / "uv.lock").write_text(f'source = {{ git = "https://github.com/fingoldo/pyutilz.git#{A}" }}\n', encoding="utf-8")
        return sorted(tmp_path.iterdir())

    def test_every_spelling_is_found_and_the_action_pin_is_not(self, tmp_path):
        found = pinned_shas(self._files(tmp_path), "pyutilz", root=tmp_path)
        assert list(found) == [A]
        assert sorted(found[A]) == ["ci.yml:3", "ci.yml:4", "requirements.txt:1", "uv.lock:1"]

    def test_agreeing_pins_pass_and_return_the_commit(self, tmp_path):
        assert assert_pins_agree(self._files(tmp_path), "pyutilz", root=tmp_path) == A

    def test_one_drifted_pin_fails_and_names_both_commits(self, tmp_path):
        with pytest.raises(pytest.fail.Exception, match="2 different commits") as caught:
            assert_pins_agree(self._files(tmp_path, second_sha=B), "pyutilz", root=tmp_path)
        assert "aaaaaaaaaaaa" in str(caught.value) and "bbbbbbbbbbbb: ci.yml:4" in str(caught.value)

    def test_too_few_pins_fail(self, tmp_path):
        (tmp_path / "x.txt").write_text("nothing pinned here\n", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match=re.escape("found 0 pin(s)")):
            assert_pins_agree([tmp_path / "x.txt"], "pyutilz")


_LOCKED = {
    "uv.lock": '[[package]]\nname = "pyutilz"\nsource = {{ git = "https://github.com/o/pyutilz{0}#{1}" }}\n',
    "poetry.lock": (
        '[[package]]\nname = "pyutilz"\nversion = "1"\n\n[package.source]\ntype = "git"\n'
        'url = "https://github.com/o/pyutilz{0}"\nreference = "main"\nresolved_reference = "{1}"\n'
    ),
    "pdm.lock": '[[package]]\nname = "pyutilz"\ngit = "https://github.com/o/pyutilz{0}"\nrevision = "{1}"\n',
    "pylock.toml": '[[packages]]\nname = "pyutilz"\nvcs = {{ type = "git", url = "https://github.com/o/pyutilz{0}", commit-id = "{1}" }}\n',
}
_CHECKOUT = "      - uses: actions/checkout@v4\n        with:\n"


class TestEveryPlaceThatHoldsAPin:
    """Each of these installs one commit of ``pyutilz``; read as "no pin", another commit there passed unseen."""

    def _found(self, tmp_path, name, text):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        unread: "list[str]" = []
        return pinned_shas([path], "pyutilz", root=tmp_path, unreadable=unread), unread

    @pytest.mark.parametrize("lock", _LOCKED)
    @pytest.mark.parametrize("ending", ["", ".git"])
    def test_the_commit_in_a_lock(self, tmp_path, lock, ending):
        text = _LOCKED[lock].format(ending, A)
        line = next(number for number, row in enumerate(text.splitlines(), 1) if A in row)
        assert self._found(tmp_path, lock, text) == ({A: [f"{lock}:{line}"]}, [])

    @pytest.mark.parametrize("asked", ["?branch=main", f"?rev={B}", "?tag=v1.0", "?subdirectory=x&branch=main"])
    def test_the_commit_that_uv_resolved_and_not_what_was_asked_for(self, tmp_path, asked):
        for ending in ("", ".git"):
            found, unread = self._found(tmp_path, "uv.lock", _LOCKED["uv.lock"].format(ending + asked, A))
            assert (list(found), unread) == ([A], [])

    @pytest.mark.parametrize(
        "text",
        [
            '[tool.uv.sources]\npyutilz = {{ git = "https://github.com/o/pyutilz", rev = "{0}" }}\n',
            '[tool.uv.sources.pyutilz]\ngit = "https://github.com/o/pyutilz.git"\nrev = "{0}"\n',
            '[tool.poetry.group.dev.dependencies]\nPyUtilz = {{ rev = "{0}", git = "ssh://git@github.com/o/fork.git" }}\n',
            '[tool.pixi.pypi-dependencies]\nutils = {{ git = "https://github.com/o/pyutilz.git", rev = "{0}" }}\n',
            '[project]\ndependencies = ["pyutilz @ git+https://github.com/o/pyutilz@{0}"]\n',
            "[project]\n# install note: pyutilz.git@{0}\n",
        ],
    )
    def test_the_commit_in_a_pyproject(self, tmp_path, text):
        text = text.format(A)
        line = next(number for number, row in enumerate(text.splitlines(), 1) if A in row)
        assert self._found(tmp_path, "pyproject.toml", text) == ({A: [f"pyproject.toml:{line}"]}, [])

    @pytest.mark.parametrize(
        "text",
        [
            f"      - run: pip install git+https://github.com/o/pyutilz@{A}\n",
            f"      PYUTILZ_REF: {A}\n",
            f'      pyutilz_sha: "{A}"\n',
            f"      - run: PYUTILZ_COMMIT={A} make\n",
            f"      - run: git -C ./pyutilz checkout {A}\n",
            f'      - run: git -C "$RUNNER_TEMP/pyutilz" checkout --quiet --detach {A}\n',
            f"      - run: cd ../pyutilz && git checkout -q {A}\n",
            f"{_CHECKOUT}          repository: o/pyutilz  # ours\n          ref: {A}\n",
            f"{_CHECKOUT}          ref: '{A}'\n          path: x\n          repository: 'o/pyutilz'\n",
        ],
    )
    def test_the_commit_in_a_workflow(self, tmp_path, text):
        found, unread = self._found(tmp_path, "ci.yml", "jobs:\n  t:\n    steps:\n" + text)
        assert ({sha: len(places) for sha, places in found.items()}, unread) == ({A: 1}, [])

    @pytest.mark.parametrize(
        "text",
        [
            f"      - uses: o/pyutilz/.github/actions/setup@{A}\n",  # an action is an artifact of its own
            f"      - run: pip install git+https://github.com/o/notpyutilz@{A}\n",
            f"      - run: pip install git+https://github.com/pyutilz/other@{A}\n",
            f"      NOT_PYUTILZ_REF: {A}\n",
            f"      - run: git -C other checkout {A}\n",
            f"{_CHECKOUT}          repository: o/pyutilz\n{_CHECKOUT}          ref: {A}\n",
        ],
    )
    def test_the_commit_of_something_else(self, tmp_path, text):
        assert self._found(tmp_path, "ci.yml", "jobs:\n  t:\n    steps:\n" + text) == ({}, [])

    def test_a_lock_that_names_no_commit_and_one_that_cannot_be_parsed_are_reported(self, tmp_path):
        found, unread = self._found(tmp_path, "uv.lock", _LOCKED["uv.lock"].format(".git", "main"))
        assert found == {} and unread == ["uv.lock: pyutilz comes from git, and this check finds no commit there"]
        found, unread = self._found(tmp_path, "uv.lock", _LOCKED["uv.lock"].format(".git", A) + "[[package\n")
        assert list(found) == [A] and len(unread) == 1 and "not valid TOML" in unread[0]
        with pytest.raises(pytest.fail.Exception, match="not valid TOML"):
            assert_pins_agree([tmp_path / "uv.lock"], "pyutilz")

    def test_a_lock_that_takes_the_package_from_an_index_holds_no_pin(self, tmp_path):
        text = '[[package]]\nname = "pyutilz"\nsource = { registry = "https://pypi.org/simple" }\n'
        assert self._found(tmp_path, "uv.lock", text) == ({}, [])


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=git_env()).stdout.strip()


class TestInstalledIncludesPin:
    @pytest.fixture
    def checkout(self, tmp_path, monkeypatch):
        """A git checkout holding an importable ``pinpkg`` with two commits; returns (first, second) SHAs."""
        repo = tmp_path / "repo"
        (repo / "pinpkg").mkdir(parents=True)
        _git(tmp_path, "init", "-q", str(repo))
        (repo / "pinpkg" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "one")
        first = _git(repo, "rev-parse", "HEAD")
        (repo / "pinpkg" / "__init__.py").write_text("X = 2\n", encoding="utf-8")
        _git(repo, "commit", "-q", "-am", "two")
        second = _git(repo, "rev-parse", "HEAD")
        monkeypatch.syspath_prepend(str(repo))
        monkeypatch.delitem(sys.modules, "pinpkg", raising=False)
        return repo, first, second

    def test_a_checkout_at_or_past_the_pin_passes(self, checkout):
        _repo, first, second = checkout
        assert installed_pin_problem("pinpkg", first) == (None, None)
        assert_installed_includes_pin("pinpkg", second)
        assert_installed_includes_pin("pinpkg", second.upper())

    def test_a_checkout_behind_the_pin_fails(self, checkout):
        repo, first, second = checkout
        _git(repo, "checkout", "-q", first)
        with pytest.raises(pytest.fail.Exception, match="does not include the pinned commit"):
            assert_installed_includes_pin("pinpkg", second)

    def test_a_pin_the_checkout_does_not_have_fails(self, checkout):
        with pytest.raises(pytest.fail.Exception, match="without the pinned commit"):
            assert_installed_includes_pin("pinpkg", "f" * 40)

    def test_a_hook_environment_does_not_redirect_git(self, checkout, tmp_path, monkeypatch):
        """Inside a pre-commit hook GIT_DIR names the repository being committed; the check must still read the checkout."""
        _repo, first, _second = checkout
        other = tmp_path / "committing"
        _git(tmp_path, "init", "-q", str(other))
        monkeypatch.setenv("GIT_DIR", str(other / ".git"))
        monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))
        assert installed_pin_problem("pinpkg", first) == (None, None)

    def test_a_plain_directory_install_skips_with_the_reason(self, tmp_path, monkeypatch):
        (tmp_path / "plainpkg").mkdir()
        (tmp_path / "plainpkg" / "__init__.py").write_text("", encoding="utf-8")
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.delitem(sys.modules, "plainpkg", raising=False)
        problem, skip = installed_pin_problem("plainpkg", A)
        assert problem is None and skip and "records no commit" in skip


class TestAuditRegressions:
    def test_a_longer_name_ending_in_the_package_is_not_its_pin(self, tmp_path):
        f = tmp_path / "r.txt"
        f.write_text(f"notpyutilz @ git+https://x/notpyutilz.git@{B}\npyutilz @ git+https://x/pyutilz.git@{A}\n", encoding="utf-8")
        assert list(pinned_shas([f], "pyutilz")) == [A]

    def test_an_uppercase_sha_is_the_same_commit(self, tmp_path):
        f = tmp_path / "r.txt"
        f.write_text(f"pyutilz @ git+https://x/pyutilz.git@{A.upper()}\n        pyutilz-ref: {A}\n", encoding="utf-8")
        assert assert_pins_agree([f], "pyutilz") == A

    def test_no_pins_with_min_pins_zero_returns_empty(self, tmp_path):
        f = tmp_path / "x.txt"
        f.write_text("nothing\n", encoding="utf-8")
        assert assert_pins_agree([f], "pyutilz", min_pins=0) == ""

    def test_an_unreadable_file_fails(self, tmp_path):
        good = tmp_path / "r.txt"
        good.write_text(f"pyutilz @ git+https://x/pyutilz.git@{A}\n", encoding="utf-8")
        bad = tmp_path / "latin.txt"
        bad.write_bytes(b"caf\xe9\n")
        assert assert_pins_agree([good], "pyutilz") == A
        with pytest.raises(pytest.fail.Exception, match=r"latin.txt"):
            assert_pins_agree([good, bad], "pyutilz")
        with pytest.raises(pytest.fail.Exception, match=r"missing.txt"):
            assert_pins_agree([good, tmp_path / "missing.txt"], "pyutilz")


class TestCheckoutOwnership:
    def test_a_package_installed_into_a_venv_inside_a_repo_is_not_that_repo(self, tmp_path, monkeypatch):
        repo = tmp_path / "consumer"
        site = repo / ".venv" / "Lib" / "site-packages"
        (site / "venvpkg").mkdir(parents=True)
        (site / "venvpkg" / "__init__.py").write_text("", encoding="utf-8")
        _git(tmp_path, "init", "-q", str(repo))
        monkeypatch.syspath_prepend(str(site))
        monkeypatch.delitem(sys.modules, "venvpkg", raising=False)
        problem, skip = installed_pin_problem("venvpkg", A)
        assert problem is None and skip and "records no commit" in skip

    def test_an_untracked_package_under_a_repo_is_not_its_checkout(self, tmp_path, monkeypatch):
        repo = tmp_path / "other"
        (repo / "vendored").mkdir(parents=True)
        (repo / "vendored" / "__init__.py").write_text("", encoding="utf-8")
        _git(tmp_path, "init", "-q", str(repo))
        (repo / ".gitignore").write_text("vendored/\n", encoding="utf-8")
        monkeypatch.syspath_prepend(str(repo))
        monkeypatch.delitem(sys.modules, "vendored", raising=False)
        problem, skip = installed_pin_problem("vendored", A)
        assert problem is None and skip and "records no commit" in skip
