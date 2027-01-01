"""Unit tests for the code-audit baseline meta-test harness.

Exercises assert_no_new_code_audit_findings() and register_refresh_option()
against a real (tiny, hand-written) scratch source tree -- no mocking of
py_ci_shared.code_audit itself, since the whole point is verifying the
seed/compare/refresh/report cycle around it.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

from py_ci_shared._core.errors import CorpusError, EmptyScanError
from py_ci_shared.code_audit import Finding, registry
from py_ci_shared.code_audit_meta import (
    REFRESH_FLAG,
    _checks_of,
    _without_exempted,
    assert_no_new_code_audit_findings,
    register_refresh_option,
)


@pytest.fixture(autouse=True)
def _refresh_may_grow(monkeypatch):
    """These tests seed and rewrite baselines; the shrink-only default has its own tests (test_core_baseline.py::TestShrinkOnlyRefresh)."""
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")


class _RefreshConfig:
    def getoption(self, name, default=None):
        return name == REFRESH_FLAG


class _RefreshRequest:
    config = _RefreshConfig()


def _seed(src: Path, baseline: Path) -> None:
    """Write the baseline the only way it is written now: an explicit refresh."""
    with pytest.raises(pytest.skip.Exception):
        assert_no_new_code_audit_findings(root=src, baseline_path=baseline, request=_RefreshRequest())


def _write_mutable_default_module(root: Path) -> None:
    (root / "bad.py").write_text(
        "def f(items=[]):\n    items.append(1)\n    return items\n",
        encoding="utf-8",
    )


class TestAssertNoNewCodeAuditFindings:
    def test_a_missing_baseline_fails_and_writes_nothing_until_a_refresh(self, tmp_path, monkeypatch):
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        baseline = tmp_path / "_code_audit_baseline.json"
        monkeypatch.setattr(sys, "argv", ["pytest"])
        monkeypatch.delenv("PY_CI_SHARED_REFRESH", raising=False)

        with pytest.raises(pytest.fail.Exception, match="does not exist"):
            assert_no_new_code_audit_findings(root=src, baseline_path=baseline)
        assert not baseline.exists()

        monkeypatch.setenv("PY_CI_SHARED_REFRESH", "code-audit")
        with pytest.raises(pytest.skip.Exception):
            assert_no_new_code_audit_findings(root=src, baseline_path=baseline)
        seeded = json.loads(baseline.read_text(encoding="utf-8"))
        assert sum(1 for k in seeded if "mutable_default" in k) == 1

    def test_unchanged_tree_passes_after_seeding(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        baseline = tmp_path / "_code_audit_baseline.json"

        _seed(src, baseline)

        # No pytest.fail/skip on the second call -- returning normally is the pass.
        assert_no_new_code_audit_findings(root=src, baseline_path=baseline)

    def test_the_baseline_round_trips_without_orjson(self, tmp_path, monkeypatch):
        # The scanner package is loaded first, so the block below tests only what THIS package does with orjson (nothing:
        # its baseline is written and read with the standard json module).
        importlib.import_module("py_ci_shared.code_audit")
        monkeypatch.setitem(sys.modules, "orjson", None)  # any `import orjson` now raises ImportError
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        baseline = tmp_path / "_code_audit_baseline.json"
        _seed(src, baseline)
        text = baseline.read_text(encoding="utf-8")
        assert text == json.dumps(sorted(json.loads(text)), indent=2) + "\n"
        assert_no_new_code_audit_findings(root=src, baseline_path=baseline)
        baseline.write_text("[not json", encoding="utf-8")
        with pytest.raises(AssertionError, match=r"_code_audit_baseline\.json"):
            assert_no_new_code_audit_findings(root=src, baseline_path=baseline)

    @pytest.mark.parametrize("wrong", ["a moved folder", "an empty folder", "a file", "everything excluded", "a higher floor"])
    def test_a_run_that_reads_nothing_is_no_clean_run(self, tmp_path, wrong):
        """The gate passed on each of them, and with a baseline it called the old findings fixed: the refresh it asked for emptied the baseline."""
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        baseline = tmp_path / "_code_audit_baseline.json"
        _seed(src, baseline)
        before = baseline.read_bytes()
        (tmp_path / "empty").mkdir()
        roots = {"a moved folder": tmp_path / "lib", "an empty folder": tmp_path / "empty", "a file": src / "bad.py", "everything excluded": tmp_path}
        options = {"everything excluded": {"exclude_dirs": frozenset({"src"})}, "a higher floor": {"min_files": 2}}.get(wrong, {})
        for request in (None, _RefreshRequest()):
            with pytest.raises((EmptyScanError, CorpusError), match=r"expected at least|no folder to read"):
                assert_no_new_code_audit_findings(root=roots.get(wrong, src), baseline_path=baseline, request=request, **options)
        assert baseline.read_bytes() == before

    def test_new_finding_fails(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        baseline = tmp_path / "_code_audit_baseline.json"
        (src / "clean.py").write_text("def f():\n    return 1\n", encoding="utf-8")

        _seed(src, baseline)

        # Introduce a new offender after the baseline was seeded clean.
        _write_mutable_default_module(src)

        with pytest.raises(pytest.fail.Exception, match="new static-analysis finding"):
            assert_no_new_code_audit_findings(root=src, baseline_path=baseline)

    def test_a_drained_finding_fails_until_the_baseline_follows(self, tmp_path):
        """A finding in the baseline that the scan no longer reports (the bug got
        fixed) fails until the baseline is refreshed, so its slot cannot excuse the
        next finding written the same way. ``fail_on_drained=False`` keeps the old
        print-only behaviour for a repo mid-migration."""
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        baseline = tmp_path / "_code_audit_baseline.json"

        _seed(src, baseline)

        (src / "bad.py").write_text("def f():\n    return 1\n", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="no longer match a finding"):
            assert_no_new_code_audit_findings(root=src, baseline_path=baseline)
        assert_no_new_code_audit_findings(root=src, baseline_path=baseline, fail_on_drained=False)

    def test_refresh_flag_reseeds_even_with_existing_baseline(self, tmp_path, monkeypatch):
        src = tmp_path / "src"
        src.mkdir()
        baseline = tmp_path / "_code_audit_baseline.json"
        baseline.write_text("[]", encoding="utf-8")

        _write_mutable_default_module(src)
        monkeypatch.setattr(sys, "argv", [*sys.argv, REFRESH_FLAG])

        _seed(src, baseline)

        seeded = json.loads(baseline.read_text(encoding="utf-8"))
        assert sum(1 for k in seeded if "mutable_default" in k) == 1

    def test_refresh_flag_detected_via_request_even_when_argv_is_bare(self, tmp_path, monkeypatch):
        """Regression: pytest-xdist workers run with sys.argv == ['-c'] (execnet
        bootstraps them, it does not re-exec the original command line), so a
        sys.argv-only check silently never refreshes under `-n`. Passing the
        pytest `request` fixture must detect the flag via `request.config.getoption`
        instead, which xdist reconstructs correctly per-worker."""
        src = tmp_path / "src"
        src.mkdir()
        baseline = tmp_path / "_code_audit_baseline.json"
        baseline.write_text("[]", encoding="utf-8")

        _write_mutable_default_module(src)
        monkeypatch.setattr(sys, "argv", ["-c"])  # simulates an xdist worker's argv

        class _FakeConfig:
            def getoption(self, name, default=None):
                return name == REFRESH_FLAG

        class _FakeRequest:
            config = _FakeConfig()

        with pytest.raises(pytest.skip.Exception):
            assert_no_new_code_audit_findings(root=src, baseline_path=baseline, request=_FakeRequest())

        seeded = json.loads(baseline.read_text(encoding="utf-8"))
        assert sum(1 for k in seeded if "mutable_default" in k) == 1

    def test_exclude_dirs_merged_with_defaults(self, tmp_path):
        """A caller-supplied exclude_dirs must not disable the built-in
        cache/vcs exclusions (__pycache__, .git, etc.) -- they merge."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "__pycache__").mkdir()
        (src / "__pycache__" / "junk.py").write_text("def f(items=[]): items.append(1)\n", encoding="utf-8")
        (src / "legacy").mkdir()
        (src / "legacy" / "old.py").write_text("def g(items=[]): items.append(1)\n", encoding="utf-8")
        (src / "kept.py").write_text("x = 1\n", encoding="utf-8")
        baseline = tmp_path / "_code_audit_baseline.json"

        with pytest.raises(pytest.skip.Exception):
            assert_no_new_code_audit_findings(root=src, baseline_path=baseline, exclude_dirs=frozenset({"legacy"}), request=_RefreshRequest())

        seeded = json.loads(baseline.read_text(encoding="utf-8"))
        assert seeded == [], "both __pycache__ (default) and legacy (caller-supplied) must be excluded"


class TestTheExemptionMarker:
    """The gate reads ``# audit-exempt: <check> -- <reason>`` itself, for every check. The scanner used here, nan_equality, does not know the marker."""

    @staticmethod
    def _check(tmp_path: Path, *lines: str) -> None:
        """The gate on a module that ends with *lines*, against a baseline without findings."""
        src, baseline = tmp_path / "src", tmp_path / "_code_audit_baseline.json"
        src.mkdir()
        (src / "mod.py").write_text("x = 1\n", encoding="utf-8")
        _seed(src, baseline)
        (src / "mod.py").write_text("\n".join(["import math", "", "", "def f(x, y):", *lines, ""]), encoding="utf-8")
        assert_no_new_code_audit_findings(root=src, baseline_path=baseline)

    def test_a_marker_with_a_reason_accepts_the_finding(self, tmp_path):
        self._check(tmp_path, "    return x == math.nan  # audit-exempt: nan_equality -- the library returns this very object")

    @pytest.mark.parametrize(
        "comment",
        [
            "",
            "  # audit-exempt: nan_equality",
            "  # audit-exempt: nan_equality -- too short",
            "  # audit-exempt: mutable_default -- the library returns this very object",
        ],
    )
    def test_anything_less_does_not(self, tmp_path, comment):
        with pytest.raises(pytest.fail.Exception, match="nan_equality"):
            self._check(tmp_path, f"    return x == math.nan{comment}")

    def test_a_marker_covers_its_own_line_only(self, tmp_path):
        marked = "    one = x == math.nan  # audit-exempt: nan_equality -- the library returns this very object"
        with pytest.raises(pytest.fail.Exception) as failure:
            self._check(tmp_path, marked, "    two = y == math.nan", "    return one, two")
        assert "mod.py:6" in str(failure.value) and "mod.py:5" not in str(failure.value)

    def test_a_finding_in_a_file_that_is_gone_stays(self, tmp_path):
        finding = Finding(check="nan_equality", severity="P1", file="gone.py", line=1, snippet="", detail="")
        assert _without_exempted(tmp_path, [finding]) == [finding]


class TestRegisterRefreshOption:
    """Uses pytest's own ``Parser`` (not stdlib ``argparse.ArgumentParser`` --
    ``addoption`` is a pytest-specific method with argparse-like semantics
    but its own conflict handling, which is exactly what's under test)."""

    def _make_parser(self):
        from _pytest.config.argparsing import Parser

        return Parser()

    def test_registers_without_raising_on_fresh_parser(self):
        parser = self._make_parser()
        register_refresh_option(parser)
        args = parser.parse([REFRESH_FLAG])
        assert args.refresh_code_audit_baseline is True

    def test_double_registration_is_a_noop_not_a_crash(self):
        parser = self._make_parser()
        register_refresh_option(parser)
        register_refresh_option(parser)  # must not raise (pytest.Parser raises ValueError on conflict)
        assert parser.parse([REFRESH_FLAG]).refresh_code_audit_baseline is True
        assert sum(REFRESH_FLAG in o.names() for o in parser._anonymous.options) == 1


class TestKeysSurviveRelocation:
    """The key format is relocation-proof: unrelated edits above a finding must not
    re-report it as new, nor report the old entry as drained.

    The line-numbered format made the baseline a line-number ratchet. Inserting a comment
    above a known finding produced BOTH a "new finding" failure and a "finding drained"
    note in the same run -- the second of which is a false all-clear, since it claims work
    was completed that was not.
    """

    def test_inserting_lines_above_a_finding_reports_nothing(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        baseline = tmp_path / "_code_audit_baseline.json"

        _seed(src, baseline)
        seeded = json.loads(baseline.read_text(encoding="utf-8"))

        # Push the flagged def down by three lines without touching it.
        original = (src / "bad.py").read_text(encoding="utf-8")
        (src / "bad.py").write_text("# padding\n# padding\n# padding\n" + original, encoding="utf-8")

        # Passes: returning normally is the assertion.
        assert_no_new_code_audit_findings(root=src, baseline_path=baseline)
        # And the baseline was not rewritten behind our back.
        assert json.loads(baseline.read_text(encoding="utf-8")) == seeded

    def test_changing_the_flagged_line_itself_is_still_reported(self, tmp_path):
        """The negative control: relocation-proof must not mean change-blind."""
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        baseline = tmp_path / "_code_audit_baseline.json"

        _seed(src, baseline)

        # Same defect, different text on the flagged line -> a different finding.
        (src / "bad.py").write_text("def f(other_name={}):\n    return other_name\n", encoding="utf-8")
        with pytest.raises(pytest.fail.Exception):
            assert_no_new_code_audit_findings(root=src, baseline_path=baseline)

    def test_two_identical_snippets_in_one_file_get_distinct_keys(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "twice.py").write_text(
            "def a(items=[]):\n    return items\n\n\ndef b(items=[]):\n    return items\n",
            encoding="utf-8",
        )
        baseline = tmp_path / "_code_audit_baseline.json"
        _seed(src, baseline)

        seeded = json.loads(baseline.read_text(encoding="utf-8"))
        mutable = [k for k in seeded if "mutable_default" in k]
        assert len(mutable) == len(set(mutable)) == 2, "identical snippets must not collapse to one key, or fixing one of them " "would go unnoticed"


class TestLegacyBaselineMigration:
    """A baseline written in the old format keeps gating until it is refreshed."""

    def test_legacy_keys_are_still_honoured(self, tmp_path, capsys):
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        baseline = tmp_path / "_code_audit_baseline.json"

        # Hand-write a legacy baseline: check::file:line.
        baseline.write_text(
            json.dumps(["mutable_default::bad.py:1"], indent=2),
            encoding="utf-8",
        )
        # Must NOT fail: the finding is known, just recorded the old way.
        assert_no_new_code_audit_findings(root=src, baseline_path=baseline)
        assert "legacy line-numbered key format" in capsys.readouterr().err

    def test_refreshing_a_legacy_baseline_writes_the_new_format(self, tmp_path, monkeypatch):
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        baseline = tmp_path / "_code_audit_baseline.json"
        baseline.write_text(
            json.dumps(["mutable_default::bad.py:1"], indent=2),
            encoding="utf-8",
        )

        monkeypatch.setattr(sys, "argv", ["pytest", REFRESH_FLAG])
        _seed(src, baseline)

        refreshed = json.loads(baseline.read_text(encoding="utf-8"))
        assert refreshed and all(k.count("::") == 2 for k in refreshed)


class TestSnippetlessFingerprint:
    def test_an_empty_snippet_is_keyed_by_detail_not_line(self):
        from py_ci_shared.code_audit import Finding
        from py_ci_shared.code_audit_meta import _key

        a = Finding(check="c", severity="Low", file="x.py", line=3, snippet="", detail="swallows OSError")
        moved = Finding(check="c", severity="Low", file="x.py", line=40, snippet="", detail="swallows OSError")
        other = Finding(check="c", severity="Low", file="x.py", line=3, snippet="", detail="swallows KeyError")
        assert _key(a) == _key(moved)
        assert _key(a) != _key(other)
        assert "line" not in _key(a).rsplit("::", 1)[1]
        bare = Finding(check="c", severity="Low", file="x.py", line=3, snippet="", detail="")
        assert _key(bare).endswith("::line3")


class TestParts:
    """The scanners shared out between several tests, one baseline for them all."""

    PARTS = ((1, 3), (2, 3), (3, 3))

    @pytest.fixture
    def tree(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        _write_mutable_default_module(src)
        (src / "swallow.py").write_text("def g(x):\n    try:\n        return x()\n    except:\n        pass\n", encoding="utf-8")
        baseline = tmp_path / "_code_audit_baseline.json"
        _seed(src, baseline)
        return src, baseline

    @staticmethod
    def _failures(src, baseline):
        def failure(part):
            try:
                assert_no_new_code_audit_findings(root=src, baseline_path=baseline, part=part)
            except pytest.fail.Exception as exc:
                return str(exc)
            return None

        return [message for message in map(failure, TestParts.PARTS) if message]

    def test_each_scanner_is_in_one_part(self):
        shares = [_checks_of(part, None) for part in self.PARTS]
        assert sorted(name for share in shares for name in share) == sorted(registry._select_scanners(None))

    def test_an_unchanged_tree_passes_in_every_part(self, tree):
        assert self._failures(*tree) == []

    def test_a_new_finding_is_reported_once(self, tree):
        src, baseline = tree
        (src / "worse.py").write_text("def h(more={}):\n    more[1] = 2\n    return more\n", encoding="utf-8")
        failures = self._failures(src, baseline)
        assert failures and not [message for message in failures if "worse.py" not in message]
        found = [line for message in failures for line in message.splitlines() if "worse.py" in line]
        assert sum("mutable_default" in line for line in found) == 1

    @pytest.mark.parametrize("entry", ["mutable_default::gone.py::0", "duplicate_dict_key::gone.py::0", "no_such_scanner::gone.py::0", "unparsable::gone.py::0"])
    def test_a_drained_entry_fails_in_one_part_only(self, tree, entry):
        src, baseline = tree
        baseline.write_text(json.dumps([*json.loads(baseline.read_text(encoding="utf-8")), entry]), encoding="utf-8")
        failures = self._failures(src, baseline)
        assert len(failures) == 1 and entry in failures[0]

    def test_a_file_that_cannot_be_parsed_fails_in_one_part_only(self, tree):
        src, baseline = tree
        (src / "broken.py").write_text("def (:\n", encoding="utf-8")
        failures = self._failures(src, baseline)
        assert len(failures) == 1 and "unparsable" in failures[0]

    def test_the_first_part_refreshes_the_whole_baseline(self, tree):
        src, baseline = tree
        whole = json.loads(baseline.read_text(encoding="utf-8"))
        assert len({key.partition("::")[0] for key in whole}) > 1
        for part in self.PARTS:
            baseline.write_text("[]", encoding="utf-8")
            with pytest.raises(pytest.skip.Exception):
                assert_no_new_code_audit_findings(root=src, baseline_path=baseline, part=part, request=_RefreshRequest())
            assert json.loads(baseline.read_text(encoding="utf-8")) == (whole if part[0] == 1 else [])

    @pytest.mark.parametrize("part", [(0, 3), (4, 3), (1, 0)])
    def test_a_part_that_does_not_exist_is_refused(self, tree, part):
        src, baseline = tree
        with pytest.raises(ValueError, match="expected \\(number, count\\)"):
            assert_no_new_code_audit_findings(root=src, baseline_path=baseline, part=part)

    def test_the_weight_in_a_shared_pass_is_that_of_the_part(self):
        weight = assert_no_new_code_audit_findings.pass_weight
        assert abs(sum(weight(part=part) for part in self.PARTS) - weight()) <= 2


def test_register_refresh_option_also_registers_the_shared_generic_flag():
    import argparse

    class _Parser:
        def __init__(self):
            self.p = argparse.ArgumentParser()
            self.names = []

        def addoption(self, name, **kwargs):
            if name in self.names:
                raise ValueError(name)
            self.names.append(name)

    parser = _Parser()
    register_refresh_option(parser)
    register_refresh_option(parser)
    assert parser.names == ["--py-ci-refresh", "--py-ci-refresh-grow", REFRESH_FLAG]
