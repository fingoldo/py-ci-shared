"""Tests for py_ci_shared.signal_zero_probe."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.signal_zero_probe import RULE, assert_signal_zero_probe, find_signal_zero_probe

_PROBE = "def alive(pid):\n    os.kill(pid, 0)\n"


def _lines(tmp_path: Path, source: str) -> "list[int]":
    (tmp_path / "m.py").write_text(source, encoding="utf-8")
    return [f.line for f in find_signal_zero_probe(tmp_path, use_git=False)]


REPORTED = {
    "the plain probe": "import os\n" + _PROBE,
    "another import name": "from os import kill as ask\n\ndef alive(pid):\n    ask(pid, 0)\n",
    "by keyword": "import os\n\ndef alive(pid):\n    os.kill(pid=pid, signal=0)\n",
    "the number behind a name": "import os\nNO_SIGNAL = 0\n\ndef alive(pid):\n    os.kill(pid, NO_SIGNAL)\n",
    "a process object": "def alive(process):\n    process.send_signal(0)\n",
    "a fallback for a missing psutil": (
        "import os\n\ndef alive(pid):\n    try:\n        import psutil\n        return psutil.pid_exists(pid)\n    except ImportError:\n        pass\n    os.kill(pid, 0)\n"
    ),
    "only Windows gets there": "import os\n\ndef alive(pid):\n    if os.name == 'nt':\n        os.kill(pid, 0)\n",
    "the test is about something else": "import os\n\ndef alive(pid):\n    if pid > 0:\n        os.kill(pid, 0)\n",
    "Windows goes on": "import os\n\ndef alive(pid):\n    if os.name == 'nt':\n        pid = own(pid)\n    os.kill(pid, 0)\n",
    "another system leaves": "import os, sys\n\ndef alive(pid):\n    if sys.platform == 'darwin':\n        return None\n    os.kill(pid, 0)\n",
    "an or that Windows goes past": "import os\n\ndef alive(pid):\n    return os.name == 'posix' or pid and os.kill(pid, 0)\n",
    "a helper that Windows uses too": "import os\n\ndef _ask(pid):\n    os.kill(pid, 0)\n\ndef alive(pid):\n    return None if os.name == 'nt' else _ask(pid)\n\ndef dead(pid):\n    return not _ask(pid)\n",
    "a condition in a string": "import os, pytest\n\n@pytest.mark.skipif('sys.version_info < (3, 9)', reason='old')\ndef test_alive(pid):\n    os.kill(pid, 0)\n",
}

NOT_REPORTED = {
    "a real signal": "import os, signal\n\ndef stop(pid):\n    os.kill(pid, signal.SIGTERM)\n    os.kill(pid, 9)\n",
    "a number from elsewhere": "import os\n\ndef send(pid, number):\n    os.kill(pid, number)\n",
    "another kill": "def stop(job):\n    job.kill(1, 0)\n",
    "False is no signal number": "import os\n\ndef f(pid):\n    os.kill(pid, False)\n",
    "the POSIX arm": "import os\n\ndef alive(pid):\n    if os.name != 'nt':\n        os.kill(pid, 0)\n",
    "the else arm": "import os, sys\n\ndef alive(pid):\n    if sys.platform.startswith('win'):\n        return ask(pid)\n    else:\n        os.kill(pid, 0)\n",
    "an elif": "import os, sys\n\ndef alive(pid):\n    if sys.platform == 'win32':\n        return ask(pid)\n    elif pid > 0:\n        os.kill(pid, 0)\n",
    "Windows has left": "import os\n\ndef alive(pid):\n    if os.name == 'nt':\n        return ask(pid)\n    try:\n        os.kill(pid, 0)\n    except OSError:\n        return False\n",
    "all but POSIX has left": "import os\n\ndef alive(pid):\n    if os.name != 'posix':\n        raise NotImplementedError\n    os.kill(pid, 0)\n",
    "a short circuit": "import os\n\ndef alive(pid):\n    return os.name == 'posix' and os.kill(pid, 0)\n",
    "an or": "import os\n\ndef alive(pid):\n    return os.name == 'nt' or os.kill(pid, 0)\n",
    "a conditional expression": "import os\n\ndef alive(pid):\n    return ask(pid) if os.name == 'nt' else os.kill(pid, 0)\n",
    "a list of systems": "import os, sys\n\ndef alive(pid):\n    if sys.platform in ('linux', 'darwin'):\n        os.kill(pid, 0)\n",
    "platform.system": "import os, platform\n\ndef alive(pid):\n    if platform.system().lower() != 'windows':\n        os.kill(pid, 0)\n",
    "a name of the module": "import os\nPOSIX = os.name != 'nt'\n\ndef alive(pid):\n    if POSIX and pid:\n        os.kill(pid, 0)\n",
    "a name from elsewhere": "import os\nfrom .compat import IS_WINDOWS\n\ndef alive(pid):\n    if not IS_WINDOWS:\n        os.kill(pid, 0)\n",
    "a function that says it": "import os\nfrom .compat import is_posix\n\ndef alive(pid):\n    if is_posix():\n        os.kill(pid, 0)\n",
    "a feature that Windows lacks": "import os\n\ndef alive(pid):\n    if hasattr(os, 'fork'):\n        os.kill(pid, 0)\n",
    "an assert": "import os\n\ndef alive(pid):\n    assert os.name == 'posix'\n    os.kill(pid, 0)\n",
    "a skipped test": "import os, sys, pytest\n\n@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX')\ndef test_alive(pid):\n    os.kill(pid, 0)\n",
    "a skipped unittest": "import os, unittest\n\n@unittest.skipUnless(os.name == 'posix', 'POSIX')\nclass T(unittest.TestCase):\n    def test_alive(self):\n        os.kill(1, 0)\n",
    "a skipped module": "import os, pytest\npytestmark = [pytest.mark.slow, pytest.mark.skipif(os.name == 'nt', reason='POSIX')]\n\ndef test_alive(pid):\n    os.kill(pid, 0)\n",
    "a module that leaves": "import os, sys, pytest\nif sys.platform == 'win32':\n    pytest.skip('POSIX', allow_module_level=True)\n\n" + _PROBE,
    "a module that Windows cannot load": "import fcntl\nimport os\n\n" + _PROBE,
    "a definition for POSIX": "import os\nif os.name == 'nt':\n    def alive(pid):\n        return ask(pid)\nelse:\n    def alive(pid):\n        os.kill(pid, 0)\n",
    "a helper that only POSIX uses": "import os\n\ndef _ask(pid):\n    os.kill(pid, 0)\n\ndef alive(pid):\n    return other(pid) if os.name == 'nt' else _ask(pid)\n",
    "a marker": "import os\n\ndef alive(pid):\n    os.kill(pid, 0)  # signal-zero-ok: runs in the Linux image only\n",
}


@pytest.mark.parametrize("name", sorted(REPORTED))
def test_a_probe_that_windows_gets_to_is_reported(tmp_path, name):
    source = REPORTED[name]
    number = next(i for i, line in enumerate(source.splitlines(), 1) if ", 0)" in line or "=0)" in line or "(0)" in line or "NO_SIGNAL)" in line)
    assert _lines(tmp_path, source) == [number]


@pytest.mark.parametrize("name", sorted(NOT_REPORTED))
def test_a_probe_that_windows_does_not_get_to_is_not_reported(tmp_path, name):
    assert _lines(tmp_path, NOT_REPORTED[name]) == []


def test_two_helpers_that_call_each_other_come_to_an_end(tmp_path):
    assert _lines(tmp_path, "import os\n\ndef a(pid):\n    os.kill(pid, 0)\n    b(pid)\n\ndef b(pid):\n    a(pid)\n") == [4]


def test_the_message_says_what_to_ask_instead(tmp_path):
    (tmp_path / "m.py").write_bytes(b"\xef\xbb\xbfimport os\n\n" + _PROBE.encode())
    with pytest.raises(AssertionError) as failed:
        assert_signal_zero_probe(tmp_path, use_git=False)
    assert "m.py:4: [signal-zero-probe] signal 0 is a Ctrl+C on Windows" in str(failed.value) and "psutil.pid_exists(pid)" in str(failed.value)


def test_a_baseline_accepts_what_it_holds(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text("import os\n\n" + _PROBE, encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")
    with pytest.raises(BaseException, match=r"(?i)baseline"):
        assert_signal_zero_probe(tmp_path / "src", baseline_path=baseline, refresh=True, use_git=False)
    assert RULE in baseline.read_text(encoding="utf-8")


def test_a_file_that_cannot_be_parsed_and_an_empty_corpus_fail(tmp_path):
    with pytest.raises(EmptyScanError):
        find_signal_zero_probe(tmp_path, use_git=False)
    (tmp_path / "bad.py").write_text("def (:\n", encoding="utf-8")
    (tmp_path / "good.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(UnparsedFilesError, match=r"bad\.py"):
        find_signal_zero_probe(tmp_path, use_git=False)
    assert find_signal_zero_probe(tmp_path, use_git=False, allow_unparsed=True) == []


def test_excluded_directories_are_left_out(tmp_path):
    (tmp_path / "scratch").mkdir()
    (tmp_path / "scratch" / "m.py").write_text("import os\n\n" + _PROBE, encoding="utf-8")
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    assert len(find_signal_zero_probe(tmp_path, use_git=False)) == 1 and find_signal_zero_probe(tmp_path, exclude=("scratch",), use_git=False) == []
