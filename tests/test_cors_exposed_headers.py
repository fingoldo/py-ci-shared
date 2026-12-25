"""Tests for py_ci_shared.cors_exposed_headers."""

from __future__ import annotations

import pytest

from py_ci_shared.cors_exposed_headers import assert_cors_headers_are_exposed, find_unexposed_headers

SETS = """
RETRY = "Retry-After"

class Busy(HTTPException):
    def __init__(self):
        super().__init__(503, headers={RETRY: "5"})

def answer(response, request, client):
    response.headers["X-Request-Id"] = "1"
    response.headers["Vary"] = "Origin"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Access-Control-Max-Age"] = "1"
    request.headers["X-Mine"] = "1"
    client.get("https://a.example", headers={"X-Token": "1"})
    return JSONResponse({}, headers={names.RETRY: "1", "X-Reason": "a"})

async def raw(send):
    await send({"type": "http.response.start", "headers": [(b"x-raw", b"1"), (b"x-made", str(1).encode())], "pair": (b"a", 1)})
"""


def _package(tmp_path, cors):
    (tmp_path / "answers.py").write_text(SETS, encoding="utf-8")
    (tmp_path / "app.py").write_text(cors, encoding="utf-8")
    return tmp_path


def _names(found):
    return [f.message.split(" ")[0] for f in found]


def test_every_way_to_set_a_header(tmp_path):
    root = _package(tmp_path, 'app.add_middleware(CORSMiddleware, allow_origins=["https://a.example"])\n')
    assert sorted(_names(find_unexposed_headers(root, use_git=False))) == ["retry-after", "x-made", "x-raw", "x-reason", "x-request-id"]


@pytest.mark.parametrize(
    "cors",
    [
        'app.add_middleware(CORSMiddleware, expose_headers=["Retry-After", "X-Reason", "x-raw", "X-Made"])\n',
        'OPTIONS = {"expose_headers": ["Retry-After", "X-Reason", "x-raw", "X-Made"]}\nCORSMiddleware(app, **OPTIONS)\n',
    ],
)
def test_exposed_or_declined(tmp_path, cors):
    root = _package(tmp_path, cors)
    assert _names(find_unexposed_headers(root, use_git=False)) == ["x-request-id"]
    assert_cors_headers_are_exposed(root, declined={"X-Request-Id": "for the log of the server"}, use_git=False)
    with pytest.raises(pytest.fail.Exception, match="x-request-id"):
        assert_cors_headers_are_exposed(root, declined={"X-Request-Id": " "}, use_git=False)


def test_without_cors_or_with_a_star(tmp_path):
    assert find_unexposed_headers(_package(tmp_path, "x = 1\n"), use_git=False) == []
    assert find_unexposed_headers(_package(tmp_path, 'CORSMiddleware(app, expose_headers=["*"])\n'), use_git=False) == []
