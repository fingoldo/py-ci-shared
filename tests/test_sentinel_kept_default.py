"""A default that a broad handler binds and the function then stores is a failure kept as the answer."""

from __future__ import annotations


from py_ci_shared.code_audit.sentinel_cached_as_answer import scan_sentinel_cached_as_answer

SOURCE = """_cache = {}
_PROPS = None
_DEFAULT = "cl100k"


def keyed(model, lookup):
    try:
        encoding = lookup(model)
    except Exception:
        encoding = _DEFAULT
    _cache[model] = encoding
    return encoding


def latched(probe):
    global _PROPS
    try:
        props = probe()
    except Exception:
        props = {}
    _PROPS = props


def checked(probe):
    global _PROPS
    try:
        props = probe()
    except Exception:
        props = None
    if props is not None:
        _PROPS = props
    return props


def left_early(probe, known):
    global _PROPS
    try:
        props = probe()
    except Exception:
        props = {}
    if not props and known:
        return props
    _PROPS = props


def stored_in_the_try(model, lookup):
    try:
        encoding = lookup(model)
        _cache[model] = encoding
    except Exception:
        encoding = _DEFAULT
    return encoding


def local_only(model, lookup):
    result = {}
    try:
        encoding = lookup(model)
    except Exception:
        encoding = _DEFAULT
    result[model] = encoding
    return result


def narrow(model, lookup):
    try:
        encoding = lookup(model)
    except KeyError:
        encoding = _DEFAULT
    _cache[model] = encoding
"""


def test_only_the_stores_that_outlive_the_call_are_reported(tmp_path):
    (tmp_path / "mod.py").write_text(SOURCE, encoding="utf-8")
    assert [finding.line for finding in scan_sentinel_cached_as_answer(tmp_path)] == [11, 21]
