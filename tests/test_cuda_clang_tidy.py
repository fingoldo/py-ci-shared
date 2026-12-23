"""Tests for py_ci_shared.cuda_clang_tidy (a fake clang-tidy script stands in for LLVM; one test uses the real one when present)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from py_ci_shared import cuda_clang_tidy as cct
from py_ci_shared.cuda_clang_tidy import EXIT_REQUIRED_MISSING, EXIT_SKIPPED, find_clang_tidy, find_cuda_clang_tidy, main, resolve_placeholders

KERNEL = 'SRC = """extern "C" __global__ void k({REAL}* x, int n) {\n  int i = blockIdx.x * 2;\n  x[i] = 1;\n}\n"""\n'

FAKE = """import sys
src = sys.argv[1]
print(src + ":2:7: warning: narrowing conversion from 'unsigned int' to signed type 'int' [bugprone-narrowing-conversions]")
print(src + ":3:5: warning: narrowing conversion from 'double' to 'int' [bugprone-narrowing-conversions]")
print(src + ":3:5: warning: Value stored is never read [clang-analyzer-deadcode.DeadStores]")
"""


def _fake(tmp_path: Path) -> str:
    script = tmp_path / "fake_tidy.py"
    script.write_text(FAKE)
    if sys.platform == "win32":
        exe = tmp_path / "fake_tidy.bat"
        exe.write_text(f'@"{sys.executable}" "{script}" %*\n')
    else:
        exe = tmp_path / "fake_tidy.sh"
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        exe.chmod(0o755)
    return str(exe)


def _corpus(tmp_path: Path, body: str) -> Path:
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "m.py").write_text(body)
    return root


def test_builtin_narrowing_is_filtered_and_findings_are_formatted(tmp_path):
    rep = find_cuda_clang_tidy(_corpus(tmp_path, KERNEL), clang_tidy=_fake(tmp_path), use_git=False, cuda_path="")
    assert rep.checked == 1 and not rep.skipped
    assert len(rep.findings) == 2, rep.findings
    assert rep.findings[0].startswith("m.py::SRC: bugprone-narrowing-conversions: narrowing conversion from 'double'")
    assert any("clang-analyzer-deadcode.DeadStores" in f for f in rep.findings)
    assert not any("unsigned int" in f for f in rep.findings)


_NARROWED = [("unsigned int", False), ("const unsigned int", False), ("long long", True), ("unsigned long long", True), ("double", True)]


@pytest.mark.parametrize("source, reported", _NARROWED)
def test_a_line_with_a_thread_builtin_hides_only_the_narrowing_of_the_builtin(tmp_path, monkeypatch, source, reported):
    """``const int pos = offs[t] + threadIdx.x;`` with 64-bit offsets loses data; that the line names ``threadIdx`` is no reason to drop it."""
    monkeypatch.setattr(sys.modules[__name__], "FAKE", FAKE.replace("from 'unsigned int' to", f"from '{source}' to"))
    rep = find_cuda_clang_tidy(_corpus(tmp_path, KERNEL), clang_tidy=_fake(tmp_path), use_git=False, cuda_path="")
    assert any(f"from '{source}' to signed type" in f for f in rep.findings) is reported


def test_the_newest_toolkit_is_the_highest_version_not_the_last_name(tmp_path):
    for name in ("v9.2", "v12.10", "v12.8", "v11.8", "notes"):
        (tmp_path / name).mkdir()
    (tmp_path / "v99.txt").write_text("a file")
    assert cct._newest_toolkit(tmp_path) == str(tmp_path / "v12.10")
    assert cct._newest_toolkit(tmp_path / "notes") is None and cct._newest_toolkit(tmp_path / "absent") is None


def test_an_fstring_kernel_is_skipped_as_a_whole_and_no_piece_of_it_is_compiled(tmp_path):
    body = (
        'def make(t):\n    return f"""extern "C" __global__ void k_{t}(int* x) {{ x[0] = 1; }}"""\n\n\n'
        'SRC = f"""extern "C" __global__ void j_{N}(int* x) {{}}"""\n'
    )
    rep = find_cuda_clang_tidy(_corpus(tmp_path, body), clang_tidy=_fake(tmp_path), use_git=False)
    assert rep.checked == 0 and [line.split(":", 3)[2] for line in rep.skipped] == ["SRC", "make"]


def test_unresolved_placeholder_is_reported_not_dropped(tmp_path):
    body = 'SRC = """extern "C" __global__ void k(const %MYSTERY%* cols) {}"""\n'
    rep = find_cuda_clang_tidy(_corpus(tmp_path, body), clang_tidy=_fake(tmp_path), use_git=False)
    assert rep.checked == 0 and len(rep.skipped) == 1 and "MYSTERY" in rep.skipped[0] and "m.py::SRC" in rep.skipped[0]


def test_define_resolves_a_placeholder(tmp_path):
    body = 'SRC = """extern "C" __global__ void k(const %MYSTERY%* cols) {}"""\n'
    rep = find_cuda_clang_tidy(_corpus(tmp_path, body), clang_tidy=_fake(tmp_path), use_git=False, defines={"MYSTERY": "int"})
    assert rep.checked == 1 and not rep.skipped


def test_resolve_placeholders():
    text, bad = resolve_placeholders("{REAL} {ACC} %THREADS% {BLOCK_SIZE} {x} {WEIRD}")
    assert text == "float double 256 256 {x} {WEIRD}" and bad == ["WEIRD"]


def _no_tool(monkeypatch):
    monkeypatch.setattr(cct.shutil, "which", lambda _n: None)
    monkeypatch.delenv("CLANG_TIDY", raising=False)
    monkeypatch.setattr(cct, "_vs_llvm_candidates", lambda: [])


def test_absent_clang_tidy_skips_loudly(tmp_path, monkeypatch, capsys):
    _no_tool(monkeypatch)
    root = _corpus(tmp_path, KERNEL)
    assert main([str(root)]) == EXIT_SKIPPED
    err = capsys.readouterr().err
    assert "SKIPPED (NOT A PASS)" in err and "PATH" in err and "CLANG_TIDY" in err


def test_require_makes_absence_a_failure(tmp_path, monkeypatch, capsys):
    _no_tool(monkeypatch)
    assert main([str(_corpus(tmp_path, KERNEL)), "--require"]) == EXIT_REQUIRED_MISSING
    assert "FAILED" in capsys.readouterr().err


def test_env_var_is_found(tmp_path, monkeypatch):
    _no_tool(monkeypatch)
    fake = _fake(tmp_path)
    monkeypatch.setenv("CLANG_TIDY", fake)
    assert find_clang_tidy()[0] == fake


def test_main_exit_one_on_findings(tmp_path, capsys):
    rc = main([str(_corpus(tmp_path, KERNEL)), "--clang-tidy", _fake(tmp_path)])
    out = capsys.readouterr().out
    assert rc == 1 and "m.py::SRC: clang-analyzer-deadcode.DeadStores" in out


def test_real_clang_tidy_on_a_seeded_dead_store(tmp_path):
    exe, _ = find_clang_tidy()
    if not exe:
        pytest.skip("no real clang-tidy found")
    body = 'SRC = """#define __global__\nextern "C" __global__ void k(int* x) {\n  int j = x[1];\n  j = 5;\n  x[2] = j;\n}\n"""\n'
    rep = find_cuda_clang_tidy(_corpus(tmp_path, body), use_git=False)
    assert rep.checked == 1 and not rep.errors, rep.errors
    assert any("DeadStores" in f for f in rep.findings), rep.findings


_NO_VERDICT = {
    "out of memory": (
        "print('LLVM ERROR: out of memory', file=sys.stderr)\nprint('Stack dump:', file=sys.stderr)\nsys.exit(3)",
        "ended with exit code 3: LLVM ERROR: out of memory",
    ),
    "a crash": ("print('PLEASE submit a bug report to the vendor', file=sys.stderr)\nsys.exit(5)", "ended with exit code 5: PLEASE submit a bug report"),
    "no word": ("sys.exit(1)", "ended with exit code 1: it printed nothing"),
    "a crash after a finding": (FAKE.replace("import sys\n", "") + "sys.exit(3)", "ended with exit code 3"),
    "no compilation": (
        "print('error: cannot find CUDA installation; provide its path via --cuda-path [clang-diagnostic-error]')\nsys.exit(1)",
        "could not compile the kernel: error: cannot find CUDA installation",
    ),
}


@pytest.mark.parametrize("name", _NO_VERDICT)
def test_a_kernel_without_a_verdict_is_an_error(tmp_path, monkeypatch, capsys, name):
    """Only the lower-case word ``error`` counted, so a tool that ran out of memory on every kernel gave a green gate."""
    code, said = _NO_VERDICT[name]
    monkeypatch.setattr(sys.modules[__name__], "FAKE", "import sys\n" + code + "\n")
    rep = find_cuda_clang_tidy(_corpus(tmp_path, KERNEL), clang_tidy=_fake(tmp_path), use_git=False, cuda_path="")
    assert len(rep.errors) == 1 and rep.errors[0].startswith("m.py::SRC: clang-tidy ") and said in rep.errors[0]
    assert main([str(tmp_path / "pkg"), "--clang-tidy", str(tmp_path / Path(_fake(tmp_path)).name), "--require"]) == 1
    assert said in capsys.readouterr().out


def test_findings_that_a_configuration_turns_into_errors_are_findings_only(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "FAKE", FAKE.replace("warning: ", "error: ") + "sys.exit(1)\n")
    rep = find_cuda_clang_tidy(_corpus(tmp_path, KERNEL), clang_tidy=_fake(tmp_path), use_git=False, cuda_path="")
    assert rep.findings and not rep.errors


def test_a_kernel_that_takes_too_long_is_an_error(tmp_path, monkeypatch):
    import subprocess

    def run(cmd, *, timeout, **_kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout)

    fake = _fake(tmp_path)
    monkeypatch.setattr(cct.subprocess, "run", run)
    rep = find_cuda_clang_tidy(_corpus(tmp_path, KERNEL), clang_tidy=fake, use_git=False, cuda_path="", timeout=7)
    assert rep.errors == ["m.py::SRC: clang-tidy did not finish within 7 s"]


def test_a_tool_path_that_leads_nowhere_is_the_loud_skip(tmp_path, capsys):
    root = _corpus(tmp_path, KERNEL)
    assert main([str(root), "--clang-tidy", str(tmp_path / "no_such_tool")]) == EXIT_SKIPPED
    assert "no_such_tool" in capsys.readouterr().err
    assert main([str(root), "--clang-tidy", str(tmp_path / "no_such_tool"), "--require"]) == EXIT_REQUIRED_MISSING


def test_two_kernels_never_share_a_file(tmp_path):
    """``a/b.py::K`` and ``a_b.py::K`` had one name, so with ``--keep-dir`` the second one replaced the first."""
    root = tmp_path / "pkg"
    for name in ("a/b.py", "a_b.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(KERNEL)
    rep = find_cuda_clang_tidy(root, clang_tidy=_fake(tmp_path), use_git=False, cuda_path="", keep_dir=tmp_path / "kept")
    assert rep.checked == 2 and len(list((tmp_path / "kept").glob("*.cu"))) == 2


@pytest.mark.parametrize("args", [["--only", "no_such_kernel"], ["--limit", "0"]])
def test_a_choice_that_leaves_no_kernel_is_no_success(tmp_path, capsys, args):
    fake = _fake(tmp_path)
    root = _corpus(tmp_path, KERNEL)
    assert main([str(root), "--clang-tidy", fake, *args]) == 2
    assert "leave no kernel under" in capsys.readouterr().err
    assert main([str(root), "--clang-tidy", fake, "--only", "SRC"]) == 1


def test_the_kernel_files_go_at_the_end(tmp_path, monkeypatch):
    import tempfile

    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    assert find_cuda_clang_tidy(_corpus(tmp_path, KERNEL), clang_tidy=_fake(tmp_path), use_git=False, cuda_path="").checked == 1
    assert not list(temp.iterdir())
