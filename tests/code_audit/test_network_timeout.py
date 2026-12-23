"""Scanner tests for network_timeout, split verbatim out of the former tests/test_code_audit.py."""

from __future__ import annotations

import importlib
import inspect
from pathlib import Path

import pytest

from py_ci_shared.code_audit import (
    scan_missing_network_timeout,
)
from py_ci_shared.code_audit.network_timeout import _STDLIB_OPENERS

from ._helpers import _write

# ---- missing_network_timeout -------------------------------------------


def test_missing_network_timeout_flags_bare_get(tmp_path: Path):
    _write(
        tmp_path,
        "bad.py",
        """
import requests

def f():
    return requests.get("http://example.com")
""",
    )
    findings = scan_missing_network_timeout(tmp_path)
    assert len(findings) == 1
    assert findings[0].check == "missing_network_timeout"


def test_missing_network_timeout_with_timeout_kwarg_is_clean(tmp_path: Path):
    _write(
        tmp_path,
        "ok.py",
        """
import requests

def f():
    return requests.get("http://example.com", timeout=5)
""",
    )
    findings = scan_missing_network_timeout(tmp_path)
    assert findings == []


# ---- F194: a directly imported urlopen ----------------------------------------------


def test_network_timeout_sees_a_directly_imported_urlopen(tmp_path: Path):
    _write(
        tmp_path,
        "a.py",
        """
from urllib.request import urlopen

def f(u):
    return urlopen(u).read()
""",
    )
    assert len(scan_missing_network_timeout(tmp_path)) == 1


def test_network_timeout_ignores_a_local_function_named_get(tmp_path: Path):
    _write(
        tmp_path,
        "a.py",
        """
def get(u):
    return u

def f(u):
    return get(u)
""",
    )
    assert scan_missing_network_timeout(tmp_path) == []


# ---- 40-T5: sessions, import aliases, timeout=None, per-function preconfigured set ----


def _flagged(tmp_path: Path, body: str) -> list:
    _write(tmp_path, "m.py", body)
    return scan_missing_network_timeout(tmp_path)


def test_40_t5_session_built_without_timeout_is_flagged(tmp_path: Path):
    assert len(_flagged(tmp_path, "import requests\ndef f(url):\n    s = requests.Session()\n    return s.get(url)\n")) == 1


def test_40_t5_self_session_built_in_init_is_flagged(tmp_path: Path):
    body = (
        "import requests\nclass C:\n    def __init__(self):\n        self.session = requests.Session()\n"
        "    def go(self, url):\n        return self.session.get(url)\n"
    )
    assert len(_flagged(tmp_path, body)) == 1


def test_40_t5_import_alias_is_resolved(tmp_path: Path):
    assert len(_flagged(tmp_path, "import requests as rq\ndef f(url):\n    return rq.get(url)\n")) == 1


def test_40_t5_direct_session_import_call_is_flagged(tmp_path: Path):
    assert len(_flagged(tmp_path, "from requests import Session\ndef f(url):\n    return Session().get(url)\n")) == 1


def test_40_t5_timeout_none_is_missing(tmp_path: Path):
    assert len(_flagged(tmp_path, "import requests\ndef f(url):\n    return requests.get(url, timeout=None)\n")) == 1


def test_40_t5_async_client_context_is_flagged(tmp_path: Path):
    body = "import httpx\nasync def f(url):\n    async with httpx.AsyncClient(timeout=None) as c:\n" "        return await c.get(url)\n"
    assert len(_flagged(tmp_path, body)) == 1


def test_40_t5_preconfigured_client_is_per_function(tmp_path: Path):
    body = (
        "import httpx\nimport requests\n"
        "def a(url):\n    c = httpx.Client(timeout=5)\n    return c.get(url)\n"
        "def b(url):\n    c = requests.Session()\n    return c.get(url)\n"
    )
    findings = _flagged(tmp_path, body)
    assert len(findings) == 1 and findings[0].line == 8, findings


def test_40_t5_preconfigured_session_is_not_flagged(tmp_path: Path):
    body = "import requests\ndef f(url):\n    s = requests.Session(timeout=5)\n    return s.get(url)\n"
    assert _flagged(tmp_path, body) == []


# ---- httpx has a default of its own, so only ``timeout=None`` waits forever ----


@pytest.mark.parametrize(
    "call",
    [
        "httpx.get(url)",
        "httpx.Client().get(url)",
        "httpx.post(url, timeout=30)",
        "httpx.Client(timeout=None).get(url, timeout=5)",
    ],
)
def test_an_httpx_call_with_its_default_or_a_timeout_is_clean(tmp_path: Path, call: str):
    assert _flagged(tmp_path, f"import httpx\ndef f(url):\n    return {call}\n") == []


@pytest.mark.parametrize(
    ("call", "label"),
    [
        ("httpx.get(url, timeout=None)", "httpx.get"),
        ("httpx.Client(timeout=None).get(url)", "httpx.Client(...).get"),
        ("httpx.Client().post(url, timeout=None)", "httpx.Client(...).post"),
        ("httpx.Client(timeout=5).post(url, timeout=None)", "httpx.Client(...).post"),
        ("httpx.get(url, timeout=NO_LIMIT)", "httpx.get"),
    ],
)
def test_an_httpx_call_that_switches_the_timeout_off_is_flagged(tmp_path: Path, call: str, label: str):
    findings = _flagged(tmp_path, f"import httpx\nNO_LIMIT = None\ndef f(url):\n    return {call}\n")
    assert [f.line for f in findings] == [4]
    assert findings[0].detail.startswith(f"`{label}(...)` has no `timeout=` other than None")


def test_a_bound_httpx_client_is_judged_by_its_constructor_and_the_call(tmp_path: Path):
    body = (
        "import httpx\n"
        "class C:\n    def __init__(self):\n        self.fast = httpx.Client()\n        self.slow = httpx.Client(timeout=None)\n"
        "    def a(self, url):\n        return self.fast.get(url)\n"
        "    def b(self, url):\n        return self.slow.get(url)\n"
        "    def c(self, url):\n        return self.fast.get(url, timeout=None)\n"
        "    def d(self, url):\n        return self.slow.get(url, timeout=9)\n"
    )
    assert [f.line for f in _flagged(tmp_path, body)] == [9, 11]


def test_none_for_an_object_that_is_no_client_is_not_judged(tmp_path: Path):
    """``make(timeout=5)`` may build anything with a ``get``; its ``timeout=None`` is not known to be a network wait."""
    assert _flagged(tmp_path, "def f(make, url):\n    box = make(timeout=5)\n    return box.get(url, timeout=None)\n") == []


# ---- the standard library: the signature of the running interpreter is the judge ----


def _resolve(dotted: str):
    module, name = dotted.rsplit(".", 1)
    return getattr(pytest.importorskip(module), name)


@pytest.mark.parametrize("dotted", sorted(_STDLIB_OPENERS))
def test_every_opener_of_the_standard_library_is_read_as_its_signature_says(tmp_path: Path, dotted: str):
    """One call per number of positional arguments: it is reported exactly when the signature leaves ``timeout`` unbound."""
    parameters = inspect.signature(_resolve(dotted)).parameters
    places = [p for p in parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    calls = {f"{dotted}({', '.join(['1'] * count)})": "timeout" in [p.name for p in places[:count]] for count in range(1, len(places) + 1)}
    calls.update({f"{dotted}(1, timeout=5)": True, f"{dotted}(1, timeout=None)": False, f"{dotted}(1, **options)": True, f"{dotted}(*address)": True})
    assert False in calls.values()
    lines = [f"import {dotted.rsplit('.', 1)[0]}", "options, address = {}, ()", *calls]
    reported = {f.line for f in _flagged(tmp_path, "\n".join(lines) + "\n")}
    assert reported == {number for number, limited in enumerate(calls.values(), 3) if not limited}


def test_the_table_names_everything_public_in_these_modules_that_takes_a_timeout():
    """A Python version whose module gains a function or class with a ``timeout`` needs a row for it."""
    found = set()
    for name in {dotted.rsplit(".", 1)[0] for dotted in _STDLIB_OPENERS} - {"telnetlib"}:
        module = importlib.import_module(name)
        for attr in module.__all__:
            obj = getattr(module, attr)
            if getattr(obj, "__module__", None) == name and callable(obj) and "timeout" in _parameters(obj):
                found.add(f"{name}.{attr}")
    assert "smtplib.SMTP" in found
    assert found - {"socket.setdefaulttimeout"} <= set(_STDLIB_OPENERS)


def _parameters(obj) -> "set[str]":
    """The parameter names of *obj*; none for a builtin without a signature."""
    try:
        return set(inspect.signature(obj).parameters)
    except (TypeError, ValueError):  # best-effort: there is no signature to read
        return set()


def test_a_directly_imported_opener_and_a_host_by_keyword_are_flagged(tmp_path: Path):
    body = "from smtplib import SMTP as Mail\nfrom socket import create_connection\nMail(host='h')\ncreate_connection(address=('h', 1))\n"
    assert [f.line for f in _flagged(tmp_path, body)] == [3, 4]


def test_a_class_without_a_host_opens_nothing_yet(tmp_path: Path):
    assert _flagged(tmp_path, "import ftplib, smtplib\nftplib.FTP()\nsmtplib.SMTP(local_hostname='me')\n") == []


@pytest.mark.parametrize(("default", "flagged"), [("20", 0), ("LIMIT", 0), ("None", 1), ("NO_LIMIT", 1)])
def test_a_socket_default_limits_the_standard_library_only(tmp_path: Path, default: str, flagged: int):
    head = f"import requests, smtplib, socket\nLIMIT = 5\nNO_LIMIT = None\nsocket.setdefaulttimeout({default})\n"
    assert len(_flagged(tmp_path, head + "smtplib.SMTP('h')\n")) == flagged
    assert len(_flagged(tmp_path, head + "requests.get('h')\n")) == 1  # requests passes None on to the socket, so the default does not apply
