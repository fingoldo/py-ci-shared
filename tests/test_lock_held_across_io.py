"""Unit tests for lock_held_across_io: a blocking call inside a with-block on a lock."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from py_ci_shared.lock_held_across_io import assert_no_lock_held_across_io, find_lock_held_across_io


def _lines(tmp_path: Path, body: str) -> list[str]:
    p = tmp_path / "mod.py"
    p.write_text(textwrap.dedent(body), encoding="utf-8")
    return [f.message for f in find_lock_held_across_io([p], min_files=1)]


@pytest.mark.parametrize(
    "call",
    [
        "self._db.connect(host)",
        "connect_pool(host)",
        "self.getconn()",
        "urllib.request.urlopen(url)",
        "requests.get(url)",
        "httpx.post(url)",
        "socket.create_connection((host, 80))",
        "subprocess.run(cmd)",
        "time.sleep(1)",
        "open(path, 'w').write(text)",
        "open(path, mode='ab')",
    ],
)
def test_blocking_call_under_a_named_lock_is_found(tmp_path, call):
    body = f"""
        import time, socket, subprocess, requests, httpx, urllib.request

        class Pool:
            def acquire(self, host, url, path, text, cmd):
                with self._pool_lock:
                    {call}
    """
    assert len(_lines(tmp_path, body)) == 1


def test_module_bound_lock_and_inline_constructor_count_as_locks(tmp_path):
    body = """
        import threading

        _gate = threading.Lock()

        def fetch(conn, host):
            with _gate:
                conn.connect(host)

        def fetch_inline(conn, host):
            with threading.RLock():
                conn.connect(host)
    """
    assert len(_lines(tmp_path, body)) == 2


def test_connect_outside_the_lock_is_not_a_finding(tmp_path):
    body = """
        class Pool:
            def acquire(self, host):
                conn = self._db.connect(host)
                with self._pool_lock:
                    self._conns[host] = conn
                return conn
    """
    assert _lines(tmp_path, body) == []


def test_read_open_and_non_lock_with_are_not_findings(tmp_path):
    body = """
        def load(path, session):
            with open(path) as fh:
                data = fh.read()
            with session.connect():
                pass
            return data
    """
    assert _lines(tmp_path, body) == []


def test_nested_function_inside_the_lock_is_not_executed_there(tmp_path):
    body = """
        class Pool:
            def register(self, host):
                with self._pool_lock:
                    def later():
                        return self._db.connect(host)
                    self._deferred.append(later)
    """
    assert _lines(tmp_path, body) == []


def test_nested_locks_report_the_call_once(tmp_path):
    body = """
        class Pool:
            def acquire(self, host):
                with self._outer_lock:
                    with self._inner_lock:
                        self._db.connect(host)
    """
    assert len(_lines(tmp_path, body)) == 1


def test_assert_raises_on_a_finding_and_passes_when_clean(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("class P:\n    def a(self):\n        with self._lock:\n            self.db.connect()\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="lock-held-across-io"):
        assert_no_lock_held_across_io([bad])
    good = tmp_path / "good.py"
    good.write_text("class P:\n    def a(self):\n        self.db.connect()\n", encoding="utf-8")
    assert_no_lock_held_across_io([good])


_LOCKED_WRITE = """
import threading
_lock = threading.Lock()


def append(path, data):
    with _lock:
        with open(path, "ab") as handle:{marker}
            handle.write(data)
"""


def test_a_reviewed_marker_with_a_reason_suppresses_the_finding(tmp_path):
    assert _lines(tmp_path, _LOCKED_WRITE.format(marker="  # lock-io-ok: cross-process append; a torn line otherwise")) == []


def test_a_marker_without_a_reason_does_not_suppress_the_finding(tmp_path):
    assert len(_lines(tmp_path, _LOCKED_WRITE.format(marker="  # lock-io-ok:"))) == 1


def test_a_marker_on_another_line_does_not_suppress_the_finding(tmp_path):
    body = _LOCKED_WRITE.format(marker="") + "\n# lock-io-ok: the wrong line, so the call is still reported\n"
    assert len(_lines(tmp_path, body)) == 1


@pytest.mark.parametrize(
    ("lock", "call"),
    [
        ("lock", 'cur.execute("select 1")'),
        ("lock", "self.conn.commit()"),
        ("lock", 'p.write_text("a")'),
        ("self._mutex", "time.sleep(1)"),
        ("self._Lock", "time.sleep(1)"),
    ],
)
def test_more_blocking_calls_and_lock_spellings_are_reported_once(tmp_path, lock, call):
    body = f"import time\n\n\ndef f(self, lock, cur, p):\n    with {lock}:\n        {call}\n"
    assert len(_lines(tmp_path, body)) == 1


def test_asyncio_sleep_under_an_async_lock_is_reported_and_a_clock_is_not_a_lock(tmp_path):
    body = "import asyncio\n\n\nasync def f(lock):\n    async with lock:\n        await asyncio.sleep(1)\n"
    assert len(_lines(tmp_path, body)) == 1
    body = "import time\n\n\ndef f(clock):\n    with clock:\n        time.sleep(1)\n"
    assert _lines(tmp_path, body) == []


@pytest.mark.parametrize(
    "lock, body",
    [
        ("FileLock(path)", "with open(path, 'a') as handle:\n            handle.write('row')"),
        ("claim_lock(cur, 42)", "cur.execute('select 1')"),
        ("try_claim_lock(conn, 'job')", "time.sleep(1)"),
        ("self._file_lock", "time.sleep(1)"),
    ],
)
def test_a_cross_process_lock_or_database_claim_is_not_a_thread_lock(tmp_path, lock, body):
    src = f"import time\nfrom filelock import FileLock\n\ndef f(self, path, cur, conn):\n    with {lock}:\n        {body}\n"
    (tmp_path / "m.py").write_text(src, encoding="utf-8")
    assert find_lock_held_across_io([tmp_path / "m.py"], use_git=False) == []


def test_a_thread_lock_still_holds_its_io_finding(tmp_path):
    src = "import time\nimport threading\n\nclass C:\n    def __init__(self):\n        self._state_lock = threading.Lock()\n\n    def f(self):\n        with self._state_lock:\n            time.sleep(1)\n"
    (tmp_path / "m.py").write_text(src, encoding="utf-8")
    assert [f.line for f in find_lock_held_across_io([tmp_path / "m.py"], use_git=False)] == [10]


def test_async_with_on_an_asyncio_semaphore_is_not_a_thread_lock(tmp_path):
    """Audit 41-T4: `async with` yields to the event loop, so an await under an asyncio primitive stalls no thread."""
    body = """
        import asyncio

        class Client:
            def __init__(self):
                self.semaphore = asyncio.Semaphore(4)

            async def call(self):
                async with self.semaphore:
                    await asyncio.sleep(0)
    """
    assert _lines(tmp_path, body) == []


@pytest.mark.parametrize(
    "body",
    [
        # 40-T13: an import alias of the blocking callable and of the lock constructor
        "from urllib.request import urlopen as uo\nimport threading\nlk = threading.Lock()\n\n\ndef f(url):\n    with lk:\n        uo(url)\n",
        "from threading import Lock as L2\nimport time\nlk = L2()\n\n\ndef f():\n    with lk:\n        time.sleep(1)\n",
        # a subscripted lock is a lock
        "import time\n\n\nclass C:\n    def f(self, k):\n        with self._locks[k]:\n            time.sleep(1)\n",
        # os.system and aiohttp are I/O
        "import os\n\n\nclass C:\n    def f(self):\n        with self._lock:\n            os.system('ls')\n",
        "import aiohttp\n\n\nasync def f(self, url):\n    async with self._lock:\n        await aiohttp.ClientSession().get(url)\n",
    ],
)
def test_aliased_subscripted_and_shell_or_aiohttp_io_under_a_lock_is_found(tmp_path, body):
    assert len(_lines(tmp_path, body)) == 1


def test_sync_with_on_a_thread_lock_still_flags_a_sleep(tmp_path):
    """The T4 exemption is for `async with` only: a sync `with` on a threading lock still stalls the other threads."""
    body = """
        import threading, time

        class Client:
            def __init__(self):
                self._lock = threading.Lock()

            def call(self):
                with self._lock:
                    time.sleep(1)
    """
    assert len(_lines(tmp_path, body)) == 1


def test_guard_helpers_are_found_without_a_walk_of_every_function(monkeypatch):
    """`module_lock_names` walked the subtree of every function to see whether it takes a lock; the with-statements are now collected once per tree, with the same names (a guard helper, a helper that calls under it, nested functions)."""
    import ast

    from py_ci_shared import lock_held_across_io as module
    from py_ci_shared._core import node_index

    source = (
        "import threading\n\n_state_lock = threading.Lock()\n\n\ndef guard():\n    with _state_lock:\n        return 1\n\n\ndef outer():\n    def inner():\n        with guard():\n            return 2\n    return inner\n\n\n"
        "def plain(x):\n    return x\n\n\nclass K:\n    def m(self):\n        with self._lock:\n            return 3\n"
    )
    tree = ast.parse(source)

    def refuse(*args, **kwargs):
        raise AssertionError("walk of a function subtree")

    assert not {"walk", "shared_walk"} & set(vars(module)), "the module walks trees again: refuse its walk here too"
    monkeypatch.setattr(node_index, "walk", refuse)
    assert module._module_lock_names(tree) == frozenset({"_state_lock", "guard", "outer", "inner", "m"})
