"""The timeout rules describe other libraries, so those libraries are the judge: what each signature says about ``timeout`` and its default."""

from __future__ import annotations

import ftplib
import http.client
import imaplib
import importlib
import inspect
import poplib
import smtplib
import socket

import pytest

from py_ci_shared.code_audit import network_timeout
from py_ci_shared.required_call_kwargs import ASYNCPG

#: Defaults that limit nothing: ``None``, or the socket default, which is no limit unless a program sets one.
_UNBOUNDED = (None, socket._GLOBAL_DEFAULT_TIMEOUT)  # type: ignore[attr-defined]  # the marker the standard library uses; it has no public name


def _find(dotted: str) -> object:
    module, _, name = dotted.rpartition(".")
    return getattr(importlib.import_module(module), name)


def _timeout(function: object) -> "tuple[int, inspect.Parameter]":
    """``(position among the positional arguments of a call, the parameter)`` of ``timeout``."""
    parameters = list(inspect.signature(function).parameters.values())  # type: ignore[arg-type]
    index = next(i for i, p in enumerate(parameters) if p.name == "timeout")
    return index, parameters[index]


@pytest.mark.parametrize("dotted, position", sorted(network_timeout._STDLIB_OPENERS.items()))
def test_each_standard_library_opener_waits_without_limit_and_takes_the_timeout_where_the_gate_looks(dotted: str, position: int) -> None:
    try:
        opener = _find(dotted)
    except ImportError:
        pytest.skip(f"{dotted} is gone from this Python")
    index, parameter = _timeout(opener)
    assert any(parameter.default is value for value in _UNBOUNDED), f"{dotted} stops after {parameter.default!r}"
    # keyword-only since 3.12 in the SSL classes, which lost keyfile and certfile: a call that long raises TypeError there, so the position is for older ones
    if parameter.kind is not inspect.Parameter.KEYWORD_ONLY:
        assert index == position, f"{dotted} takes timeout as positional argument {index}"


@pytest.mark.parametrize("module", [ftplib, http.client, imaplib, poplib, smtplib], ids=lambda m: m.__name__)
def test_no_opener_of_these_modules_with_an_open_timeout_is_left_out(module: object) -> None:
    missing = []
    for name, member in vars(module).items():
        if name.startswith("_") or not inspect.isclass(member) or member.__module__ != module.__name__:  # type: ignore[attr-defined]
            continue
        try:
            _, parameter = _timeout(member)
        except (StopIteration, ValueError):
            continue
        if any(parameter.default is value for value in _UNBOUNDED) and f"{module.__name__}.{name}" not in network_timeout._STDLIB_OPENERS:  # type: ignore[attr-defined]
            missing.append(name)
    assert missing == []


def test_requests_waits_without_limit_and_httpx_does_not() -> None:
    requests, httpx = pytest.importorskip("requests"), pytest.importorskip("httpx")
    assert _timeout(requests.Session.request)[1].default is None
    assert not network_timeout._is_limited(None, "requests.get")
    for function in (httpx.get, httpx.request, httpx.Client, httpx.AsyncClient):
        assert _timeout(function)[1].default is not None
    assert network_timeout._is_limited(None, "httpx.get")


@pytest.mark.parametrize("rule", ASYNCPG, ids=lambda rule: rule["call"])
def test_each_asyncpg_rule_names_a_keyword_whose_default_the_gate_describes(rule: "dict[str, object]") -> None:
    pytest.importorskip("asyncpg")
    function = _find(str(rule["call"]))
    signature = inspect.signature(function)  # type: ignore[arg-type]
    for name in rule["any_of"]:  # type: ignore[attr-defined]
        parameter = signature.parameters.get(name)
        if parameter is None:  # create_pool passes what it does not name on to connect
            assert any(p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values())
            parameter = inspect.signature(_find("asyncpg.connect")).parameters[name]
        assert parameter.kind is not inspect.Parameter.POSITIONAL_ONLY
