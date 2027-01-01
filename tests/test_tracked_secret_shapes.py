"""Tests for py_ci_shared.tracked_secret_shapes, over real git repositories built in tmp_path.

Every token here is a fake built at run time from pieces, so no token-shaped text sits in this repository's files, and every
assertion about output checks that the matched text is NOT in it.
"""

from __future__ import annotations

import itertools
import re
import os
import subprocess
from pathlib import Path

import pytest

from py_ci_shared import committed_line_endings
from py_ci_shared import tracked_secret_shapes as tss
from py_ci_shared._core import CorpusError, EmptyScanError
from py_ci_shared._core.config import ConfigError

PREFIX = "oauth2v2_"
FAKE = PREFIX + "int_" + "0f1e2d3c4b5a6978" * 2  # a fake of the incident's shape, obviously not a credential  # pragma: allowlist secret
HEX_ONLY = PREFIX + "0f1e2d3c4b5a6978" * 2  # pragma: allowlist secret
SHAPES = {"upwork_bearer": PREFIX + "(int_)?[0-9a-f]{20,}", "internal": PREFIX + "int_[0-9a-f]{32}"}
ONE = {"upwork_bearer": PREFIX + "(int_)?[0-9a-f]{20,}"}
WIDE_CONFIG = ("[tool.py_ci_shared.secret_shapes]\nu = '" + PREFIX + "[0-9a-z_]{20,}'\n").encode()


def _git(repo: Path, *args: str) -> None:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def _repo(tmp_path: Path, files: "dict[str, bytes]") -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "core.autocrlf", "false")
    for rel, data in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(data)
    _git(repo, "add", "-A")
    return repo


def _at(found):
    return [(f.path, f.line) for f in found]


def test_the_seeded_token_is_reported_at_path_line_with_shape_and_length_only(tmp_path):
    repo = _repo(tmp_path, {"scripts/a.py": f'x = 1\nTOKEN = "{HEX_ONLY}"\n'.encode()})
    found = tss.find_tracked_secret_shapes(repo, shapes=ONE)
    assert [(f.path, f.line, f.rule) for f in found] == [("scripts/a.py", 2, tss.RULE)]
    assert f"upwork_bearer shape matched ({len(HEX_ONLY)} chars, column 10)" in found[0].message
    assert HEX_ONLY not in found[0].message and PREFIX not in found[0].message


def test_the_assertion_text_and_the_cli_output_never_hold_the_matched_text(tmp_path, capsys):
    repo = _repo(tmp_path, {"a.js": f"const t = '{FAKE}';\n".encode(), "pyproject.toml": WIDE_CONFIG})
    with pytest.raises(AssertionError) as exc:
        tss.assert_no_tracked_secret_shapes(repo, shapes=SHAPES)
    assert "a.js:1" in str(exc.value) and "history is not rewritten" in str(exc.value)
    assert FAKE not in str(exc.value) and "0f1e2d3c" not in str(exc.value)
    assert tss.main(["--root", str(repo)]) == 1
    out = capsys.readouterr()
    assert "a.js:1" in out.out and "0f1e2d3c" not in out.out + out.err and PREFIX not in out.out + out.err


def test_negative_control_the_same_line_with_the_allow_marker_is_not_reported(tmp_path):
    repo = _repo(tmp_path, {"t.py": f'FAKE = "{FAKE}"  # {tss.ALLOW_MARKER}\n'.encode()})
    assert tss.find_tracked_secret_shapes(repo, shapes=ONE) == []


def test_the_marker_exempts_only_its_own_line(tmp_path):
    body = f"# {tss.ALLOW_MARKER}\nA = '{FAKE}'\nB = '{FAKE}'  # {tss.ALLOW_MARKER}\nC = '{FAKE}'\n"
    repo = _repo(tmp_path, {"t.py": body.encode()})
    assert _at(tss.find_tracked_secret_shapes(repo, shapes=ONE)) == [("t.py", 2), ("t.py", 4)]


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    plain = tss.find_tracked_secret_shapes(_repo(tmp_path / "p", {"a.txt": f"{HEX_ONLY}\n".encode()}), shapes=ONE)
    bom = tss.find_tracked_secret_shapes(_repo(tmp_path / "b", {"a.txt": b"\xef\xbb\xbf" + f"{HEX_ONLY}\n".encode()}), shapes=ONE)
    assert plain and bom == plain


def test_two_matches_on_a_line_and_two_shapes_are_each_a_finding(tmp_path):
    repo = _repo(tmp_path, {"a.txt": f"{FAKE} {FAKE}\n".encode()})
    found = tss.find_tracked_secret_shapes(repo, shapes=SHAPES)
    assert len(found) == 4 and {f.message.split()[0] for f in found} == {"upwork_bearer", "internal"}
    assert len({f.key for f in found}) == 4  # a baseline-style multiset would collapse equal keys, so they are distinct


def test_min_length_is_a_boundary_on_the_match_length(tmp_path):
    repo = _repo(tmp_path, {"a.txt": f"{HEX_ONLY}\n".encode()})
    n = len(HEX_ONLY)
    at = {"s": {"pattern": PREFIX + "[0-9a-f]+", "min_length": n}}
    above = {"s": {"pattern": PREFIX + "[0-9a-f]+", "min_length": n + 1}}
    assert len(tss.find_tracked_secret_shapes(repo, shapes=at)) == 1
    assert tss.find_tracked_secret_shapes(repo, shapes=above) == []


def test_the_note_is_carried_into_the_finding(tmp_path):
    repo = _repo(tmp_path, {"a.txt": f"{HEX_ONLY}\n".encode()})
    found = tss.find_tracked_secret_shapes(repo, shapes={"s": {"pattern": PREFIX + "[0-9a-f]+", "note": "rotate it in the vault"}})
    assert "rotate it in the vault" in found[0].message


def test_binary_and_oversized_blobs_are_skipped_and_counted(tmp_path):
    big = f"{FAKE}\n".encode() + b"x" * 100
    repo = _repo(tmp_path, {"img.bin": b"\x00" + FAKE.encode(), "big.txt": big, "ok.txt": b"fine\n", "hit.txt": f"{FAKE}\n".encode()})
    report = tss.scan_tracked_secret_shapes(repo, shapes=ONE, max_bytes=len(big) - 1)
    assert (report.skipped_binary, report.skipped_large, report.scanned) == (1, 1, 2)
    assert _at(report.findings) == [("hit.txt", 1)]
    assert "1 binary, 1 over the size cap" in report.summary()
    assert tss.scan_tracked_secret_shapes(repo, shapes=ONE, max_bytes=len(big)).skipped_large == 0  # exactly at the cap is read


def test_the_index_is_read_not_the_work_tree_and_untracked_files_are_ignored(tmp_path):
    repo = _repo(tmp_path, {"a.txt": f"{FAKE}\n".encode(), "ok.txt": b"fine\n"})
    (repo / "a.txt").write_text("cleaned after staging\n")  # the commit would still contain the token
    (repo / "untracked.txt").write_text(f"{FAKE}\n")
    assert _at(tss.find_tracked_secret_shapes(repo, shapes=ONE)) == [("a.txt", 1)]


def test_exclude_paths_take_globs_and_directory_prefixes_and_are_counted(tmp_path):
    files = {f"{d}/a.txt": f"{FAKE}\n".encode() for d in ("vendor", "keep", "docs")}
    files["keep/b.fixture"] = f"{FAKE}\n".encode()
    repo = _repo(tmp_path, files)
    report = tss.scan_tracked_secret_shapes(repo, shapes=ONE, exclude_paths=["vendor/", "docs", "*.fixture"])
    assert _at(report.findings) == [("keep/a.txt", 1)] and report.skipped_excluded == 3
    assert tss.scan_tracked_secret_shapes(repo, shapes=ONE, exclude_paths=["vend"]).skipped_excluded == 0  # a prefix is a directory


def test_shapes_come_from_the_pyproject_table_and_table_form_works(tmp_path):
    cfg = f'[tool.py_ci_shared.secret_shapes]\nplain = "{PREFIX}[0-9a-f]{{20,}}"\nrich = {{ pattern = "{PREFIX}int_[0-9a-f]+", min_length = 5 }}\n'
    repo = _repo(tmp_path, {"pyproject.toml": cfg.encode(), "a.txt": f"{FAKE}\n".encode()})
    assert [f.message.split()[0] for f in tss.scan_tracked_secret_shapes(repo).findings] == ["rich"]  # FAKE has "int_" before the hex, so plain misses
    explicit = tmp_path / "other.toml"
    explicit.write_text(cfg)
    assert [f.message.split()[0] for f in tss.scan_tracked_secret_shapes(repo, config_path=explicit).findings] == ["rich"]


def test_the_builtin_set_is_empty_so_no_shapes_is_a_config_error_not_a_pass(tmp_path):
    assert tss.BUILTIN_SHAPES == {}
    repo = _repo(tmp_path, {"a.txt": f"{FAKE}\n".encode()})
    with pytest.raises(ConfigError, match="no secret shapes"):
        tss.find_tracked_secret_shapes(repo, shapes={})
    with pytest.raises(ConfigError, match="cannot read"):
        tss.scan_tracked_secret_shapes(repo)  # no pyproject.toml tracked or present
    (repo / "pyproject.toml").write_text("[tool.other]\nx = 1\n")
    with pytest.raises(ConfigError, match="secret_shapes"):
        tss.scan_tracked_secret_shapes(repo)
    (repo / "pyproject.toml").write_text("[tool.py_ci_shared.secret_shapes\n")
    with pytest.raises(ConfigError, match="not valid TOML"):
        tss.scan_tracked_secret_shapes(repo)


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ("([", "does not compile"),
        ("a*", "empty string"),
        ({"pattern": "x", "min_len": 3}, "unknown key"),
        ({"pattern": "x", "min_length": -1}, "non-negative"),
        ({"pattern": "x", "min_length": True}, "non-negative"),
        ({"min_length": 3}, "'pattern' string"),
        (7, "'pattern' string"),
        ("", "'pattern' string"),
    ],
)
def test_a_bad_shape_is_a_config_error_naming_it(tmp_path, spec, message):
    repo = _repo(tmp_path, {"a.txt": b"x\n"})
    with pytest.raises(ConfigError, match=message) as exc:
        tss.find_tracked_secret_shapes(repo, shapes={"mine": spec})
    assert "'mine'" in str(exc.value)


def test_an_empty_marker_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="allow_marker"):
        tss.find_tracked_secret_shapes(_repo(tmp_path, {"a.txt": b"x\n"}), shapes=ONE, allow_marker="")


def test_the_floor_and_non_git_and_missing_roots_are_errors(tmp_path):
    with pytest.raises(EmptyScanError, match="at least 1"):
        tss.find_tracked_secret_shapes(_repo(tmp_path / "e", {}), shapes=ONE)
    only_binary = _repo(tmp_path / "b", {"x.bin": b"\x00\x01"})
    with pytest.raises(EmptyScanError, match="1 binary"):
        tss.find_tracked_secret_shapes(only_binary, shapes=ONE)
    two = _repo(tmp_path / "t", {"a.txt": b"x\n", "b.txt": b"y\n"})
    assert tss.find_tracked_secret_shapes(two, shapes=ONE, min_files=2) == []
    with pytest.raises(EmptyScanError):
        tss.find_tracked_secret_shapes(two, shapes=ONE, min_files=3)
    (tmp_path / "plain").mkdir()
    with pytest.raises(CorpusError):
        tss.find_tracked_secret_shapes(tmp_path / "plain", shapes=ONE)
    with pytest.raises(CorpusError):
        tss.find_tracked_secret_shapes(tmp_path / "missing", shapes=ONE)


def test_a_file_that_cannot_be_read_is_an_error_unless_allowed(tmp_path):
    repo = _repo(tmp_path, {"a.txt": b"x\n"})
    with pytest.raises(CorpusError, match=r"gone.txt"):
        tss.scan_tracked_secret_shapes(repo, shapes=ONE, files=["a.txt", "gone.txt"], min_files=0)
    report = tss.scan_tracked_secret_shapes(repo, shapes=ONE, files=["a.txt", "gone.txt"], min_files=0, allow_unparsed=True)
    assert report.unreadable == ["gone.txt"] and report.scanned == 1


def test_a_named_symlink_is_skipped_like_the_index_route_skips_it(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text(f"{FAKE}\n", encoding="utf-8")
    repo = _repo(tmp_path, {"a.txt": b"x\n"})
    try:
        (repo / "link.txt").symlink_to(outside)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"this host cannot create symlinks: {exc}")
    report = tss.scan_tracked_secret_shapes(repo, shapes=ONE, files=["a.txt", "link.txt"])
    assert (report.findings, report.unreadable, report.scanned, report.skipped_excluded) == ([], [], 1, 1)


def test_cli_files_mode_checks_only_the_named_files_and_exit_codes(tmp_path, capsys):
    repo = _repo(tmp_path, {"pyproject.toml": WIDE_CONFIG, "bad.py": f"{FAKE}\n".encode(), "good.py": b"x = 1\n"})
    assert tss.main(["--root", str(repo), "good.py"]) == 0
    assert tss.main(["--root", str(repo), "bad.py", "good.py"]) == 1
    out = capsys.readouterr().out
    assert out.count("bad.py:1") == 1 and "good.py" not in out
    assert tss.main(["--root", str(repo), "--exclude", "bad.py", "bad.py"]) == 0  # nothing left to scan is fine in files mode
    assert tss.main(["--root", str(repo), "--config", "missing.toml", "good.py"]) == 2
    assert "ConfigError" in capsys.readouterr().err


def test_cli_whole_index_mode_enforces_the_floor_and_a_clean_run_is_zero(tmp_path, capsys):
    repo = _repo(tmp_path, {"pyproject.toml": WIDE_CONFIG, "good.py": b"x = 1\n"})
    assert tss.main(["--root", str(repo)]) == 0
    assert tss.main(["--root", str(repo), "--min-files", "5"]) == 2
    assert "EmptyScanError" in capsys.readouterr().err


def test_the_incident_shape_matches_a_real_length_token_and_not_a_short_or_prefix_only_string(tmp_path):
    body = f"{PREFIX}\n{PREFIX}0f1e2d\n{PREFIX}{'0f' * 9}\n{HEX_ONLY}\n"
    repo = _repo(tmp_path, {"a.txt": body.encode()})
    assert _at(tss.find_tracked_secret_shapes(repo, shapes=ONE)) == [("a.txt", 4)]  # 18 hex digits is below the 20 floor


def test_the_gate_skips_with_a_reason_when_no_shape_table_or_pyproject_exists(tmp_path):
    # audit 37-F6: a repo with no secret-shape config has no subject for this gate, so it skips instead of erroring
    no_pyproject = _repo(tmp_path / "a", {"a.txt": b"x = 1\n"})
    with pytest.raises(pytest.skip.Exception, match="secret_shapes"):
        tss.assert_no_tracked_secret_shapes(no_pyproject)
    no_table = _repo(tmp_path / "b", {"a.txt": b"x = 1\n", "pyproject.toml": b"[tool.other]\nx = 1\n"})
    with pytest.raises(pytest.skip.Exception, match="secret_shapes"):
        tss.assert_no_tracked_secret_shapes(no_table)


def test_the_gate_still_fails_on_a_malformed_config_and_on_a_real_finding(tmp_path):
    broken = _repo(tmp_path / "a", {"a.txt": b"x = 1\n", "pyproject.toml": b"[tool.py_ci_shared\n"})
    with pytest.raises(ConfigError, match="not valid TOML"):
        tss.assert_no_tracked_secret_shapes(broken)
    seeded = _repo(tmp_path / "b", {"pyproject.toml": WIDE_CONFIG, "bad.py": f"{FAKE}\n".encode()})
    with pytest.raises(AssertionError, match="secret-shaped"):
        tss.assert_no_tracked_secret_shapes(seeded)


@pytest.mark.parametrize(
    ("pattern", "literal"),
    [
        ("sk-or-v1-[0-9a-f]{32,}", "sk-or-v1-"),
        ("[Bb]earer [A-Za-z0-9._~+/-]{32,}=*", "earer "),
        ("hf_[A-Za-z0-9]{34,}", "hf_"),
        ("oauth2v2_[0-9a-f]{20,}", "oauth2v2_"),
        (r"key\.[a-z]{3}", "key."),
        ("abcd?[0-9]", "abc"),  # the d is optional
        ("ab[0-9]", None),
        ("(int_)?abcd", None),
        ("abcd|efgh", None),
        ("a{2}bcd", "bcd"),
        (r"\d{3}xyz", "xyz"),
        (r"prefix\x41suffix", None),  # an escape that spells a character: its digits are no text
        (r"prefix\u0041suffix", None),
        (r"prefix\U00000041suffix", None),
        (r"prefix\101suffix", None),
        (r"abc\0def", None),
        (r"abc\ndef", "abc"),
    ],
)
def test_required_literal(pattern, literal):
    assert tss.required_literal(pattern) == literal


@pytest.mark.parametrize("dash", [r"\x2d", r"\u002d", r"\055"])
def test_a_shape_that_spells_a_character_as_an_escape_finds_the_committed_text(tmp_path, dash):
    # the prefilter took "2dkey" for text every match holds, so no blob was read and the committed value passed
    repo = _repo(tmp_path, {"a.py": f'x = "sk-key{"0f" * 10}"\n'.encode()})
    assert _at(tss.find_tracked_secret_shapes(repo, shapes={"seeded": f"sk{dash}key[0-9a-f]{{20}}"})) == [("a.py", 1)]


#: ``(a piece of a pattern, a text it matches)``: plain characters, every way to spell one by code, escapes, classes, groups and quantifiers.
_PIECES = [
    ("abc", "abc"),
    ("-", "-"),
    (r"\x41", "A"),
    (r"\u0042", "B"),
    (r"\U00000043", "C"),
    (r"\104", "D"),
    (r"\N{DIGIT SEVEN}", "7"),
    (r"\.", "."),
    (r"\n", "\n"),
    (r"\d", "5"),
    (r"\b", ""),
    ("[0-9a-f]", "e"),
    ("[]a]", "]"),
    ("[^]a]", "q"),
    (r"[\]x]", "]"),
    (".", "_"),
    ("(?:st)", "st"),
    ("(u|vw)", "vw"),
    ("y?", ""),
    ("z*", "zz"),
    ("k+", "kk"),
    ("m{2}", "mm"),
    ("n{0,3}", ""),
    ("o{,2}", ""),
    ("p{2,}?", "pp"),
    ("q{x}", "q{x}"),
]


def test_every_text_a_regex_matches_holds_its_required_literal():
    # ``re`` is the judge: a literal the prefilter asks git for has to be in every text the pattern matches, or the file is never read.
    wrong = []
    for parts in itertools.product(_PIECES, repeat=3):
        pattern, text = "".join(p for p, _ in parts), "".join(t for _, t in parts)
        match = re.search(pattern, text)
        if match is None:  # a word boundary the neighbours do not allow
            continue
        literal = tss.required_literal(pattern)
        if literal is not None and literal not in match.group():
            wrong.append((pattern, match.group(), literal))
    assert wrong == []


def test_the_prefilter_reads_only_the_blobs_that_can_match_and_counts_the_rest_like_a_full_read(tmp_path, monkeypatch):
    files = {f"clean{i}.py": f"x = {i}\n".encode() for i in range(20)}
    files["hit.py"] = f'TOKEN = "sk-or-v1-{"0f" * 20}"\n'.encode()
    files["near.py"] = b"# sk-or-v1- is the prefix of an OpenRouter key\n"
    files["blob.bin"] = b"\0\0 sk-or-v1-" + b"0f" * 20
    files["late_nul.bin"] = b"a" * 9000 + b"\0 sk-or-v1-" + b"0f" * 20 + b"\n"
    files["big.txt"] = (b"sk-or-v1-" + b"0f" * 20 + b"\n") * 400
    repo = _repo(tmp_path, files)
    shapes = {"or": "sk-or-v1-[0-9a-f]{32,}"}
    read: "list[int]" = []
    real = committed_line_endings._cat_blobs
    monkeypatch.setattr(committed_line_endings, "_cat_blobs", lambda root, shas: read.append(len(shas)) or real(root, shas))
    monkeypatch.setattr(committed_line_endings, "_BLOBS_AT_ONCE", 24)  # more blobs than are read without asking git grep
    monkeypatch.setenv("PY_CI_SHARED_NO_CACHE", "1")
    fast = tss.scan_tracked_secret_shapes(repo, shapes=shapes, max_bytes=10000, min_files=0)
    monkeypatch.setattr(tss, "_prefiltered_blobs", lambda *a, **k: None)
    full = tss.scan_tracked_secret_shapes(repo, shapes=shapes, max_bytes=10000, min_files=0)
    assert [(f.path, f.line, f.key) for f in fast.findings] == [(f.path, f.line, f.key) for f in full.findings]
    assert {f.path for f in fast.findings} == {"hit.py", "late_nul.bin"}
    assert fast.summary() == full.summary()
    assert (fast.skipped_binary, fast.skipped_large) == (1, 1)
    assert read[0] <= 3 and read[0] < max(read) / 4  # the NUL holders, then the candidates; the full read took every blob


@pytest.mark.parametrize("at_once", [5, 500])
def test_a_blob_without_a_literal_is_looked_at_once_and_a_new_secret_is_still_found(at_once, tmp_path, monkeypatch):
    """The content of a blob never changes. Two ``git grep`` over the index took 204 of the 351 seconds of a repeated run on a slow disk."""
    monkeypatch.delenv("PY_CI_SHARED_NO_CACHE", raising=False)
    monkeypatch.setattr(committed_line_endings, "user_cache_dir", lambda *parts, **_: tmp_path / "cache")
    monkeypatch.setattr(committed_line_endings, "_BLOBS_AT_ONCE", at_once)
    (tmp_path / "cache").mkdir()
    (tmp_path / "repo").mkdir()
    files = {f"clean{i}.py": f"x = {i}\n".encode() for i in range(20)}
    secret = f'TOKEN = "sk-or-v1-{"0f" * 20}"\n'.encode()
    files.update({"hit.py": secret, "blob.bin": b"\0\0" + secret, "big.txt": secret * 400, "wide.txt": secret.decode().encode("utf-16")})
    repo = _repo(tmp_path / "repo", files)
    shapes = {"or": "sk-or-v1-[0-9a-f]{32,}"}
    looked: "list[object]" = []
    real, grep = tss._each_blob, tss._grep_blobs
    monkeypatch.setattr(tss, "_each_blob", lambda root, blobs: looked.append(sorted(blobs)) or real(root, blobs))
    monkeypatch.setattr(tss, "_grep_blobs", lambda root, *args: looked.append("grep") or grep(root, *args))

    def scan(**kwargs):
        looked.clear()
        report = tss.scan_tracked_secret_shapes(repo, max_bytes=10000, **{"shapes": shapes, **kwargs})
        return sorted({f.path for f in report.findings}), report.summary()

    first = scan()
    assert first[0] == ["hit.py", "wide.txt"] and ("grep" in looked) == (at_once == 5)
    assert scan() == first and "grep" not in looked and {name for names in looked for name in names} == {"hit.py", "wide.txt"}
    (repo / "clean3.py").write_bytes(secret)
    subprocess.run(["git", "-C", str(repo), "add", "clean3.py"], check=True)
    assert scan()[0] == ["clean3.py", "hit.py", "wide.txt"] and "grep" not in looked
    assert scan(shapes={"other": "x = [0-9]"})[0] != [] and len(looked) > 1  # another shape has its own memory
    monkeypatch.setenv("PY_CI_SHARED_NO_CACHE", "1")
    remembered = scan()
    monkeypatch.setattr(tss, "_prefiltered_blobs", lambda *a, **k: None)
    assert scan() == remembered


def test_a_full_read_holds_one_batch_of_blobs_at_a_time(tmp_path, monkeypatch):
    """When git cannot prefilter, every blob is read: the whole index at once took 180 MB on a large repository."""
    files = {f"f{i}.py": f"x = {i}\n".encode() for i in range(9)}
    files["f7.py"] = files["copy.py"] = f'TOKEN = "sk-or-v1-{"0f" * 20}"\n'.encode()
    repo = _repo(tmp_path, files)
    asked: "list[int]" = []
    real = committed_line_endings._cat_blobs
    monkeypatch.setattr(committed_line_endings, "_cat_blobs", lambda root, shas: asked.append(len(shas)) or real(root, shas))
    monkeypatch.setattr(committed_line_endings, "_BLOBS_AT_ONCE", 4)
    monkeypatch.setattr(tss, "_prefiltered_blobs", lambda *a, **k: None)
    report = tss.scan_tracked_secret_shapes(repo, shapes={"or": "sk-or-v1-[0-9a-f]{32,}"})
    assert [f.path for f in report.findings] == ["copy.py", "f7.py"]
    assert report.scanned == 10 and not report.unreadable
    assert asked == [4, 4, 2]
    assert [e.path for e in committed_line_endings.index_endings(repo)] == sorted(files)


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_a_secret_in_a_wide_encoding_is_reported_and_is_not_counted_as_binary(encoding, tmp_path):
    repo = _repo(tmp_path, {"out.log": f"x = 1\n{FAKE}\n".encode(encoding)})
    for files in (None, ["out.log"]):
        report = tss.scan_tracked_secret_shapes(repo, shapes=ONE, files=files)
        assert (_at(report.findings), report.skipped_binary, report.scanned) == ([("out.log", 2)], 0, 1)
