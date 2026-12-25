"""A tool changes a file of the user through ``_core.rewrite.rewrite_file``: all of the new content or none of it, and never over an edit it has not seen.

Seven modules read such a file and wrote it again in place. A full disk at that moment left a shell profile of 0 bytes, and what another program had saved
meanwhile was gone without a word. A module that opens files for writing itself is listed here, with what it writes.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from py_ci_shared._core import parse_file, rewrite

SRC = Path(__file__).resolve().parents[1] / "src" / "py_ci_shared"

EXEMPT = {
    "_consumers.py": "the list of clones that it has just made",
    "_core/baseline.py": "the door for baselines, atomic_write_text",
    "_core/cache_files.py": "the door for the caches under ~/.cache",
    "_core/rewrite.py": "the door itself",
    "_core/scratch.py": "the owner of a folder that it has just made",
    "_mutation_checkpoint.py": "appends one line to its own checkpoint, after a look that it is one",
    "_mutation_model.py": "a mutant, in the copy of the repository",
    "_mutation_speed.py": "a coverage configuration in the copy of the repository",
    "_mutation_worker.py": "a pipe to its parent",
    "_scaffold.py": "new files of this repository",
    "_unstaged_files.py": "patches in its own folder, and a changed file that it had moved away while a program holds the present one open",
    "adoption_matrix.py": "the report that --output names",
    "bump_pin.py": "copies of the files in a temporary folder, to read their pins",
    "checkout_resolution.py": "a test in the copy of the repository",
    "ci_health.py": "the report that --output names, and the step summary of a CI job, which is appended to",
    "cli.py": "the step summary of a CI job, which is appended to",
    "corpus_drift.py": "the report that --output names",
    "cuda_clang_tidy.py": "kernels in its own folder",
    "cuda_offline_report.py": "a compiled kernel in its own folder",
    "dart_doc_examples.py": "the examples and a package list in its own temporary folder",
    "embedded_postgres.py": "logs and the owner of its own data folder",
    "hook_attestation.py": "a git hook of its own",
    "hook_script_runs.py": "stand-ins for the tools and their log in the folder of the test",
    "host_gate_lock.py": "tickets of its own queue",
    "install_safe_hook.py": "a second file beside the hook, which then takes its place",
    "pytest_run.py": "the output file that its command line names",
    "setup_env.py": "two settings files of its own, beside the shell profile, which goes through the door",
    "stale_baseline_sweep.py": "the report that --output names, and the rows of its own probe",
    "sync_and_push.py": "logs",
    "teeth_sweep.py": "a planted defect in the checkout, whose file it has copied before",
}


def _writes(tree: ast.Module) -> "list[int]":
    """The lines that write a file: ``x.write_text(...)``, ``x.write_bytes(...)``, and ``open`` or ``os.fdopen`` with a mode that writes.

    A plain ``write_text(...)`` prints: it is ``_core.console``'s."""
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        method = node.func.attr if isinstance(node.func, ast.Attribute) else ""
        name = method or getattr(node.func, "id", "")
        given = [arg.value for arg in [*node.args, *(k.value for k in node.keywords if k.arg == "mode")] if isinstance(arg, ast.Constant)]
        modes = [mode for mode in given if isinstance(mode, str) and set(mode) <= set("rwaxbt+U")]
        if method in ("write_text", "write_bytes") or (name in ("open", "fdopen") and any(set(mode) & set("wax+") for mode in modes)):
            lines.append(node.lineno)
    return lines


def test_only_the_listed_modules_write_files_themselves():
    found = {path.relative_to(SRC).as_posix(): _writes(parse_file(path)) for path in sorted(SRC.rglob("*.py"))}
    writing = {rel: lines for rel, lines in found.items() if lines}
    unlisted = {rel: lines for rel, lines in writing.items() if rel not in EXEMPT}
    assert unlisted == {}, "use rewrite_file for a file of the user, atomic_write_text for a baseline"
    assert sorted(EXEMPT) == sorted(rel for rel in writing if rel in EXEMPT), "an exemption that is no longer needed"


def test_the_check_sees_every_spelling():
    source = (
        "p.write_text('x')\nPath(q).write_bytes(b'')\nopen(p, 'w')\nopen(p, mode='ab')\np.open('r+b')\nos.fdopen(fd, 'x')\n"
        "open(p)\nopen(p, 'rb')\nopen('w.txt')\np.read_text('utf-8')\nwrite_text('printed')\n"
    )
    assert _writes(ast.parse(source)) == [1, 2, 3, 4, 5, 6]


_PINNED = "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared@v1.23.9\n"
_HOOKS = (
    "repos:\n  - repo: local\n    hooks:\n      - id: py_ci_shared-mypy\n        name: mypy\n        entry: python -m py_ci_shared.mypy_gate src\n"
    "        language: system\n        stages: [pre-push]\n"
)
_WORKFLOW = "name: ci\non: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"


def _tool(name: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> "tuple[str, str, object, list[str]]":
    """The file that the tool changes, its content, the tool's ``main`` and the arguments."""
    from py_ci_shared import black_filtered_apply, bump_pin, setup_env, workflow_runner_labels, wrap_prepush_hooks

    if name == "setup_env":
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: root))
        monkeypatch.setattr(setup_env.platform, "system", lambda: "Linux")
        monkeypatch.setattr(setup_env.subprocess, "run", lambda *a, **k: None)
        return ".bashrc", "alias ll='ls -l'\n", setup_env.main, []
    if name == "black_filtered_apply":
        monkeypatch.setattr(black_filtered_apply, "run_black_stdin", lambda src, *a, **k: src.replace("  =  ", " = "))
        return "mod.py", "x  =  1\n", black_filtered_apply.main, ["--config", "pyproject.toml", "--write", str(root / "mod.py")]
    return {
        "bump_pin": ("requirements.txt", _PINNED, bump_pin.main, ["v1.23.11", str(root), "--write"]),
        "wrap_prepush_hooks": (".pre-commit-config.yaml", _HOOKS, wrap_prepush_hooks.main, [str(root), "--write"]),
        "workflow_runner_labels": (".github/workflows/ci.yml", _WORKFLOW, workflow_runner_labels.main, [str(root), "--fix"]),
    }[name]


@pytest.mark.parametrize("name", ["setup_env", "black_filtered_apply", "bump_pin", "wrap_prepush_hooks", "workflow_runner_labels"])
def test_a_tool_that_cannot_write_leaves_the_file_whole_and_fails(tmp_path, monkeypatch, capsys, name):
    file, text, main, args = _tool(name, tmp_path, monkeypatch)
    path = tmp_path / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))  # write_text takes newline= from 3.10

    def full(*_args):
        raise OSError(28, "No space left on device")

    def exit_code() -> int:
        try:
            return int(main(args) or 0)  # type: ignore[operator]
        except SystemExit as exc:
            return int(exc.code or 0)

    with monkeypatch.context() as patch:
        patch.setattr(rewrite, "replace_file", full)
        try:
            code = exit_code()
        except OSError:  # a traceback names the reason too, and its exit code is 1
            code = 1
    assert code != 0 and path.read_bytes() == text.encode("utf-8") and [p for p in path.parent.iterdir() if p.name.endswith(".tmp")] == []
    capsys.readouterr()
    exit_code()
    assert path.read_text(encoding="utf-8") != text, "the same call changes the file when the disk has room"
