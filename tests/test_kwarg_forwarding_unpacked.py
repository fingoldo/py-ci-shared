"""``kwarg_forwarding``: unpacking ``**kwargs`` does not pass a declared option on, and a helper in the middle can lose one."""

from __future__ import annotations

from pathlib import Path

from py_ci_shared.kwarg_forwarding import find_available_but_not_passed


def _names(tmp_path: Path, source: str) -> list[str]:
    module = tmp_path / "m.py"
    module.write_text(source, encoding="utf-8")
    return [f"{f.kind}:{f.scope}:{f.name}" for f in find_available_but_not_passed([module], tmp_path)]


BASE = "def build(x, engine='cpu', **kwargs):\n    return x\n"


def test_declared_option_is_lost_when_only_kwargs_are_passed_on(tmp_path: Path) -> None:
    source = BASE + "def make(x, engine='cpu', **kwargs):\n    return build(x, **kwargs)\n"
    assert _names(tmp_path, source) == ["available_not_passed:make:engine"]


def test_option_passed_by_name_or_put_into_kwargs_is_clean(tmp_path: Path) -> None:
    by_name = BASE + "def make(x, engine='cpu', **kwargs):\n    return build(x, engine=engine, **kwargs)\n"
    stored = BASE + "def make(x, engine='cpu', **kwargs):\n    kwargs['engine'] = engine\n    return build(x, **kwargs)\n"
    assert _names(tmp_path, by_name) == []
    assert _names(tmp_path, stored) == []


CHAIN = "def connect(url, max_retries=None):\n    return url\ndef reconnect(url):\n    return connect(url{})\n"


def test_option_lost_in_a_helper_without_it(tmp_path: Path) -> None:
    source = CHAIN.format("") + "def execute(url, max_retries=2):\n    return reconnect(url)\n"
    assert _names(tmp_path, source) == ["lost_through_helper:execute:max_retries"]


def test_helper_that_gives_the_option_is_clean(tmp_path: Path) -> None:
    source = CHAIN.format(", max_retries=3") + "def execute(url, max_retries=2):\n    return reconnect(url)\n"
    assert _names(tmp_path, source) == []


def test_a_key_stored_in_kwargs_does_not_hide_the_others(tmp_path: Path) -> None:
    source = BASE + "def make(x, engine='cpu', **kwargs):\n    kwargs['exclude'] = x\n    return build(x, **kwargs)\n"
    assert _names(tmp_path, source) == ["available_not_passed:make:engine"]


def test_the_call_past_the_helper_may_go_through_a_module(tmp_path: Path) -> None:
    (tmp_path / "conn.py").write_text("def connect(url, max_retries=None):\n    return url\n", encoding="utf-8")
    main = tmp_path / "run.py"
    main.write_text(
        "import facade\ndef reconnect(url):\n    return facade.connect(url)\ndef execute(url, max_retries=2):\n    return reconnect(url)\n", encoding="utf-8"
    )
    found = find_available_but_not_passed([tmp_path / "conn.py", main], tmp_path)
    assert [(f.kind, f.name) for f in found] == [("lost_through_helper", "max_retries")]
