"""thread_lifecycle: a non-daemon threading.Thread needs a join, a daemon flag, or a context-manager owner (pyutilz hardware monitor hung exit)."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError
from py_ci_shared.thread_lifecycle import (
    RULE,
    assert_thread_lifecycle,
    find_thread_lifecycle,
)

NL = chr(10)


def _write(root: Path, lines: list, rel: str = "mod.py") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(NL.join(lines) + NL, encoding="utf-8")


def _find(tmp_path: Path, lines: list, rel: str = "mod.py", **kwargs):
    _write(tmp_path, lines, rel)
    return find_thread_lifecycle(tmp_path, use_git=False, min_files=1, **kwargs)


def test_an_unjoined_non_daemon_thread_is_reported_at_its_call(tmp_path):
    found = _find(
        tmp_path,
        [
            "import threading",  # 1
            "",  # 2
            "def start_monitor(fn):",  # 3
            "    t = threading.Thread(target=fn)",  # 4
            "    t.start()",  # 5
        ],
    )
    assert [(f.path, f.line, f.rule) for f in found] == [("mod.py", 4, RULE)]


def test_a_daemon_keyword_is_clean(tmp_path):
    assert _find(tmp_path, ["import threading", "def f(fn):", "    threading.Thread(target=fn, daemon=True).start()"]) == []


def test_a_join_in_the_same_function_is_clean(tmp_path):
    assert (
        _find(
            tmp_path,
            [
                "import threading",
                "def f(fn):",
                "    t = threading.Thread(target=fn)",
                "    t.start()",
                "    t.join()",
            ],
        )
        == []
    )


def test_a_join_in_another_function_does_not_count_for_source(tmp_path):
    found = _find(
        tmp_path,
        [
            "import threading",
            "def start(fn):",
            "    t = threading.Thread(target=fn)",
            "    t.start()",
            "def stop(t):",
            "    t.join()",
        ],
    )
    assert [f.line for f in found] == [3]


def test_setting_daemon_true_on_the_object_is_clean(tmp_path):
    assert (
        _find(
            tmp_path,
            [
                "import threading",
                "def f(fn):",
                "    t = threading.Thread(target=fn)",
                "    t.daemon = True",
                "    t.start()",
            ],
        )
        == []
    )


def test_a_class_with_enter_and_exit_owns_its_thread(tmp_path):
    assert (
        _find(
            tmp_path,
            [
                "import threading",
                "class Monitor:",
                "    def __enter__(self):",
                "        self._t = threading.Thread(target=self.run)",
                "        self._t.start()",
                "        return self",
                "    def __exit__(self, *exc):",
                "        self._t.join()",
                "    def run(self):",
                "        pass",
            ],
        )
        == []
    )


def test_an_attribute_thread_joined_elsewhere_in_the_module_is_clean(tmp_path):
    assert (
        _find(
            tmp_path,
            [
                "import threading",
                "class Sampler:",
                "    def start(self, fn):",
                "        self._worker = threading.Thread(target=fn)",
                "        self._worker.start()",
                "    def stop(self):",
                "        self._worker.join()",
            ],
        )
        == []
    )


def test_a_test_module_joins_module_wide(tmp_path):
    lines = [
        "import threading",
        "def _start(fn):",
        "    t = threading.Thread(target=fn)",
        "    t.start()",
        "    return t",
        "def test_it(fn):",
        "    t = _start(fn)",
        "    t.join()",
    ]
    assert _find(tmp_path, lines, rel="test_mod.py", include_tests=True) == []
    # Default scope is source only: the test file is not scanned, so the floor refuses an empty scan.
    (tmp_path / "src_only").mkdir()
    _write(tmp_path / "src_only", lines, rel="test_mod.py")
    with pytest.raises(EmptyScanError):
        find_thread_lifecycle(tmp_path / "src_only", use_git=False, min_files=1)


def test_threads_built_in_a_list_and_joined_in_a_loop_are_clean(tmp_path):
    assert (
        _find(
            tmp_path,
            [
                "import threading",
                "def run(fn, n):",
                "    threads = [threading.Thread(target=fn) for _ in range(n)]",
                "    for th in threads:",
                "        th.start()",
                "    for th in threads:",
                "        th.join()",
            ],
        )
        == []
    )


def test_a_reasoned_marker_accepts_the_thread(tmp_path):
    assert (
        _find(
            tmp_path,
            [
                "import threading",
                "def f(fn):",
                "    # thread-ok: process-lifetime sampler, stopped by the interpreter on exit",
                "    threading.Thread(target=fn).start()",
            ],
        )
        == []
    )


def test_a_marker_without_a_reason_is_a_finding(tmp_path):
    found = _find(tmp_path, ["import threading", "def f(fn):", "    # thread-ok:", "    threading.Thread(target=fn).start()"])
    assert len(found) == 1 and "needs a reason" in found[0].message


def test_an_empty_tree_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        assert_thread_lifecycle(tmp_path, use_git=False)


#: Threads that somebody waits for, or that may die with the process.
ENDED = {
    "a list joined in a loop": """
import threading
def f(fn):
    ts = []
    ts.append(threading.Thread(target=fn))
    for x in ts: x.join()
""",
    "an annotated name": """
import threading
def f(fn):
    t: threading.Thread = threading.Thread(target=fn)
    t.start(); t.join()
""",
    "a list of the object": """
import threading
class P:
    def start(self, fn):
        self.ts.append(threading.Thread(target=fn))
    def stop(self):
        for t in self.ts: t.join()
""",
    "a local put into a list of the object": """
import threading
class P:
    def start(self, fn):
        t = threading.Thread(target=fn)
        t.start()
        self.ts.append(t)
    def stop(self):
        for w in self.ts: w.join()
""",
    "a dict of the object": """
import threading
class P:
    def start(self, fn):
        self.by[fn] = threading.Thread(target=fn)
    def stop(self):
        for n, w in self.by.items(): w.join()
""",
    "the values of a dict": """
import threading
def f(fns):
    by = {n: threading.Thread(target=n) for n in fns}
    for w in by.values(): w.join()
""",
    "joined in a comprehension": """
import threading
def f(fns):
    ts = [threading.Thread(target=n) for n in fns]
    [x.join() for x in ts]
""",
    "a list literal": """
import threading
def f(a, b):
    ts = [threading.Thread(target=a), threading.Thread(target=b)]
    for x in ts: x.join()
""",
    "popped and joined": """
import threading
def f(a):
    ts = [threading.Thread(target=a)]
    while ts: ts.pop().join()
""",
    "a global name": """
import threading
_w = None
def start(a):
    global _w
    _w = threading.Thread(target=a)
def stop():
    _w.join()
""",
    "a list of the module": """
import threading
_ALL = []
def start(a):
    _ALL.append(threading.Thread(target=a))
def stop():
    for t in _ALL: t.join()
""",
    "started in a nested function": """
import threading
def outer(a):
    ts = []
    def spawn():
        ts.append(threading.Thread(target=a))
    spawn()
    for t in ts: t.join()
""",
    "a cancelled timer": """
import threading
def f(a):
    t = threading.Timer(5, a)
    t.start()
    t.cancel()
""",
    "a daemon timer": """
import threading
def f(a):
    t = threading.Timer(5, a)
    t.daemon = True
    t.start()
""",
    "a subclass that asks for a daemon": """
import threading
class W(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
def f():
    W().start()
""",
    "a subclass that sets self.daemon": """
import threading
class W(threading.Thread):
    def __init__(self):
        super().__init__()
        self.daemon = True
def f():
    W().start()
""",
    "a subclass with a daemon attribute": """
from threading import Thread
class W(Thread):
    daemon = True
def f():
    W().start()
""",
    "a subclass joined by its own stop()": """
import threading
class W(threading.Thread):
    def stop(self):
        self.flag = True
        self.join()
def f():
    w = W()
    w.start()
    w.stop()
""",
    "a subclass of a daemon class": """
import threading
class V(threading.Thread):
    daemon = True
class W(V):
    pass
def f():
    W().start()
""",
    "a subclass used in a with block": """
import threading
class W(threading.Thread):
    def __enter__(self): return self
    def __exit__(self, *a): self.join()
def f():
    with W() as w: pass
""",
    "a conditional thread": """
import threading
def f(a, c):
    t = threading.Thread(target=a) if c else None
    if t: t.join()
""",
    "setDaemon": """
import threading
def f(a):
    t = threading.Thread(target=a)
    t.setDaemon(True)
    t.start()
""",
    "unpacked": """
import threading
def f(a, b):
    x, y = threading.Thread(target=a), threading.Thread(target=b)
    x.join(); y.join()
""",
    "a walrus": """
import threading
def f(a):
    (t := threading.Thread(target=a)).start()
    t.join()
""",
    "extend and reversed": """
import threading
class P:
    def go(self, fns):
        self.ts.extend(threading.Thread(target=n) for n in fns)
    def stop(self):
        for t in reversed(self.ts): t.join()
""",
}
ENDED["a daemon flag given by name"] = "import threading\ndef f(fn):\n    daemon = True\n    threading.Thread(target=fn, daemon=daemon).start()\n"
ENDED["a pool that joins in __exit__"] = """
import threading
class Pool:
    def __enter__(self):
        self._threads.append(threading.Thread(target=self.run))
        return self
    def __exit__(self, *exc):
        for thread in self._threads:
            thread.join()
"""

#: Threads that outlive the code that started them.
LEFT_RUNNING = {
    "a plain thread": """
import threading
def f(fn):
    t = threading.Thread(target=fn)
    t.start()
""",
    "a list that is only started": """
import threading
def f(fn):
    ts = []
    ts.append(threading.Thread(target=fn))
    for x in ts: x.start()
""",
    "another list is joined": """
import threading
def f(fn, others):
    ts = []
    ts.append(threading.Thread(target=fn))
    for x in others: x.join()
""",
    "a timer nobody cancels": """
import threading
threading.Timer(5, print).start()
""",
    "a timer imported by name": """
from threading import Timer
def f(a):
    t = Timer(5, a)
    t.start()
""",
    "a subclass": """
import threading
class W(threading.Thread):
    def run(self): pass
def f():
    W().start()
""",
    "a subclass of a subclass": """
import threading
class W(threading.Thread):
    def run(self): pass
class X(W): pass
def f():
    X().start()
""",
    "a thread has no cancel()": """
import threading
def f(a):
    t = threading.Thread(target=a)
    t.start()
    t.cancel()
""",
    "a class with start and stop and no join": """
import threading
class M:
    def start(self, fn):
        self._t = threading.Thread(target=fn)
        self._t.start()
    def stop(self):
        self._stop = True
""",
    "a join in an unrelated function": """
import threading
def start(fn):
    t = threading.Thread(target=fn)
    t.start()
def stop(t):
    t.join()
""",
    "an __enter__ without a join": """
import threading
class P:
    def __enter__(self):
        self._threads.append(threading.Thread(target=self.run))
        return self
""",
}


@pytest.mark.parametrize("code", ENDED.values(), ids=ENDED)
def test_a_thread_that_ends_with_its_owner_is_clean(tmp_path, code):
    assert _find(tmp_path, code.splitlines()) == []


@pytest.mark.parametrize("code", LEFT_RUNNING.values(), ids=LEFT_RUNNING)
def test_a_thread_that_nobody_waits_for_is_reported(tmp_path, code):
    assert [f.rule for f in _find(tmp_path, code.splitlines())] == [RULE]
