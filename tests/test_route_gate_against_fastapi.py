"""The real FastAPI router judges ``route_literal_after_catchall``: a route the gate calls dead gets no request, and a route it is silent about gets one.

Each case is one module with two routes. FastAPI runs its text, the gate reads the same text, and the router says which requests still reach the later route.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path
from typing import Any

import pytest

from py_ci_shared.route_literal_after_catchall import find_route_literal_after_catchall

fastapi = pytest.importorskip("fastapi")
from starlette.routing import Match

ONE_SEGMENT = ["search", "42", "4.5", "data.json", "x-1", "", "{a}", "{b:str}", "{n:int}", "{f:float}", "{a}.json", "x-{a}", "{p:path}"]
TWO_SEGMENTS = [f"{head}/{tail}" for head, tail in itertools.product(["search", "{a}", "{n:int}", "{a}.json"], ["42", "", "{c}", "{m:int}"])]
WORDS = ["search", "zz", "42", "7", "4.5", "data.json", "q.json", "x-1", "x-q", ""]
REQUESTS = [f"/files/{word}" for word in WORDS] + [f"/files/{head}/{tail}" for head, tail in itertools.product(WORDS, WORDS)]

GET = '@router.get("{path}")\ndef {name}(): ...\n'
SPELLINGS = {
    "decorator": GET,
    "path by keyword": '@router.get(path="{path}")\ndef {name}(): ...\n',
    "api_route": '@router.api_route("{path}", methods=["GET"])\ndef {name}(): ...\n',
    "add_api_route": 'def {name}(): ...\nrouter.add_api_route("{path}", {name}, methods=["GET"])\n',
    "add_route": 'def {name}(request): ...\nrouter.add_route("{path}", {name})\n',
    "called by hand": 'def {name}(): ...\nrouter.get("{path}")({name})\n',
    "a constant": 'PATH_{name} = "{path}"\n@router.get(PATH_{name})\ndef {name}(): ...\n',
    "an f-string": 'BASE_{name} = "/files"\n@router.get(f"{{BASE_{name}}}{tail}")\ndef {name}(): ...\n',
}
METHODS = ['["GET"]', '["POST"]', '["GET", "POST"]', "None"]


def _route(spelling: str, path: str, name: str) -> str:
    return spelling.format(path=path, name=name, tail=path[len("/files") :].replace("{", "{{").replace("}", "}}"))


def _module(earlier: str, later: str, first: str = GET, second: str = GET) -> str:
    return "router = APIRouter()\n\n\n" + _route(first, earlier, "one") + "\n\n" + _route(second, later, "two")


def _cases() -> "dict[str, str]":
    pairs = [*itertools.permutations(ONE_SEGMENT, 2), *itertools.permutations(TWO_SEGMENTS, 2), *itertools.product(ONE_SEGMENT, ["{a}/{c}"])]
    cases = {f"{a} then {b}": _module(f"/files/{a}", f"/files/{b}") for a, b in pairs}
    for (one, first), (two, second), later in itertools.product(SPELLINGS.items(), SPELLINGS.items(), ["search", "{c}/search"]):
        cases[f"{one} then {two}: {later}"] = _module("/files/{a}", f"/files/{later}", first, second)
    for one, two in itertools.product(METHODS, METHODS):
        spellings = [f'@router.api_route("{{path}}", methods={methods})\ndef {{name}}(): ...\n' for methods in (one, two)]
        cases[f"{one} then {two}"] = _module("/files/{a}", "/files/search", *spellings)
    return cases


def _answers(route: Any, method: str, path: str) -> bool:
    return bool(route.matches({"type": "http", "method": method, "path": path, "root_path": "", "headers": []})[0] == Match.FULL)


def _routes_of(code: str) -> "list[Any]":
    space: "dict[str, Any]" = {"APIRouter": fastapi.APIRouter}
    exec(compile(code, "case.py", "exec"), space)  # the text of a case above
    return list(space["router"].routes)


def _lost_method(earlier: Any, later: Any) -> bool:
    """Whether some method of the later route gets no request any more, although the route would answer it."""
    for method in sorted(later.methods - {"HEAD"}):
        wanted = [path for path in REQUESTS if _answers(later, method, path)]
        if wanted and all(_answers(earlier, method, path) for path in wanted):
            return True
    return False


def _outside_the_rule(earlier: Any, later: Any) -> bool:
    """The two exclusions of the docstring: a ``{name:path}`` route is not compared, and two routes of the same shape are duplicates."""
    paths = [re.sub(r"\{\w+(?::str)?\}", "{}", str(route.path)) for route in (earlier, later)]
    return ":path}" in "".join(paths) or paths[0] == paths[1]


def test_the_gate_and_the_router_agree_on_every_pair(tmp_path: Path) -> None:
    cases = _cases()
    for number, code in enumerate(cases.values()):
        (tmp_path / f"case_{number:04}.py").write_text(code, encoding="utf-8")
    reported = {finding.path for finding in find_route_literal_after_catchall(tmp_path, router_names=("router",), use_git=False)}
    wrong = []
    dead = 0
    for number, (name, code) in enumerate(cases.items()):
        earlier, later = _routes_of(code)
        expected = _lost_method(earlier, later) and not _outside_the_rule(earlier, later)
        dead += expected
        if expected is not (f"case_{number:04}.py" in reported):
            wrong.append(f"{name}: the router says the later route is {'dead' if expected else 'alive'}, the gate says the opposite")
    assert not wrong, "\n".join(wrong)
    assert 50 < dead < len(cases) - 50, "the table holds many dead and many living routes"
