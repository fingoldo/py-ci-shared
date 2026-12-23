"""route_literal_after_catchall: a literal route registered after a same-prefix parameter route is dead (Starlette matches in order)."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError
from py_ci_shared.route_literal_after_catchall import (
    RULE,
    assert_route_literal_after_catchall,
    find_route_literal_after_catchall,
)

NL = chr(10)


def _write(root: Path, lines: list, rel: str = "mod.py") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(NL.join(lines) + NL, encoding="utf-8")


def _find(tmp_path: Path, lines: list, router_names=("router",)):
    _write(tmp_path, lines)
    return find_route_literal_after_catchall(tmp_path, router_names=router_names, use_git=False)


INCIDENT = [
    "from fastapi import APIRouter",  # 1
    "router = APIRouter()",  # 2
    "",  # 3
    '@router.get("/words/{sense_id}")',  # 4
    "async def one(sense_id: str): ...",  # 5
    "",  # 6
    '@router.get("/words/search")',  # 7
    "async def search(): ...",  # 8
]


def test_the_literal_route_after_the_parameter_route_is_reported_at_its_decorator(tmp_path):
    found = _find(tmp_path, INCIDENT)
    assert [(f.path, f.line, f.rule) for f in found] == [("mod.py", 7, RULE)]
    assert "/words/search" in found[0].message and "/words/{sense_id}" in found[0].message


def test_the_reverse_order_is_clean(tmp_path):
    reversed_lines = INCIDENT[:3] + INCIDENT[6:8] + INCIDENT[3:5]
    assert _find(tmp_path, reversed_lines) == []


def test_a_path_converter_catch_all_is_not_a_same_segment_shadow(tmp_path):
    assert (
        _find(
            tmp_path,
            [
                "router = APIRouter()",
                '@router.get("/files/{path:path}")',
                "async def f(path: str): ...",
                '@router.get("/files/index")',
                "async def g(): ...",
            ],
        )
        == []
    )


def test_a_different_method_does_not_shadow(tmp_path):
    lines = list(INCIDENT)
    lines[6] = '@router.post("/words/search")'
    assert _find(tmp_path, lines) == []


def test_a_different_segment_count_does_not_shadow(tmp_path):
    assert (
        _find(
            tmp_path,
            [
                "router = APIRouter()",
                '@router.get("/words/{sense_id}")',
                "async def one(sense_id): ...",
                '@router.get("/words/search/deep")',
                "async def deep(): ...",
            ],
        )
        == []
    )


def test_another_router_object_is_not_checked_unless_named(tmp_path):
    lines = [line.replace("router.", "api.") for line in INCIDENT]
    assert _find(tmp_path, lines, router_names=("router",)) == []
    assert [f.line for f in _find(tmp_path, lines, router_names=("api",))] == [7]


def test_an_empty_router_names_is_a_usage_error(tmp_path):
    _write(tmp_path, INCIDENT)
    with pytest.raises(ValueError, match="router"):
        find_route_literal_after_catchall(tmp_path, router_names=(), use_git=False)


def test_a_reasoned_marker_accepts_the_literal_route(tmp_path):
    lines = list(INCIDENT)
    lines.insert(6, "# route-order-ok: /words/search is only reachable through the proxy, reviewed")
    assert _find(tmp_path, lines) == []


def test_a_marker_without_a_reason_is_a_finding(tmp_path):
    lines = list(INCIDENT)
    lines.insert(6, "# route-order-ok:")
    found = _find(tmp_path, lines)
    assert len(found) == 1 and "needs a reason" in found[0].message


def test_an_empty_tree_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        assert_route_literal_after_catchall(tmp_path, router_names=("router",), use_git=False)


def test_the_assert_raises_on_the_incident(tmp_path):
    _write(tmp_path, INCIDENT)
    with pytest.raises(AssertionError, match=r"mod\.py:7"):
        assert_route_literal_after_catchall(tmp_path, router_names=("router",), use_git=False)


def _mod(*registrations: str) -> list:
    """A module with two routers and *registrations*; a line that starts with ``@`` gets a handler below it."""
    out = ["from fastapi import APIRouter", "router = APIRouter()", "other = APIRouter()", "PREFIX = load()", 'WORDS = "/words"', "def handler(): ..."]
    for text in registrations:
        out += [*text.split("|"), *(["def endpoint(): ..."] if text.startswith("@") else [])]
    return out


SHADOWED = {
    "the path given by keyword": ['@router.get(path="/words/{i}")', '@router.get(path="/words/search")'],
    "api_route": ['@router.api_route("/words/{i}", methods=["GET"])', '@router.get("/words/search")'],
    "api_route without methods answers GET": ['@router.api_route("/words/{i}")', '@router.get("/words/search")'],
    "one method of several": ['@router.get("/words/{i}")', '@router.api_route("/words/search", methods=["POST", "GET"])'],
    "add_api_route": ['router.add_api_route("/words/{i}", handler, methods=["GET"])', 'router.add_api_route("/words/search", handler)'],
    "add_route with positional methods": ['router.add_route("/words/{i}", handler, ("POST",))', '@router.post("/words/search")'],
    "the decorator called by hand": ['router.get("/words/{i}")(handler)', 'router.get("/words/search")(handler)'],
    "websocket": ['@router.websocket("/live/{i}")', 'router.add_api_websocket_route("/live/all", handler)'],
    "head": ['@router.head("/words/{i}")', '@router.head("/words/search")'],
    "the str converter": ['@router.get("/words/{i:str}")', '@router.get("/words/search")'],
    "an int converter and a number": ['@router.get("/words/{i:int}")', '@router.get("/words/42")'],
    "a parameter with a suffix": ['@router.get("/words/{i}.json")', '@router.get("/words/all.json")'],
    "a typed parameter after the plain one": ['@router.get("/words/{i}")', '@router.get("/words/{n:int}")'],
    "the same typed parameter on both": ['@router.get("/w/{a:int}/{b}")', '@router.get("/w/{c:int}/search")'],
    "the same computed prefix": ['@router.get(f"/{PREFIX}/{{i}}")', '@router.get(f"/{PREFIX}/search")'],
    "a constant prefix": ['@router.get(f"{WORDS}/{{i}}")', '@router.get(WORDS + "/search")'],
    "an attribute": ['@app.router.get("/words/{i}")', '@app.router.get("/words/search")'],
    "a function that adds to the router above it": ['@router.get("/words/{i}")', 'def more():|    router.add_api_route("/words/search", handler)'],
}

ALIVE = {
    "another router": ['@other.get("/words/{i}")', '@router.get("/words/search")'],
    "another method through api_route": ['@router.api_route("/words/{i}", methods=["POST"])', '@router.get("/words/search")'],
    "methods nobody can read": ['@router.api_route("/words/{i}", methods=METHODS)', '@router.get("/words/search")'],
    "a websocket and a get": ['@router.websocket("/words/{i}")', '@router.get("/words/search")'],
    "an int converter and a word": ['@router.get("/words/{i:int}")', '@router.get("/words/search")'],
    "an unknown converter": ['@router.get("/words/{i:slug}")', '@router.get("/words/search")'],
    "a catch-all after the parameter": ['@router.get("/files/{name}")', '@router.get("/files/{path:path}")'],
    "a catch-all with a prefix before one": ['@router.get("/{x}/{p:path}")', '@router.get("/a/{p:path}")'],
    "a trailing slash": ['@router.get("/words/{i}/")', '@router.get("/words/search")'],
    "nothing after the slash": ['@router.get("/words/{i}")', '@router.get("/words/")'],
    "another suffix": ['@router.get("/words/{i}.json")', '@router.get("/words/all.csv")'],
    "a computed prefix and a literal one": ['@router.get(f"/{PREFIX}/{{i}}")', '@router.get("/words/search")'],
    "a computed last part": ['@router.get("/words/{i}")', '@router.get(f"/words/{PREFIX}")'],
    "the lower decorator is applied first": ['@router.get("/words/{i}")|@router.get("/words/search")'],
    "the name bound again in between": ['@router.get("/words/{i}")', "router = APIRouter()", '@router.get("/words/search")'],
    "a local router of the same name": ['@router.get("/words/{i}")', 'def make():|    router = APIRouter()|    router.add_api_route("/words/search", handler)'],
    "a router handed in": ['@router.get("/words/{i}")', 'def fill(router):|    router.add_api_route("/words/search", handler)'],
    "two functions with their own routers": [
        'def one():|    router = APIRouter()|    @router.get("/words/{i}")|    def a(): ...',
        'def two():|    router = APIRouter()|    @router.get("/words/search")|    def b(): ...',
    ],
    "two functions whose order nobody knows": [
        'def one():|    router.add_api_route("/words/{i}", handler)',
        'def two():|    router.add_api_route("/words/search", handler)',
    ],
}


@pytest.mark.parametrize("registrations", SHADOWED.values(), ids=SHADOWED)
def test_a_shadowed_route_is_reported_in_every_spelling(tmp_path, registrations):
    assert len(_find(tmp_path, _mod(*registrations))) == 1


@pytest.mark.parametrize("registrations", ALIVE.values(), ids=ALIVE)
def test_a_route_that_still_answers_is_not_reported(tmp_path, registrations):
    assert _find(tmp_path, _mod(*registrations)) == []


def test_two_routers_are_compared_each_with_itself(tmp_path):
    lines = _mod('@other.get("/words/{i}")', '@router.get("/words/search")')
    assert _find(tmp_path, lines, router_names=("router", "other")) == []


def test_the_message_names_the_method_that_is_lost_and_the_source_of_a_computed_part(tmp_path):
    found = _find(tmp_path, _mod('@router.get(f"/{PREFIX}/{{i}}")', '@router.api_route(f"/{PREFIX}/search", methods=["POST", "GET"])'))
    assert found[0].message.startswith("`GET /<PREFIX>/search` is registered after `/<PREFIX>/{i}`, which answers it first; move the literal above")
