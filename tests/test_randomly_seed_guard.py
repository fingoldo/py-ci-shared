"""pytest-randomly's per-test seed reaches past 2**32 and is passed raw to third-party reseeders; the guard bounds it."""

from __future__ import annotations

import pytest

pytest_randomly = pytest.importorskip("pytest_randomly")

from py_ci_shared import randomly_seed_guard


def test_a_seed_past_2_32_reaches_a_reseeder_in_range(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []
    monkeypatch.setattr(pytest_randomly, "entrypoint_reseeds", [seen.append])

    assert randomly_seed_guard.bound_randomly_reseeders()
    for reseed in pytest_randomly.entrypoint_reseeds:
        reseed(2**32 + 5)

    assert seen == [5]


def test_it_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Called from both the plugin and a conftest, it must not wrap twice."""
    seen: list[int] = []
    monkeypatch.setattr(pytest_randomly, "entrypoint_reseeds", [seen.append])

    randomly_seed_guard.bound_randomly_reseeders()
    randomly_seed_guard.bound_randomly_reseeders()

    assert len(pytest_randomly.entrypoint_reseeds) == 1
    pytest_randomly.entrypoint_reseeds[0](7)
    assert seen == [7]


def test_a_reseeder_decorated_with_functools_wraps_is_still_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """N-16: ``__wrapped__`` was the "already ours" marker, so any ``functools.wraps``-decorated reseeder got the raw seed."""
    import functools

    seen: list[int] = []

    def strict(seed: int) -> None:
        if not 0 <= seed < 2**32:
            raise ValueError("Seed must be between 0 and 2**32 - 1")
        seen.append(seed)

    @functools.wraps(strict)
    def decorated(seed: int) -> None:
        strict(seed)

    assert hasattr(decorated, "__wrapped__")
    monkeypatch.setattr(pytest_randomly, "entrypoint_reseeds", [decorated])

    randomly_seed_guard.bound_randomly_reseeders()
    pytest_randomly.entrypoint_reseeds[0](2**32 + 5)

    assert seen == [5]


def test_a_seed_in_range_is_passed_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []
    monkeypatch.setattr(pytest_randomly, "entrypoint_reseeds", [seen.append])

    randomly_seed_guard.bound_randomly_reseeders()
    pytest_randomly.entrypoint_reseeds[0](123)

    assert seen == [123]


def test_entry_points_are_read_the_same_way_on_every_python(monkeypatch):
    from py_ci_shared import randomly_seed_guard as guard

    class _Ep:
        name = "x"

    class _Selectable:
        def select(self, group):
            return [_Ep()] if group == "g" else []

    monkeypatch.setattr(guard, "entry_points", lambda: _Selectable())
    assert [e.name for e in guard._entry_points_in("g")] == ["x"]
    assert guard._entry_points_in("other") == []
    monkeypatch.setattr(guard, "entry_points", lambda: {"g": [_Ep()]})  # the 3.9 dict shape
    assert [e.name for e in guard._entry_points_in("g")] == ["x"]
    assert guard._entry_points_in("other") == []


def test_the_real_entry_point_api_is_called_without_error_on_this_interpreter():
    """No monkeypatch: the 3.9 self-CI leg runs this against the interpreter's own importlib.metadata."""
    from py_ci_shared import randomly_seed_guard as guard

    found = guard._entry_points_in("pytest11")
    assert any(ep.value.startswith("py_ci_shared") for ep in found), [ep.value for ep in found]


class _Manager:
    """The part of pytest's plugin manager the guard asks about."""

    def __init__(self, *, blocked: bool, registered: bool) -> None:
        self._blocked = blocked
        self._registered = registered

    def is_blocked(self, name: str) -> bool:
        return self._blocked

    def has_plugin(self, name: str) -> bool:
        return self._registered


class _Config:
    def __init__(self, manager: _Manager) -> None:
        self.pluginmanager = manager


@pytest.mark.parametrize("manager", [_Manager(blocked=True, registered=False), _Manager(blocked=False, registered=False)])
def test_nothing_is_loaded_when_randomly_is_not_running(monkeypatch: pytest.MonkeyPatch, manager: _Manager) -> None:
    """With ``-p no:randomly`` the reseeders are never used, and loading them imports thinc, torch and cupy (13 s): the guard must not load any."""

    def _forbidden(group: str):
        raise AssertionError(f"loaded the {group} entry points although pytest-randomly is not running")

    with monkeypatch.context() as patched:  # undone here: pytest-randomly reseeds before the fixtures are torn down, and None makes it load everything
        patched.setattr(pytest_randomly, "entrypoint_reseeds", None)
        patched.setattr(randomly_seed_guard, "_entry_points_in", _forbidden)
        assert randomly_seed_guard.bound_randomly_reseeders(_Config(manager)) is False
        assert pytest_randomly.entrypoint_reseeds is None


def test_reseeders_are_still_bounded_when_randomly_is_running(monkeypatch: pytest.MonkeyPatch) -> None:
    """The skip is only for a session without pytest-randomly; with it active the guard wraps the reseeders as before."""
    seen: list[int] = []
    monkeypatch.setattr(pytest_randomly, "entrypoint_reseeds", [seen.append])

    assert randomly_seed_guard.bound_randomly_reseeders(_Config(_Manager(blocked=False, registered=True)))
    pytest_randomly.entrypoint_reseeds[0](2**32 + 7)

    assert seen == [7]


class _HeavyEntryPoint:
    """A registered reseeder of a library that is expensive to import."""

    value = "some_heavy_library.util:fix_random_seed"

    def __init__(self) -> None:
        self.loads = 0
        self.seen: list[int] = []

    def load(self):
        self.loads += 1
        return self.seen.append


@pytest.mark.parametrize("in_use", ["some_heavy_library", "torch"])
def test_a_reseeder_is_loaded_only_once_a_library_it_seeds_is_in_use(monkeypatch: pytest.MonkeyPatch, in_use: str) -> None:
    """Loading thinc's reseeder put torch and cupy, 1.1 GB, into every test run of a repository that uses neither."""
    import sys

    entry_point = _HeavyEntryPoint()
    for name in ("some_heavy_library", *randomly_seed_guard._SEEDED_LIBRARIES):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(pytest_randomly, "entrypoint_reseeds", None)
    monkeypatch.setattr(randomly_seed_guard, "_entry_points_in", lambda group: [entry_point])

    assert randomly_seed_guard.bound_randomly_reseeders()
    (reseed,) = pytest_randomly.entrypoint_reseeds
    reseed(1)
    assert entry_point.loads == 0

    monkeypatch.setitem(sys.modules, in_use, pytest)
    reseed(2**32 + 3)
    reseed(4)
    assert entry_point.loads == 1
    assert entry_point.seen == [3, 4]


def test_a_stand_in_for_a_library_loads_no_reseeder(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that put a fake cupy into ``sys.modules`` made the reseeder import the real torch and cupy when it ended (20 s)."""
    import sys
    import types

    entry_point = _HeavyEntryPoint()
    for name in ("some_heavy_library", *randomly_seed_guard._SEEDED_LIBRARIES):
        monkeypatch.delitem(sys.modules, name, raising=False)
    reseed = randomly_seed_guard._loaded_when_needed(entry_point)
    with monkeypatch.context() as patched:  # undone before pytest-randomly reseeds at the end of this test
        patched.setitem(sys.modules, "cupy", types.ModuleType("cupy"))
        reseed(1)
        assert entry_point.loads == 0
        patched.setitem(sys.modules, "torch", pytest)  # the real one: loaded now, the reseeder would keep the stand-in of cupy
        reseed(1)
        assert entry_point.loads == 0
        patched.delitem(sys.modules, "cupy")
        reseed(1)
        assert entry_point.loads == 1
