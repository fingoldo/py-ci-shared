"""Unit tests for black_filtered_apply.py's diff-opcode filtering logic.

These test filtered_apply() and its helpers DIRECTLY against hand-constructed
(orig, formatted) string pairs -- no real `black` invocation needed, since the
function under test only cares about the diff between two already-known strings.
process_one()/main() (which shell out to black) are exercised by py-ci-shared's
own pre-commit/CI usage instead, not unit-tested here.
"""

from __future__ import annotations

import pytest

from py_ci_shared.black_filtered_apply import discover_py_files, filtered_apply, looks_like_import_or_call_list, norm


class TestBlankLineInsertion:
    def test_pure_blank_line_insertion_is_rejected(self):
        orig = "def f():\n    x = 1\n    return x\n"
        formatted = "def f():\n    x = 1\n\n    return x\n"
        assert filtered_apply(orig, formatted) == orig

    def test_blank_line_insertion_bundled_with_a_1to2_line_content_change_rejects_both(self):
        """Documents a real, pre-existing limitation (not introduced or fixed by this test
        suite): when a content change on ONE line and a blank-line insertion right after it land
        in the SAME difflib 'replace' opcode with no further decomposition available (old=1 line,
        new=2 lines, no equal anchor for SequenceMatcher to split on), looks_like_import_or_call_
        list() sees "same normalized text, different line count" and misclassifies it as an
        explosion -- rejecting the WHOLE replace, including the otherwise-legitimate quote fix
        that happened to be adjacent to the blank line. A real explosion (call reformatted across
        many lines) and "one line's content changed, and Black also wants a blank line here" are
        structurally indistinguishable to looks_like_import_or_call_list at this granularity.
        Confirmed unrelated to the string-literal norm() fix (reproduces identically pre-fix)."""
        orig = "def f():\n    x = 'a'\n    return x\n"
        formatted = 'def f():\n    x = "a"\n\n    return x\n'
        # Known-suboptimal: the quote fix is lost along with the (correctly) rejected blank line.
        assert filtered_apply(orig, formatted) == orig


class TestBlankLineDeletion:
    def test_pure_blank_line_removal_is_accepted(self):
        orig = "def f():\n    x = 1\n\n    return x\n"
        formatted = "def f():\n    x = 1\n    return x\n"
        assert filtered_apply(orig, formatted) == formatted


class TestExplosion:
    def test_arg_list_explosion_is_rejected(self):
        orig = "foo(a, b, c)\n"
        formatted = "foo(\n    a,\n    b,\n    c,\n)\n"
        assert filtered_apply(orig, formatted) == orig

    def test_import_list_explosion_is_rejected(self):
        orig = "from x import a, b, c\n"
        formatted = "from x import (\n    a,\n    b,\n    c,\n)\n"
        assert filtered_apply(orig, formatted) == orig


class TestCollapse:
    def test_arg_list_collapse_is_accepted(self):
        orig = "foo(\n    a,\n    b,\n    c,\n)\n"
        formatted = "foo(a, b, c)\n"
        assert filtered_apply(orig, formatted) == formatted


class TestSemicolonSplit:
    def test_semicolon_joined_statements_kept_compact_not_split(self):
        orig = "a = 1; b = 2\n"
        formatted = "a = 1\nb = 2\n"
        # Black's one-statement-per-line split normalizes the same as an explosion under norm()
        # (';' stripped like a structural separator) -- rejected, original compact form kept.
        assert filtered_apply(orig, formatted) == orig


class TestNonExcludedChangesStillApply:
    def test_quote_style_change_is_applied(self):
        orig = "x = 'a'\n"
        formatted = 'x = "a"\n'
        assert filtered_apply(orig, formatted) == formatted

    def test_redundant_paren_removal_is_applied(self):
        orig = "return (x)\n"
        formatted = "return x\n"
        assert filtered_apply(orig, formatted) == formatted

    def test_simple_line_collapse_is_applied(self):
        orig = "x = (\n    1\n)\n"
        formatted = "x = 1\n"
        assert filtered_apply(orig, formatted) == formatted


class TestStringLiteralContentNotTreatedAsStructural:
    """Regression test for a 2026-07-09 CI/CD architecture review finding: norm() used to strip
    whitespace/commas/parens EVEN INSIDE string literals, so two blocks whose actual string
    CONTENTS differ (not just structural formatting) could normalize to the same character bag
    and be misclassified as an explosion/collapse of the same call -- silently rejecting a
    genuine, non-excluded Black change."""

    def test_norm_preserves_comma_inside_string_literal(self):
        # Before the fix: norm() stripped the comma inside "a, b" the same as a structural
        # comma, so this and a hypothetical two-separate-strings variant could normalize equal.
        assert norm('foo("a, b")') == 'foo"a, b"'

    def test_looks_like_import_or_call_list_does_not_confuse_string_content_with_explosion(self):
        # Same visible characters once structural punctuation is stripped, but the STRING
        # CONTENT differs ("a, b" as one string vs "a" and "b" as two) -- not an explosion of
        # the same call, a real content change that must NOT be classified as 'explode'.
        old_block = ['foo("a, b")\n']
        new_block = ["foo(\n", '    "a", "b"\n', ")\n"]
        assert looks_like_import_or_call_list(old_block, new_block) is None

    def test_genuine_explosion_with_string_args_still_detected(self):
        old_block = ['foo("a", "b", "c")\n']
        new_block = ["foo(\n", '    "a",\n', '    "b",\n', '    "c",\n', ")\n"]
        assert looks_like_import_or_call_list(old_block, new_block) == "explode"

    def test_filtered_apply_applies_real_string_content_change_not_masked_as_explosion(self):
        orig = 'foo("a, b")\n'
        formatted = 'foo(\n    "a", "b"\n)\n'
        # This is a real content change (one string became two), not an arg-list explosion of
        # the same call -- must be APPLIED, not rejected.
        assert filtered_apply(orig, formatted) == formatted

    def test_apostrophe_in_comment_does_not_swallow_the_rest_of_the_block_as_a_string(self):
        """Regression test for a bug in this fix's own first version: an apostrophe used as an
        English contraction inside a `#` comment (e.g. "don't") has no closing quote on its own
        line, so an earlier, newline-unaware version of the string-literal regex kept scanning
        past the newline looking for one and matched all the way to an UNRELATED quote several
        lines down -- "protecting" (and so preserving verbatim, unstripped) a huge, wrong span of
        comments and code as if it were one string literal's content. Confirmed against a real
        block from pyutilz's own source during this fix's regression testing: a genuine explosion
        of a commented frozenset() call was no longer detected as an explosion at all once this
        bug was in play, because the comment text survived normalization as fake "string content"
        and made the before/after blocks compare unequal."""
        orig = "_X = frozenset({\n" "    # Coercions that don't change the semantics\n" '    "int", "float", "bool",\n' "})\n"
        formatted = (
            "_X = frozenset(\n"
            "    {\n"
            "        # Coercions that don't change the semantics\n"
            '        "int",\n'
            '        "float",\n'
            '        "bool",\n'
            "    }\n"
            ")\n"
        )
        assert filtered_apply(orig, formatted) == orig


class TestMultilineTripleQuotedStringArgumentNotMisclassified:
    """Regression test for a second, distinct bug found while regression-testing this fix against
    mlframe's own source: a call whose argument is a multi-line triple-quoted string (e.g. a CUDA
    ``cp.RawKernel(r\"\"\"...\"\"\", "name")`` call) can have difflib's line-level opcode split land
    a hunk boundary INSIDE the string, so old_block/new_block only see a dangling delimiter with
    no matching partner. norm() then mis-normalizes the fragment and a genuine call-arg-list
    explosion goes undetected -- silently APPLIED instead of rejected. A naive per-block odd/even
    triple-quote count is insufficient: two adjacent hunks (one call's closing delimiter + the
    next call's opening delimiter) can sum to an even count while still being two unrelated
    unresolvable fragments -- global per-line state tracking is required."""

    def test_call_arg_explosion_across_a_multiline_raw_string_argument_is_rejected(self):
        orig = (
            '    _K["a"] = cp.RawKernel(r"""\n'
            'extern "C" __global__\n'
            "void foo() { }\n"
            '""", "a_kernel")\n'
            '    _K["b"] = cp.RawKernel(r"""\n'
            'extern "C" __global__\n'
            "void bar() { }\n"
            '""", "b_kernel")\n'
        )
        formatted = (
            '    _K["a"] = cp.RawKernel(\n'
            '        r"""\n'
            'extern "C" __global__\n'
            "void foo() { }\n"
            '""",\n'
            '        "a_kernel",\n'
            "    )\n"
            '    _K["b"] = cp.RawKernel(\n'
            '        r"""\n'
            'extern "C" __global__\n'
            "void bar() { }\n"
            '""",\n'
            '        "b_kernel",\n'
            "    )\n"
        )
        assert filtered_apply(orig, formatted) == orig


class TestDiscoverPyFiles:
    """Regression test for a bug found while wiring --check into a pre-commit hook (2026-07-11):
    discover_py_files used Path(root).rglob("*.py") unconditionally, which silently returns
    EMPTY when root is an individual FILE rather than a directory (rglob only makes sense on a
    directory) -- so --check <files...> reported "All 0 files are filtered-Black-clean" without
    checking anything, a false-negative. This is exactly what pre-commit passes (a list of
    changed files, not directories), so --check must handle both."""

    def test_individual_file_path_is_included_as_is(self, tmp_path):
        f = tmp_path / "mod.py"
        f.write_text("x = 1\n")
        assert discover_py_files([str(f)]) == [str(f)]

    def test_directory_root_still_recursively_discovers(self, tmp_path):
        (tmp_path / "pkg").mkdir()
        f = tmp_path / "pkg" / "mod.py"
        f.write_text("x = 1\n")
        assert discover_py_files([str(tmp_path)]) == [str(f)]

    def test_non_py_file_path_is_excluded(self, tmp_path):
        f = tmp_path / "readme.md"
        f.write_text("hi\n")
        assert discover_py_files([str(f)]) == []

    def test_mixed_files_and_directories(self, tmp_path):
        (tmp_path / "pkg").mkdir()
        dir_file = tmp_path / "pkg" / "mod.py"
        dir_file.write_text("x = 1\n")
        loose_file = tmp_path / "loose.py"
        loose_file.write_text("y = 2\n")
        result = discover_py_files([str(tmp_path / "pkg"), str(loose_file)])
        assert result == sorted([str(dir_file), str(loose_file)])


class TestDiscoveryRootsAndFloor:
    def test_a_checkout_under_a_build_directory_is_still_scanned(self, tmp_path):
        repo = tmp_path / "build" / "repo"
        (repo / "pkg").mkdir(parents=True)
        f = repo / "pkg" / "mod.py"
        f.write_text("x = 1\n")
        (repo / "dist").mkdir()
        (repo / "dist" / "gen.py").write_text("y = 2\n")
        assert discover_py_files([str(repo)]) == [str(f)]

    def test_a_missing_root_is_an_error(self, tmp_path):
        from py_ci_shared.black_filtered_apply import DiscoveryError

        with pytest.raises(DiscoveryError, match="does not exist"):
            discover_py_files([str(tmp_path / "nope")])

    def test_a_directory_with_no_py_file_is_an_error(self, tmp_path):
        from py_ci_shared.black_filtered_apply import DiscoveryError

        (tmp_path / "legacy").mkdir()
        (tmp_path / "legacy" / "old.py").write_text("x = 1\n")
        with pytest.raises(DiscoveryError, match=r"no \.py files"):
            discover_py_files([str(tmp_path)])

    def test_main_check_fails_on_a_missing_root_instead_of_all_clean(self, tmp_path, capsys):
        from py_ci_shared.black_filtered_apply import main

        with pytest.raises(SystemExit) as exc:
            main(["--config", str(tmp_path / "pyproject.toml"), "--check", str(tmp_path / "nope")])
        shown = capsys.readouterr()
        assert exc.value.code == 2 and "does not exist" in shown.err
        assert "All 0 files" not in shown.out


class TestTripleQuoteState:
    def test_a_quoted_delimiter_does_not_open_a_string(self):
        from py_ci_shared.black_filtered_apply import _triple_quote_state_before_each_line

        lines = ['Q = \'"""\'\n', "x  =  1\n", 'D = """a\n', "b\n", '"""\n', "y = 2\n"]
        assert _triple_quote_state_before_each_line(lines) == [False, False, False, True, True, False, False]

    def test_a_fix_after_a_quoted_delimiter_is_applied(self):
        orig = 'Q = \'"""\'\nx  =  1\n'
        formatted = 'Q = \'"""\'\nx = 1\n'
        assert filtered_apply(orig, formatted) == formatted

    def test_a_fix_inside_a_real_multiline_string_region_is_still_rejected(self):
        orig = 'D = """a\n  b ,c\n"""\n'
        formatted = 'D = """a\n  b ,c\n  """\n'
        assert filtered_apply(orig, formatted) == orig


class TestCli:
    @pytest.mark.parametrize(
        ("args", "said"),
        [
            (["x.py", "--config"], "--config needs a value"),
            (["--config", "p.toml", "--check", "--write", "x.py"], "mutually exclusive"),
            (["--check", "x.py"], "--config <path-to-pyproject.toml> is required"),
            (["--config", "p.toml", "--check"], "at least one directory or file"),
            (["--config", "p.toml", "--chek", "x.py"], "unknown option --chek"),
        ],
    )
    def test_a_command_line_that_cannot_be_run_exits_2(self, args, said, capsys):
        """Exit code 1 is what --check returns for findings; a misspelled --check read the option as a file name and died with a traceback."""
        from py_ci_shared.black_filtered_apply import main

        with pytest.raises(SystemExit) as exc:
            main(args)
        assert exc.value.code == 2 and said in capsys.readouterr().err

    def test_config_equals_form_is_read(self, tmp_path):
        from py_ci_shared.black_filtered_apply import _pop_config

        assert _pop_config(["--config=p.toml", "a.py"]) == ("p.toml", ["a.py"])
        assert _pop_config(["a.py"]) == (None, ["a.py"])


class TestStdinFilename:
    def test_force_exclude_applies_to_a_piped_file(self, tmp_path):
        pytest.importorskip("black")
        from py_ci_shared.black_filtered_apply import run_black_stdin

        cfg = tmp_path / "pyproject.toml"
        cfg.write_text('[tool.black]\nline-length = 100\nforce-exclude = "skip_me"\n', encoding="utf-8")
        src = "x  =  1\n"
        assert run_black_stdin(src, str(cfg), filename="pkg/skip_me.py") == src
        assert run_black_stdin(src, str(cfg), filename="pkg/other.py") == "x = 1\n"

    def test_a_stub_is_formatted_in_pyi_mode(self, tmp_path):
        pytest.importorskip("black")
        from py_ci_shared.black_filtered_apply import run_black_stdin

        cfg = tmp_path / "pyproject.toml"
        cfg.write_text("[tool.black]\nline-length = 100\n", encoding="utf-8")
        src = "import os\nclass A:\n    x: int\n    def f(self) -> int: ...\n"
        stub = "import os\n\nclass A:\n    x: int\n    def f(self) -> int: ...\n"
        assert run_black_stdin(src, str(cfg), filename="m.pyi") == stub
        assert run_black_stdin(src, str(cfg)) != stub


class TestCheckModeSkipsFilesBlackLeavesAlone:
    """``--check`` asks Black once per batch which files it would change, instead of starting Black for every file."""

    @staticmethod
    def _config(tmp_path):
        cfg = tmp_path / "pyproject.toml"
        cfg.write_text("[tool.black]\nline-length = 100\n", encoding="utf-8")
        return str(cfg)

    def test_only_the_file_black_would_change_is_returned(self, tmp_path):
        pytest.importorskip("black")
        from py_ci_shared.black_filtered_apply import files_black_would_change

        clean = tmp_path / "clean.py"
        clean.write_text("x = 1\n", encoding="utf-8")
        messy = tmp_path / "messy.py"
        messy.write_text("x   =   1\n", encoding="utf-8")
        assert files_black_would_change([str(clean), str(messy)], self._config(tmp_path)) == [str(messy)]

    def test_a_batch_black_cannot_run_is_returned_whole(self, tmp_path):
        pytest.importorskip("black")
        from py_ci_shared.black_filtered_apply import files_black_would_change

        bad_config = tmp_path / "bad.toml"
        bad_config.write_text("[tool.black\nline-length = ", encoding="utf-8")
        a = tmp_path / "a.py"
        a.write_text("x = 1\n", encoding="utf-8")
        assert files_black_would_change([str(a)], str(bad_config)) == [str(a)]

    def test_check_reports_the_same_files_as_checking_each_file(self, tmp_path, capsys):
        pytest.importorskip("black")
        from py_ci_shared.black_filtered_apply import main

        cfg = self._config(tmp_path)
        (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "bad.py").write_text("x   =   1\n", encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            main(["--config", cfg, "--check", str(tmp_path)])
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "1/2 files have non-excluded-class Black findings" in out and "bad.py" in out and "ok.py" not in out


class TestStdinFilenameIsAbsolute:
    """A relative stdin filename is handed to Black as an absolute path, so Black's force-exclude and .pyi decisions do not depend on how Windows resolves it."""

    def test_relative_filename_is_passed_to_black_absolute(self, tmp_path, monkeypatch):
        import os
        import subprocess

        from py_ci_shared import black_filtered_apply as bfa

        seen = []

        def fake_run(cmd, **kwargs):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=kwargs.get("input"), stderr=b"")

        monkeypatch.setattr(bfa.subprocess, "run", fake_run)
        monkeypatch.chdir(tmp_path)
        bfa.run_black_stdin("x = 1\n", "cfg.toml", filename="pkg/mod.py")
        flag = seen[0].index("--stdin-filename") + 1
        assert os.path.isabs(seen[0][flag]) and seen[0][flag] == os.path.join(str(tmp_path), "pkg", "mod.py")


def test_a_quoted_windows_executable_path_is_one_argument_without_its_quotes():
    """A quoted path with spaces must reach the subprocess as one argument, not with the quote characters attached (45-F9)."""
    from py_ci_shared.black_filtered_apply import _split_command

    assert _split_command(r'"C:\tools\black.exe" --check', windows=True) == [r"C:\tools\black.exe", "--check"]
    assert _split_command(r'"C:\Program Files\black\black.exe"', windows=True) == [r"C:\Program Files\black\black.exe"]
