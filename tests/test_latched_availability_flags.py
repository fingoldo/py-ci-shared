"""The latched-availability-flag check must catch a memoised probe and leave per-call verdicts alone."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.latched_availability_flags import (
    assert_no_latched_availability_flags,
    find_latched_availability_flags,
)

NEWLINE = chr(10)


def _module(tmp_path: Path, lines, name: str = "m.py") -> Path:
    """Write one module and return the directory holding it."""
    (tmp_path / name).write_bytes((NEWLINE.join(lines) + NEWLINE).encode("utf-8"))
    return tmp_path


def _probe(declaration: str, handler: str = "except Exception as e:", assignment: str = "        _GPU_AVAILABLE = False"):
    """A memoised availability probe, parameterised on the parts that decide whether it latches."""
    return [
        declaration,
        "",
        "",
        "def is_gpu_available():",
        "    global _GPU_AVAILABLE",
        "    if _GPU_AVAILABLE is not None:",
        "        return _GPU_AVAILABLE",
        "    try:",
        "        import cupy",
        "        _GPU_AVAILABLE = True",
        "    " + handler,
        assignment,
        "    return _GPU_AVAILABLE",
    ]


def test_an_annotated_module_global_is_reported(tmp_path: Path):
    """The annotated form is what these flags actually use; missing it made an early draft report nothing."""
    root = _module(tmp_path, _probe("_GPU_AVAILABLE: bool | None = None"))
    found = find_latched_availability_flags([root])
    assert len(found) == 1, [str(f) for f in found]
    assert found[0].flag == "_GPU_AVAILABLE"
    assert found[0].function == "is_gpu_available"


def test_a_plain_module_global_is_reported(tmp_path: Path):
    """The unannotated declaration must be seen too."""
    root = _module(tmp_path, _probe("_GPU_AVAILABLE = None"))
    assert len(find_latched_availability_flags([root])) == 1


def test_a_bare_except_is_reported(tmp_path: Path):
    """`except:` is at least as broad as `except Exception:`."""
    root = _module(tmp_path, _probe("_GPU_AVAILABLE = None", handler="except:"))
    assert len(find_latched_availability_flags([root])) == 1


def test_a_tuple_handler_containing_exception_is_reported(tmp_path: Path):
    """Listing Exception alongside a narrow type is still broad."""
    root = _module(tmp_path, _probe("_GPU_AVAILABLE = None", handler="except (ValueError, Exception) as e:"))
    assert len(find_latched_availability_flags([root])) == 1


def test_a_narrow_handler_is_not_reported(tmp_path: Path):
    """ImportError is the one genuine absence, and caching it for the process is correct."""
    root = _module(tmp_path, _probe("_GPU_AVAILABLE = None", handler="except ImportError as e:"))
    assert find_latched_availability_flags([root]) == []


def test_a_local_verdict_is_not_reported(tmp_path: Path):
    """A per-call flag is harmless, and on a real repository this distinction removes most of the noise."""
    root = _module(
        tmp_path,
        [
            "def check():",
            "    ok = True",
            "    try:",
            "        import cupy",
            "    except Exception:",
            "        ok = False",
            "    return ok",
        ],
    )
    assert find_latched_availability_flags([root]) == []


def test_a_global_that_is_not_module_level_is_not_reported(tmp_path: Path):
    """`global` on a name never bound at module scope is not a memoised probe result."""
    root = _module(
        tmp_path,
        [
            "def check():",
            "    global _SOMETHING_AVAILABLE",
            "    try:",
            "        import cupy",
            "    except Exception:",
            "        _SOMETHING_AVAILABLE = False",
            "    return False",
        ],
    )
    assert find_latched_availability_flags([root]) == []


def test_a_name_that_does_not_read_as_a_verdict_is_not_reported(tmp_path: Path):
    """A log-once flag pinned in a handler is not an availability latch."""
    root = _module(
        tmp_path,
        [
            "_WARN_EMITTED = False",
            "",
            "",
            "def warn_once():",
            "    global _WARN_EMITTED",
            "    try:",
            "        import cupy",
            "    except Exception:",
            "        _WARN_EMITTED = True",
            "    return _WARN_EMITTED",
        ],
    )
    assert find_latched_availability_flags([root]) == []


def test_a_non_boolean_assignment_is_not_reported(tmp_path: Path):
    """Caching a value is a different question from pinning a yes/no verdict."""
    root = _module(
        tmp_path,
        [
            "_DEVICE_AVAILABLE = None",
            "",
            "",
            "def probe():",
            "    global _DEVICE_AVAILABLE",
            "    try:",
            "        import cupy",
            "    except Exception:",
            "        _DEVICE_AVAILABLE = 'unknown'",
            "    return _DEVICE_AVAILABLE",
        ],
    )
    assert find_latched_availability_flags([root]) == []


def test_the_assertion_names_the_flag_and_the_remedy(tmp_path: Path):
    """The message has to say what to do; the fix is not obvious from the symptom."""
    root = _module(tmp_path, _probe("_GPU_AVAILABLE: bool | None = None"))
    with pytest.raises(AssertionError) as exc:
        assert_no_latched_availability_flags([root])
    message = str(exc.value)
    assert "_GPU_AVAILABLE" in message
    assert "ImportError" in message


def test_an_allowed_flag_is_not_reported(tmp_path: Path):
    """A circuit breaker a caller re-arms is a deliberate latch, not a defect."""
    root = _module(tmp_path, _probe("_GPU_AVAILABLE: bool | None = None"))
    assert_no_latched_availability_flags([root], allow=["_GPU_AVAILABLE"])


def test_a_file_that_does_not_parse_is_skipped_rather_than_raising(tmp_path: Path):
    """A scanner that dies on one unparseable file takes the whole gate down with it."""
    _module(tmp_path, ["def f(:"], name="broken.py")
    _module(tmp_path, _probe("_GPU_AVAILABLE = None"), name="good.py")
    found = find_latched_availability_flags([tmp_path])
    assert [f.path.name for f in found] == ["good.py"]


def test_a_nested_probe_is_reported_once_under_its_own_function(tmp_path: Path):
    lines = [
        "_GPU_AVAILABLE = None",
        "",
        "",
        "def outer():",
        "    def inner():",
        "        global _GPU_AVAILABLE",
        "        try:",
        "            import cupy",
        "        except Exception:",
        "            _GPU_AVAILABLE = False",
        "    return inner",
    ]
    found = find_latched_availability_flags([_module(tmp_path, lines)])
    assert [(f.flag, f.function, f.lineno) for f in found] == [("_GPU_AVAILABLE", "outer.<locals>.inner", 10)]


def test_an_outer_global_does_not_reach_into_a_nested_function(tmp_path: Path):
    lines = [
        "_GPU_AVAILABLE = None",
        "",
        "",
        "def outer():",
        "    global _GPU_AVAILABLE",
        "    def inner():",
        "        try:",
        "            import cupy",
        "        except Exception:",
        "            _GPU_AVAILABLE = False",
        "    return inner",
    ]
    assert find_latched_availability_flags([_module(tmp_path, lines)]) == []


def test_except_star_is_a_broad_handler_too(tmp_path: Path):
    import sys

    if sys.version_info < (3, 11):
        pytest.skip("except* needs Python 3.11")
    found = find_latched_availability_flags([_module(tmp_path, _probe("_GPU_AVAILABLE = None", handler="except* Exception:"))])
    assert [f.flag for f in found] == ["_GPU_AVAILABLE"]


@pytest.mark.parametrize("handler", ["except builtins.Exception:", "except (ValueError, builtins.BaseException):", "except E:"])
def test_builtins_and_aliased_exception_are_broad(tmp_path: Path, handler: str):
    lines = ["import builtins", "from builtins import Exception as E", *_probe("_GPU_AVAILABLE = None", handler=handler)]
    assert [f.flag for f in find_latched_availability_flags([_module(tmp_path, lines)])] == ["_GPU_AVAILABLE"]


def test_a_narrow_attribute_handler_is_not_broad(tmp_path: Path):
    lines = ["import requests", *_probe("_GPU_AVAILABLE = None", handler="except requests.Timeout:")]
    assert find_latched_availability_flags([_module(tmp_path, lines)]) == []


def test_bom_unparsable_and_empty_corpora(tmp_path: Path):
    (tmp_path / "bom.py").write_bytes(b"\xef\xbb\xbf" + (NEWLINE.join(_probe("_GPU_AVAILABLE = None")) + NEWLINE).encode("utf-8"))
    assert [f.flag for f in find_latched_availability_flags([tmp_path])] == ["_GPU_AVAILABLE"]
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(AssertionError, match="parsed"):
        assert_no_latched_availability_flags([empty])
    _module(empty, ["def f(:"], name="broken.py")
    _module(empty, ["x = 1"], name="ok.py")
    with pytest.raises(AssertionError, match=r"broken.py"):
        assert_no_latched_availability_flags([empty])


@pytest.mark.parametrize("name", ["_HAVE_GPU", "_USE_NUMBA", "_CUDA_OK", "_GPU", "_NO_GPU", "_DISABLED", "_ENABLED"])
def test_common_capability_flag_names_are_latched_too(tmp_path, name):
    lines = [f"{name} = None", "", "", "def probe():", f"    global {name}", "    try:", "        import x", "    except Exception:", f"        {name} = False"]
    found = find_latched_availability_flags([_module(tmp_path, lines)])
    assert [(f.flag, f.lineno, f.function) for f in found] == [(name, 9, "probe")]


def test_an_unrelated_global_name_is_still_ignored(tmp_path):
    lines = ["_TOKEN = None", "", "", "def probe():", "    global _TOKEN", "    try:", "        import x", "    except Exception:", "        _TOKEN = False"]
    assert find_latched_availability_flags([_module(tmp_path, lines)]) == []


def test_a_cached_probe_returning_false_from_a_broad_except_is_a_latch(tmp_path):
    lines = [
        "import functools",
        "",
        "",
        "@functools.lru_cache(None)",
        "def has_gpu():",
        "    try:",
        "        import cupy",
        "        return True",
        "    except Exception:",
        "        return False",
    ]
    found = find_latched_availability_flags([_module(tmp_path, lines)])
    assert [(f.flag, f.lineno, f.function) for f in found] == [("return False", 10, "has_gpu")]


def test_an_uncached_probe_returning_false_is_fine(tmp_path):
    lines = ["def has_gpu():", "    try:", "        import cupy", "        return True", "    except Exception:", "        return False"]
    assert find_latched_availability_flags([_module(tmp_path, lines)]) == []


def test_a_file_without_an_except_keyword_is_not_judged_function_by_function(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both findings sit in an except handler: files that never spell the keyword are skipped before any function's own scope is collected."""
    from py_ci_shared import latched_availability_flags as module

    plain = _module(tmp_path, ["_READY = False", "", "def f():", "    global _READY", "    _READY = True"], "plain.py")
    seen: list[str] = []
    real = module._own_scope
    monkeypatch.setattr(module, "_own_scope", lambda function: seen.append(function.name) or real(function))
    assert module.find_latched_availability_flags([plain]) == []
    assert seen == []
