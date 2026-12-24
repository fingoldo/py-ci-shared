"""``bump_pin`` rewrites only the py-ci-shared pin lines of one checkout, dry run by default (audit 47-T8)."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared import bump_pin
from py_ci_shared.adoption_matrix import find_pins

SHA = "5264e5d0a1b2c3d4e5f60718293a4b5c6d7e8f90"
OLD_SHA = "9c77ed4b3ee22964bf377d6547c46992d91a29be"

WORKFLOW = (
    "jobs:\n"
    "  lint:\n"
    "    uses: fingoldo/py-ci-shared/.github/workflows/ruff-blocking.yml@v1.23.9  # v1.23.9\n"
    "    with:\n"
    "      py-ci-shared-ref: v1.23.9\n"
    "    steps:\n"
    "      - uses: actions/checkout@v7  # v7\n"
)


def _repo(tmp_path: Path, files: dict) -> Path:
    root = tmp_path / "consumer"
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    return root


def test_rewrite_moves_the_uses_pin_the_input_and_the_comment_and_nothing_else():
    out = bump_pin.rewrite(WORKFLOW, "v1.23.11")
    assert "ruff-blocking.yml@v1.23.11  # v1.23.11" in out
    assert "py-ci-shared-ref: v1.23.11" in out
    assert "actions/checkout@v7  # v7" in out


def test_a_sha_ref_replaces_the_version_comment_with_the_sha():
    out = bump_pin.rewrite(WORKFLOW, "5264e5d0a1b2c3d4e5f60718293a4b5c6d7e8f90")
    assert "ruff-blocking.yml@5264e5d0a1b2c3d4e5f60718293a4b5c6d7e8f90  # 5264e5d0a1b2c3d4e5f60718293a4b5c6d7e8f90" in out
    assert "# v1.23.9" not in out


def test_a_git_url_pin_in_a_requirements_file_is_moved_and_a_dot_git_suffix_is_kept():
    text = "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared.git@v1.23.9\n"
    assert bump_pin.rewrite(text, "v1.23.11") == "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared.git@v1.23.11\n"


def test_crlf_line_endings_survive_a_rewrite():
    text = "    uses: fingoldo/py-ci-shared/.github/workflows/x.yml@v1.23.9\r\n"
    assert bump_pin.rewrite(text, "v1.23.11") == "    uses: fingoldo/py-ci-shared/.github/workflows/x.yml@v1.23.11\r\n"


def test_a_dry_run_prints_the_diff_and_writes_nothing(tmp_path, capsys):
    root = _repo(tmp_path, {".github/workflows/ci.yml": WORKFLOW})
    before = (root / ".github/workflows/ci.yml").read_bytes()
    assert bump_pin.main(["v1.23.11", str(root)]) == 0
    assert (root / ".github/workflows/ci.yml").read_bytes() == before
    shown = capsys.readouterr().out
    assert "-    uses: fingoldo/py-ci-shared/.github/workflows/ruff-blocking.yml@v1.23.9" in shown
    assert "+    uses: fingoldo/py-ci-shared/.github/workflows/ruff-blocking.yml@v1.23.11" in shown


def test_write_rewrites_the_pin_files_of_the_given_checkout(tmp_path):
    root = _repo(
        tmp_path,
        {
            ".github/workflows/ci.yml": WORKFLOW,
            ".pre-commit-config.yaml": "repos:\n  - repo: https://github.com/fingoldo/py-ci-shared\n    rev: v1.23.9  # v1.23.9\n",
            "pyproject.toml": "[project]\nname = 'x'\n",
            "src/app.py": "PIN = 'fingoldo/py-ci-shared@v1.23.9'\n",
        },
    )
    assert bump_pin.main(["v1.23.11", str(root), "--write"]) == 0
    assert "@v1.23.11" in (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert (root / ".pre-commit-config.yaml").read_text(encoding="utf-8").endswith("    rev: v1.23.11  # v1.23.11\n")
    # only pin-bearing files are touched: a Python source line that mentions the pin is left alone
    assert "fingoldo/py-ci-shared@v1.23.9" in (root / "src/app.py").read_text(encoding="utf-8")


def test_nothing_outside_the_given_checkout_is_written(tmp_path):
    outside = tmp_path / "other" / ".github" / "workflows" / "ci.yml"
    outside.parent.mkdir(parents=True)
    outside.write_text(WORKFLOW, encoding="utf-8")
    root = _repo(tmp_path, {".github/workflows/ci.yml": WORKFLOW})
    assert bump_pin.main(["v1.23.11", str(root), "--write"]) == 0
    assert outside.read_text(encoding="utf-8") == WORKFLOW


def test_a_symlink_out_of_the_checkout_is_not_followed(tmp_path):
    root = _repo(tmp_path, {"pyproject.toml": "[project]\nname = 'x'\n"})
    outside = tmp_path / "outside.toml"
    outside.write_text("dep = 'fingoldo/py-ci-shared@v1.23.9'\n", encoding="utf-8")
    link = root / "requirements-link.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks need a privilege on this platform")
    assert bump_pin.main(["v1.23.11", str(root), "--write"]) == 0
    assert outside.read_text(encoding="utf-8") == "dep = 'fingoldo/py-ci-shared@v1.23.9'\n"


@pytest.mark.parametrize("ref", ["", "v1.23.11; rm -rf /", "$(id)", "a b", "v1.23.11\n", "-v1.23.11", "--dry-run"])
def test_a_ref_that_git_would_not_take_as_a_name_is_refused(tmp_path, capsys, ref):
    """``--dry-run`` in the place of the ref was written into every pin."""
    root = _repo(tmp_path, {".github/workflows/ci.yml": WORKFLOW})
    assert bump_pin.main(["--write", "--", ref, str(root)]) == 2
    assert (root / ".github/workflows/ci.yml").read_text(encoding="utf-8") == WORKFLOW
    assert "refusing ref" in capsys.readouterr().err


@pytest.mark.parametrize("args", [[], ["v1.23.11"], ["v1.23.11", "a", "b"], ["--dry-run", "a"]])
def test_a_command_line_that_cannot_be_run_exits_2(capsys, args):
    with pytest.raises(SystemExit) as exc:
        bump_pin.main(args)
    assert exc.value.code == 2 and "usage: bump_pin" in capsys.readouterr().err


@pytest.mark.parametrize("encoding", ["latin-1", "utf-16"])
def test_a_file_that_is_not_utf8_is_left_alone_and_named(tmp_path, capsys, encoding):
    """The last line said that no pin differs, with exit code 0, although the file that was left out holds an old one."""
    content = "# Zo\xeb\npy-ci-shared @ git+https://github.com/fingoldo/py-ci-shared@v1.23.9\n".encode(encoding)
    root = _repo(tmp_path, {".github/workflows/ci.yml": WORKFLOW})
    (root / "requirements.txt").write_bytes(content)
    (root / "requirements-other.txt").write_bytes("# Zo\xeb\nnumpy\n".encode(encoding))
    assert bump_pin.main(["v1.23.11", str(root), "--write"]) == 1
    said = capsys.readouterr().err
    assert "requirements.txt names py-ci-shared but is not UTF-8: NOT moved, change it by hand" in said and "requirements-other.txt" not in said
    assert (root / "requirements.txt").read_bytes() == content
    assert "@v1.23.11" in (root / ".github/workflows/ci.yml").read_text(encoding="utf-8"), "the other files are still moved"


def test_a_file_that_another_program_changes_meanwhile_is_named(tmp_path, capsys, monkeypatch):
    root = _repo(tmp_path, {"requirements.txt": _EVERY_FORM["requirements.txt"]})
    saved = "numpy\n" + _EVERY_FORM["requirements.txt"]
    real = bump_pin.rewrite_file

    def saved_first(path, old, new):
        path.write_bytes(saved.encode("utf-8"))
        real(path, old, new)

    monkeypatch.setattr(bump_pin, "rewrite_file", saved_first)
    assert bump_pin.main(["v1.23.11", str(root), "--write"]) == 1
    assert "requirements.txt was changed by another program meanwhile: NOT moved" in capsys.readouterr().err
    assert (root / "requirements.txt").read_text(encoding="utf-8") == saved


def test_a_missing_checkout_is_a_usage_error(tmp_path):
    assert bump_pin.main(["v1.23.11", str(tmp_path / "nope")]) == 2


@pytest.mark.parametrize(
    "block",
    [
        "  - repo: https://github.com/fingoldo/py-ci-shared\n    rev: {ref}  # {label}  # pragma: allowlist secret\n    hooks:\n      - id: a\n",
        "  - repo: 'https://github.com/fingoldo/py-ci-shared.git'\n    # moved by bump_pin\n    rev: \"{ref}\"  # {label}\n    hooks:\n      - id: a\n",
        "  - rev: {ref}  # {label}\n    repo: git@github.com:fingoldo/py-ci-shared.git\n    hooks:\n      - id: a\n",
        "- repo: https://github.com/fingoldo/py-ci-shared\n  hooks:\n  - id: a\n    args: [--rev, v1.23.9]\n  rev: {ref}  # {label}\n",
    ],
)
def test_the_rev_of_the_pre_commit_repository_is_moved_and_no_other_rev(block: str) -> None:
    other = "  - repo: https://github.com/astral-sh/ruff-pre-commit\n    rev: v1.23.9  # v1.23.9\n    hooks:\n      - id: ruff\n"
    other = other if block.startswith("  -") else other.replace("\n  ", "\n")[2:]
    text = "repos:\n" + other + block.format(ref=OLD_SHA, label="v1.23.9") + other
    assert bump_pin.rewrite(text, SHA, "v1.23.11") == "repos:\n" + other + block.format(ref=SHA, label="v1.23.11") + other


@pytest.mark.parametrize("keys", ["repository: fingoldo/py-ci-shared\n          ref: {ref}  # {label}", "ref: '{ref}'\n          repository: fingoldo/py-ci-shared"])
def test_the_ref_of_a_checkout_step_is_moved_and_no_other_checkout(keys: str) -> None:
    step = "      - uses: actions/checkout@v7\n        with:\n          {keys}\n          path: shared\n"
    other = "      - uses: actions/checkout@v7\n        with:\n          repository: fingoldo/pyutilz\n          ref: v1.23.9\n"
    text = "    steps:\n" + other + step.format(keys=keys.format(ref="v1.23.9", label="v1.23.9")) + other
    assert bump_pin.rewrite(text, "v1.23.11") == "    steps:\n" + other + step.format(keys=keys.format(ref="v1.23.11", label="v1.23.11")) + other


@pytest.mark.parametrize(
    "before, ref, after",
    [
        ('tag = "v1.23.9"', "v1.23.11", 'tag = "v1.23.11"'),
        ('tag = "v1.23.9"', SHA, f'rev = "{SHA}"'),
        (f"rev = '{OLD_SHA}'", "v1.23.11", "rev = 'v1.23.11'"),
        ('branch = "master"', "v1.23.11", 'tag = "v1.23.11"'),
        ('tag = "v1.23.9"', "master", 'branch = "master"'),
    ],
)
def test_a_uv_or_poetry_source_is_moved_under_the_key_that_can_hold_the_ref(before: str, ref: str, after: str) -> None:
    inline = 'other = {{ git = "https://github.com/x/other", tag = "v1.23.9" }}\npy-ci-shared = {{ git = "https://github.com/fingoldo/py-ci-shared", {ref} }}\n'
    table = '[tool.uv.sources.other]\ntag = "v1.23.9"\n\n[tool.uv.sources.py-ci-shared]\n{ref}\ngit = "https://github.com/fingoldo/py-ci-shared.git"\n\n[tool.x]\ntag = "v1.23.9"\n'
    for text in ("[tool.uv.sources]\n" + inline, table):
        assert bump_pin.rewrite(text.format(ref=before), ref) == text.format(ref=after)


def test_an_expression_or_a_shell_variable_is_not_a_pin(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = (
        "jobs:\n  a:\n    uses: fingoldo/py-ci-shared/.github/workflows/x.yml@v1.23.9\n    with:\n      py-ci-shared-ref: ${{ inputs.ref }}\n"
        '  b:\n    steps:\n      - run: pip install "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared.git@${REF}"\n'
    )
    assert bump_pin.rewrite(text, "v1.23.11") == text.replace("@v1.23.9", "@v1.23.11")
    assert bump_pin.main(["v1.23.11", str(_repo(tmp_path, {".github/workflows/ci.yml": text}))]) == 0
    assert "takes its ref from a variable" in capsys.readouterr().err


def test_a_commit_ref_gets_the_release_as_its_comment_and_the_next_bump_replaces_a_commit_comment() -> None:
    line = "    uses: fingoldo/py-ci-shared/.github/workflows/x.yml@{ref}  # {label}  # pragma: allowlist secret\n"
    once = bump_pin.rewrite(line.format(ref="v1.23.9", label="v1.23.9"), SHA, "v1.23.11")
    assert once == line.format(ref=SHA, label="v1.23.11")
    bare = bump_pin.rewrite(line.format(ref="v1.23.9", label="v1.23.9"), OLD_SHA)
    assert bare == line.format(ref=OLD_SHA, label=OLD_SHA)
    assert bump_pin.rewrite(bare, "v1.23.11") == line.format(ref="v1.23.11", label="v1.23.11")


_EVERY_FORM = {
    ".github/workflows/ci.yml": WORKFLOW
    + '      - uses: actions/checkout@v7\n        with:\n          repository: fingoldo/py-ci-shared\n          ref: "v1.23.9"\n'
    + "      - run: git clone --depth 1 --branch v1.23.9 https://github.com/fingoldo/py-ci-shared.git shared\n"
    + "  quoted:\n    uses: fingoldo/py-ci-shared/.github/workflows/x.yml@v1.23.9\n    with:\n      py-ci-shared-ref: 'v1.23.9'\n",
    ".github/actions/lint/action.yaml": "runs:\n  steps:\n    - uses: fingoldo/py-ci-shared/.github/actions/x@v1.23.9\n",
    ".pre-commit-config.yaml": "repos:\n  - repo: https://github.com/fingoldo/py-ci-shared\n    rev: v1.23.9\n    hooks:\n      - id: a\n",
    "requirements.txt": "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared@v1.23.9  # v1.23.9\n",
    "requirements-dev.in": "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared@v1.23.9\n",
    "constraints.txt": "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared.git@v1.23.9\n",
    "docs/dev-requirements.txt": "git+ssh://git@github.com/fingoldo/py-ci-shared.git@v1.23.9\n",
    "pyproject.toml": '[project]\nname = "x"\n[tool.uv.sources]\npy-ci-shared = { git = "https://github.com/fingoldo/py-ci-shared", tag = "v1.23.9" }\n',
}


@pytest.mark.parametrize("ref, stays", [("v1.23.11", []), (SHA, ["config-clone"])])
def test_every_pin_the_adoption_matrix_reads_is_moved_or_named(tmp_path: Path, capsys: pytest.CaptureFixture[str], ref: str, stays: list[str]) -> None:
    root = _repo(tmp_path, _EVERY_FORM)
    assert len(find_pins(root)) == 13 and {pin.ref for pin in find_pins(root)} == {"v1.23.9"}
    assert bump_pin.main([ref, str(root)]) == (1 if stays else 0)
    dry = capsys.readouterr().err
    assert bump_pin.main([ref, str(root), "--write"]) == (1 if stays else 0)
    assert capsys.readouterr().err == dry, "a dry run names the same pins"
    left = [pin for pin in find_pins(root) if pin.ref != ref]
    assert [pin.target for pin in left] == stays
    assert all(f"{pin.path}:{pin.line} ({pin.target} at v1.23.9) was NOT moved" in dry for pin in left)


def test_a_pin_the_tool_does_not_own_and_a_uv_lock_are_named(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lock = f'[[package]]\nname = "py-ci-shared"\nversion = "1"\nsource = {{ git = "https://github.com/fingoldo/py-ci-shared?tag=v1.23.9#{OLD_SHA}" }}\n'
    root = _repo(tmp_path, {"requirements.txt": "py-ci-shared @ git+https://github.com/somebody/py-ci-shared@v1.23.9\n", "uv.lock": lock})
    assert bump_pin.main(["v1.23.11", str(root), "--write"]) == 1
    shown = capsys.readouterr()
    assert "requirements.txt:1 (package at v1.23.9) was NOT moved" in shown.err
    assert "uv lock --upgrade-package py-ci-shared" in shown.out
    assert (root / "uv.lock").read_text(encoding="utf-8") == lock


def test_release_must_be_a_release_tag(tmp_path: Path) -> None:
    assert bump_pin.main([SHA, str(tmp_path), "--release", "1.23"]) == 2


@pytest.mark.parametrize(
    "line",
    [
        "with: {{py-ci-shared-ref: {ref}, python-version: '3.12'}}\n",
        "with: {{py-ci-shared-ref: {ref}}}\n",
        "run: pip install git+https://github.com/fingoldo/py-ci-shared@{ref}; py-ci-shared run-all\n",
        "run: pip install git+https://github.com/fingoldo/py-ci-shared@{ref}. Then go on\n",
        "- {{repo: https://github.com/fingoldo/py-ci-shared, hooks: [{{id: a}}, {{id: b}}], rev: {ref}}}  # {ref}\n",
        "- {{uses: actions/checkout@v7, with: {{ref: {ref}, repository: fingoldo/py-ci-shared}}}}\n",
    ],
)
def test_what_stands_behind_a_ref_stays(line: str) -> None:
    """The ``,`` of a flow mapping and the ``;`` of a shell line went with the old ref, and the tool said "rewrote 1 file(s)"."""
    assert bump_pin.rewrite(line.format(ref="v1.23.9"), "v1.23.11") == line.format(ref="v1.23.11")


def test_a_ref_with_a_variable_in_it_is_not_a_pin() -> None:
    text = "pip install git+https://github.com/fingoldo/py-ci-shared@v${VERSION}\npip install git+https://github.com/fingoldo/py-ci-shared@v1.$MINOR\n"
    assert bump_pin.rewrite(text, "v1.23.11") == text


@pytest.mark.parametrize(
    "table",
    [
        'py-ci-shared.git = "https://github.com/fingoldo/py-ci-shared"\npy-ci-shared.tag = "{ref}"\nother.git = "https://github.com/x/other"\nother.tag = "v1.23.9"\n',
        'other.tag = "v1.23.9"\n"py-ci-shared".tag = "{ref}"\npy-ci-shared.git = "https://github.com/fingoldo/py-ci-shared"\n',
        'x = {{ other = {{git = "https://github.com/x/other", tag = "v1.23.9"}}, py-ci-shared = {{git = "https://github.com/fingoldo/py-ci-shared", tag = "{ref}"}} }}\n',
        'py-ci-shared = [{{git = "https://github.com/fingoldo/py-ci-shared", tag = "{ref}"}}, {{tag = "{ref}", git = "https://github.com/fingoldo/py-ci-shared"}}]\n',
    ],
    ids=["dotted keys", "dotted keys, ours last", "one line", "two sources"],
)
def test_the_tag_of_another_source_stays(table: str) -> None:
    text = "[tool.uv.sources]\n" + table
    assert bump_pin.rewrite(text.format(ref="v1.23.9"), "v1.23.11") == text.format(ref="v1.23.11")


def test_a_frozen_comment_moves_with_its_pin() -> None:
    """``pre-commit autoupdate --freeze`` writes it, and it went on naming the old release."""
    text = "repos:\n  - repo: https://github.com/fingoldo/py-ci-shared\n    rev: {}  # {}\n"
    old = text.format(OLD_SHA, "frozen: v1.23.9")
    assert bump_pin.rewrite(old, "v1.23.11") == text.format("v1.23.11", "v1.23.11")
    assert bump_pin.rewrite(old, SHA, "v1.23.11") == text.format(SHA, "frozen: v1.23.11")


@pytest.mark.parametrize("step", ["read", "write"])
def test_a_file_that_cannot_be_read_or_written_is_named_and_the_others_move(tmp_path, capsys, monkeypatch, step):
    pin = "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared@{}\n"
    root = _repo(tmp_path, {f"{name}/requirements.txt": pin.format("v1.23.9") for name in "abc"})
    refused = root / "b" / "requirements.txt"
    owner, name = (Path, "read_bytes") if step == "read" else (bump_pin, "rewrite_file")
    real = getattr(owner, name)

    def refuses(path, *args):
        if path == refused:
            raise PermissionError(13, "the file is read-only")
        return real(path, *args)

    with monkeypatch.context() as patched:
        patched.setattr(owner, name, refuses)
        assert bump_pin.main(["v1.23.11", str(root), "--write"]) == 1
    assert "b/requirements.txt cannot be" in capsys.readouterr().err
    assert [(root / name / "requirements.txt").read_text(encoding="utf-8") == pin.format("v1.23.11") for name in "abc"] == [True, False, True]


def test_an_entry_over_several_lines_in_braces_is_named(tmp_path, capsys):
    entry = "repos:\n  - {repo: https://github.com/fingoldo/py-ci-shared,\n     rev: v1.23.9, hooks: [{id: a}]}\n"
    root = _repo(tmp_path, {".pre-commit-config.yaml": entry})
    assert bump_pin.main(["v1.23.11", str(root), "--write"]) == 1
    assert ".pre-commit-config.yaml has py-ci-shared at v1.23.9 in a spelling this tool does not change: NOT moved" in capsys.readouterr().err


def test_a_file_that_would_not_parse_any_more_is_left_alone(tmp_path, capsys, monkeypatch):
    root = _repo(tmp_path, {".github/workflows/ci.yml": WORKFLOW})
    monkeypatch.setattr(bump_pin, "rewrite", lambda text, ref, label=None: text + "}")
    assert bump_pin.main(["v1.23.11", str(root), "--write"]) == 1
    assert "ci.yml would not be readable any more: NOT moved" in capsys.readouterr().err
    assert (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8") == WORKFLOW
