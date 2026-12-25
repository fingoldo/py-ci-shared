"""Tests for py_ci_shared.predictable_tmp_path: the X-12 shape, its nearest correct form, and the scan's own failure modes."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.predictable_tmp_path import assert_predictable_tmp_path, find_predictable_tmp_path

BOM = b"\xef\xbb\xbf"

VIOLATION = "import os\nimport tempfile\n\n\ndef lock_path(name):\n    return os.path.join(tempfile.gettempdir(), name + '.lock')\n"
CLEAN = (
    "import os\nimport tempfile\n\n\ndef lock_path(name):\n"
    "    base = os.path.join(tempfile.gettempdir(), f'app-{os.getuid()}')\n    if os.lstat(base).st_uid != os.getuid():\n        raise PermissionError(base)\n    return os.path.join(base, name + '.lock')\n"
)


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


def test_reports_the_seeded_violation(tmp_path):
    root = _corpus(tmp_path, {"mod.py": VIOLATION.encode()})

    findings = find_predictable_tmp_path(root, use_git=False)

    assert [(f.path, f.line, f.rule) for f in findings] == [("mod.py", 6, "predictable-tmp-path")]


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    root = _corpus(tmp_path, {"mod.py": CLEAN.encode()})

    assert find_predictable_tmp_path(root, use_git=False) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    plain = _corpus(tmp_path / "plain", {"mod.py": VIOLATION.encode()})
    bom = _corpus(tmp_path / "bom", {"mod.py": BOM + VIOLATION.encode()})

    assert [(f.line, f.rule) for f in find_predictable_tmp_path(bom, use_git=False)] == [
        (f.line, f.rule) for f in find_predictable_tmp_path(plain, use_git=False)
    ]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    root = _corpus(tmp_path, {"mod.py": VIOLATION.encode(), "broken.py": b"def broken(:\n"})

    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        find_predictable_tmp_path(root, use_git=False)

    assert [f.path for f in find_predictable_tmp_path(root, allow_unparsed=True, use_git=False)] == ["mod.py"]


def test_an_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_predictable_tmp_path(tmp_path, use_git=False)


def test_suppression_marker_and_assert_both_behave(tmp_path):
    marked = VIOLATION.replace("name + '.lock')", "name + '.lock')  # tmp-path-ok: fixture only")
    root = _corpus(tmp_path, {"mod.py": marked.encode()})

    assert find_predictable_tmp_path(root, use_git=False) == []
    with pytest.raises(AssertionError, match="predictable-tmp-path"):
        assert_predictable_tmp_path(_corpus(tmp_path / "bad", {"mod.py": VIOLATION.encode()}), use_git=False)


def _tmp_lines(tmp_path, body):
    (tmp_path / "m.py").write_text(body, encoding="utf-8")
    return [f.line for f in find_predictable_tmp_path(tmp_path, use_git=False)]


def test_a_nested_path_build_is_one_finding(tmp_path):
    assert _tmp_lines(tmp_path, 'from pathlib import Path\nfrom tempfile import gettempdir\n\nlock = Path(gettempdir()) / "x.lock"\n') == [4]


@pytest.mark.parametrize(
    "body",
    [
        'import os\nimport tempfile\n\nt = tempfile.gettempdir()\nlock = os.path.join(t, "x.lock")\n',
        'import tempfile\n\nlock = f"{tempfile.gettempdir()}/x.lock"\n',
        'import tempfile\n\nlock = tempfile.gettempdir() + "/x.lock"\n',
        'import os\nimport tempfile\n\nlock = os.path.join(tempfile.tempdir, "x.lock")\n',
        'lock = "/tmp/x.lock"\n',
        'from pathlib import Path\n\nlock = Path("/tmp") / "x.lock"\n',
    ],
)
def test_other_spellings_of_the_shared_temp_directory_are_reported_once(tmp_path, body):
    assert len(_tmp_lines(tmp_path, body)) == 1


def test_a_getlogin_in_another_function_does_not_exempt_a_module_level_build(tmp_path):
    body = 'import os\nimport tempfile\n\nLOCK = os.path.join(tempfile.gettempdir(), "x.lock")\n\n\ndef user():\n    return os.getlogin()\n'
    assert _tmp_lines(tmp_path, body) == [4]


def test_an_unused_user_mention_does_not_exempt_a_shared_path(tmp_path):
    body = "import os, tempfile\ndef f():\n    uid = os.getuid()\n    return os.path.join(tempfile.gettempdir(), 'a.lock')\n"
    assert _tmp_lines(tmp_path, body) == [4]


def test_a_user_value_in_the_path_needs_an_owner_check(tmp_path):
    body = "import os, tempfile\ndef f():\n    uid = os.getuid()\n    return os.path.join(tempfile.gettempdir(), f'app-{uid}', 'a.lock')\n"
    assert _tmp_lines(tmp_path, body) == [4]
    checked = body.replace("    return", "    assert not os.path.islink('x')\n    return")
    assert _tmp_lines(tmp_path, checked) == []


def test_format_built_paths_and_mktemp_are_reported(tmp_path):
    body = "import tempfile\ndef f():\n    a = '{}/a.lock'.format(tempfile.gettempdir())\n    return tempfile.mktemp()\n"
    assert _tmp_lines(tmp_path, body) == [3, 4]


def test_tempfile_mktemp_is_reported_through_every_import_spelling(tmp_path):
    body = (
        "import tempfile\n"
        "import tempfile as tf\n"
        "from tempfile import mktemp\n"
        "from tempfile import mktemp as mk\n"
        "def f():\n"
        "    return tempfile.mktemp(), tf.mktemp(), mktemp(), mk(), pkg.tempfile.mktemp()\n"
    )
    (tmp_path / "m.py").write_text(body, encoding="utf-8")
    assert len(find_predictable_tmp_path(tmp_path, use_git=False)) == 5


def test_a_star_import_of_tempfile_makes_a_bare_mktemp_reported(tmp_path):
    assert _tmp_lines(tmp_path, "from tempfile import *\ndef f():\n    return mktemp()\n") == [3]


def test_pytest_tmp_path_factory_mktemp_is_not_reported(tmp_path):
    body = (
        "import pytest\n"
        "@pytest.fixture(scope='session')\n"
        "def d(tmp_path_factory):\n"
        "    return tmp_path_factory.mktemp('x')\n"
        "def g(factory: pytest.TempPathFactory):\n"
        "    return factory.mktemp('y')\n"
    )
    assert _tmp_lines(tmp_path, body) == []


def test_a_mktemp_that_is_not_from_tempfile_is_not_reported(tmp_path):
    body = "def mktemp():\n    return 1\ndef f(obj):\n    return mktemp(), obj.mktemp()\n"
    assert _tmp_lines(tmp_path, body) == []


def test_a_tmp_path_handed_to_a_mock_is_not_reported(tmp_path):
    src = (
        "import tempfile\n"
        "from pathlib import Path\n"
        "from unittest import mock\n\n\n"
        "def test_sends(tmp_path):\n"
        "    client = mock.Mock()\n"
        "    client.upload(Path(tempfile.gettempdir()) / 'report.csv')\n"
        "    client.upload.assert_called_once_with(Path(tempfile.gettempdir()) / 'report.csv')\n"
    )
    root = _corpus(tmp_path, {"test_mod.py": src.encode()})
    assert find_predictable_tmp_path(root, use_git=False) == []


SPELLINGS = {
    "gettempdir under another name": "from tempfile import gettempdir as g\nimport os\nLOCK = os.path.join(g(), 'x.lock')\n",
    "tempdir of a renamed module": "import tempfile as tf\nimport os\nLOCK = os.path.join(tf.tempdir, 'x.lock')\n",
    "a percent format": "from tempfile import gettempdir\nLOCK = '%s/x.lock' % gettempdir()\n",
    "a named percent format": "from tempfile import gettempdir\nLOCK = '%(d)s/x.lock' % {'d': gettempdir()}\n",
    "an annotated name": "import os, tempfile\nbase: str = tempfile.gettempdir()\nLOCK = os.path.join(base, 'x.lock')\n",
    "an unpacked name": "import os, tempfile\nbase, name = tempfile.gettempdir(), 'x.lock'\nLOCK = os.path.join(base, name)\n",
    "a literal in escapes": "LOCK = '\\x2ftmp/app.lock'\n",
    "a literal in two pieces": "LOCK = '/' 'tmp/app.lock'\n",
    "a literal in two pieces over two lines": "LOCK = ('/t'  # the directory\n        'mp/app.lock')\n",
    "a full-width letter": "import os, tempfile\nLOCK = os.path.join(tempfile.gettemp\uff44ir(), 'x.lock')\n",
}


@pytest.mark.parametrize("body", SPELLINGS.values(), ids=SPELLINGS)
def test_the_shared_directory_is_seen_in_every_spelling(tmp_path, body):
    found = find_predictable_tmp_path(_corpus(tmp_path, {"mod.py": body.encode("utf-8")}), use_git=False)
    assert [(f.path, f.rule) for f in found] == [("mod.py", "predictable-tmp-path")]


@pytest.mark.parametrize("message", ["'using %s' % gettempdir()", "'%s is full' % gettempdir()", "'%d files' % len(gettempdir())"])
def test_a_message_that_names_the_directory_is_no_path(tmp_path, message):
    body = f"from tempfile import gettempdir\nprint({message})\n"
    assert find_predictable_tmp_path(_corpus(tmp_path, {"mod.py": body.encode()}), use_git=False) == []


@pytest.mark.parametrize("note", ["    # mkdtemp would be better\n", '    """Not a mkdtemp directory."""\n'], ids=["comment", "docstring"])
def test_a_note_about_mkdtemp_is_no_mkdtemp(tmp_path, note):
    body = f"import os, tempfile\n\n\ndef lock(name):\n{note}    return os.path.join(tempfile.gettempdir(), name)\n"
    assert [f.line for f in find_predictable_tmp_path(_corpus(tmp_path, {"mod.py": body.encode()}), use_git=False)] == [6]
