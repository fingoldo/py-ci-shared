"""The response of ``urlopen`` holds a socket, so it is a handle like an opened file."""

from __future__ import annotations

from py_ci_shared.code_audit.resource_handle_safety import scan_resource_handle_safety

SOURCE = """import urllib.request


def leaked(url):
    response = urllib.request.urlopen(url)
    return response.read()


def wrapped(url, safe_urlopen):
    body = safe_urlopen(url).read()
    return body


def closed(url):
    with urllib.request.urlopen(url) as response:
        return response.read()
"""


def test_a_response_that_is_read_and_not_closed_is_reported_and_the_with_form_is_not(tmp_path):
    (tmp_path / "mod.py").write_text(SOURCE, encoding="utf-8")
    assert [finding.line for finding in scan_resource_handle_safety(tmp_path)] == [5, 10]
