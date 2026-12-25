"""Tests for py_ci_shared.cuda_fallback_logged."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.cuda_fallback_logged import RULE, RULE_QUIET, assert_cuda_fallback_logged, find_cuda_fallback_logged

HEAD = "import logging\nimport cupy as cp\nlogger = logging.getLogger(__name__)\n\n\n"


def _find(tmp_path: Path, body: str, **kw):
    (tmp_path / "m.py").write_text(HEAD + body, encoding="utf-8")
    return find_cuda_fallback_logged(tmp_path, use_git=False, **kw)


def test_device_error_handler_that_falls_back_silently_is_reported(tmp_path):
    found = _find(
        tmp_path, "def f(x):\n    try:\n        return _s_gpu(cp.asarray(x))\n    except cp.cuda.memory.OutOfMemoryError:\n        return _s_cpu(x)\n"
    )
    assert [(f.path, f.line, f.rule) for f in found] == [("m.py", 9, RULE)]
    assert "OutOfMemoryError" in found[0].message


def test_broad_and_bare_handlers_are_reported(tmp_path):
    body = "def f(x):\n    try:\n        cp.asarray(x)\n    except Exception:\n        pass\n    try:\n        cp.asarray(x)\n    except:\n        x = 1\n"
    assert [f.line for f in _find(tmp_path, body)] == [9, 13]


def test_a_computed_exception_type_is_reported(tmp_path):
    body = "def f(x):\n    try:\n        cp.asarray(x)\n    except tuple(ERRS):\n        pass\n"
    assert len(_find(tmp_path, body)) == 1


@pytest.mark.parametrize(
    "handler",
    [
        "logger.warning('oom %s', exc)",
        "log_throttle(logger, 'k', 30, 'oom')",
        "warnings.warn('oom')",
        "_log_fallback(exc)",
        "raise",
    ],
)
def test_logging_or_reraising_is_clean(tmp_path, handler):
    body = f"def f(x):\n    try:\n        cp.asarray(x)\n    except Exception as exc:\n        {handler}\n"
    assert _find(tmp_path, body) == []


def test_excluded_error_types_are_clean(tmp_path):
    body = "def f(x):\n    try:\n        cp.asarray(x)\n    except (ImportError, KeyError):\n        pass\n    except np.linalg.LinAlgError:\n        pass\n"
    assert _find(tmp_path, body) == []


def test_try_without_gpu_work_is_clean(tmp_path):
    assert _find(tmp_path, "def f(x):\n    try:\n        return int(x)\n    except Exception:\n        return 0\n") == []


def test_a_callee_named_gpu_makes_the_body_gpu_work(tmp_path):
    body = "def f(x):\n    try:\n        return score_gpu(x)\n    except Exception:\n        return 0\n"
    assert len(_find(tmp_path, body)) == 1


def test_marker_needs_a_reason(tmp_path):
    ok = "def f(x):\n    try:\n        cp.asarray(x)\n    except Exception:  # fallback-logged-ok: logged by the caller\n        pass\n"
    empty = ok.replace("logged by the caller", "")
    assert _find(tmp_path, ok) == []
    assert len(_find(tmp_path, empty)) == 1


def test_marker_inside_the_handler_body_suppresses(tmp_path):
    body = "def f(x):\n    try:\n        cp.asarray(x)\n    except Exception:\n        pass  # fallback-logged-ok: logged above\n"
    assert _find(tmp_path, body) == []


def test_narrowing_sibling_outer_and_earlier_log(tmp_path):
    sibling = "def f(x):\n    try:\n        cp.asarray(x)\n    except MemoryError as e:\n        logger.warning('%s', e)\n    except Exception:\n        pass\n"
    outer = "def f(x):\n    try:\n        try:\n            cp.asarray(x)\n        except Exception:\n            pass\n    except MemoryError as e:\n        logger.warning('%s', e)\n"
    earlier = "def f(x):\n    logger.warning('over budget')\n    try:\n        cp.asarray(x)\n    except MemoryError:\n        pass\n"
    for body in (sibling, outer, earlier):
        assert _find(tmp_path, body) == [], body


def test_narrowing_does_not_cover_a_handler_that_does_work(tmp_path):
    body = "def f(x):\n    logger.warning('start')\n    try:\n        cp.asarray(x)\n    except MemoryError:\n        return _cpu(x)\n"
    assert len(_find(tmp_path, body)) == 1


def test_custom_parameters(tmp_path):
    body = "import torch\n\n\ndef f(x):\n    try:\n        torch.zeros(1)\n    except Exception:\n        pass\n"
    assert _find(tmp_path, body) == []
    assert len(_find(tmp_path, body, gpu_modules=("torch",))) == 1


def test_assert_message_names_file_line_rule_and_fix(tmp_path):
    (tmp_path / "m.py").write_text(HEAD + "def f(x):\n    try:\n        cp.asarray(x)\n    except Exception:\n        pass\n", encoding="utf-8")
    with pytest.raises(AssertionError, match=r"m\.py:9: \[cuda-fallback-not-logged\].*fallback-logged-ok"):
        assert_cuda_fallback_logged(tmp_path, use_git=False)


def test_baseline_accepts_known_and_rejects_new(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")
    corpus = tmp_path / "src"
    corpus.mkdir()
    (corpus / "m.py").write_text(HEAD + "def f(x):\n    try:\n        cp.asarray(x)\n    except Exception:\n        pass\n", encoding="utf-8")
    base = tmp_path / "base.json"
    with pytest.raises(pytest.skip.Exception):
        assert_cuda_fallback_logged(corpus, baseline_path=base, refresh=True, use_git=False)
    data = json.loads(base.read_text(encoding="utf-8"))
    reasons = {
        "cuda-fallback-not-logged::m.py::the broad handler `Exception` around GPU work neither logs nor re-raises: log the fallback with numbers (log_throttle / logger.warning) or mark `# fallback-logged-ok: <where it is logged>`": (
            "The finding cuda-fallback-not-logged::m.py::the broad handler `Exception` around GPU work neither logs nor re-raises is seeded by "
            "tests/test_cuda_fallback_logged.py::test_baseline_accepts_known_and_rejects_new to exercise the broad-handler-without-logging branch "
            "of the gate, and it is not a defect in repo code."
        ),
    }
    for key, entry in data["entries"].items():
        entry["note"] = reasons[key]
    base.write_bytes(json.dumps(data, indent=2, sort_keys=True).encode("utf-8"))
    assert_cuda_fallback_logged(corpus, baseline_path=base, use_git=False)
    (corpus / "n.py").write_text(HEAD + "def g(x):\n    try:\n        cp.asarray(x)\n    except Exception:\n        x = 2\n", encoding="utf-8")
    with pytest.raises(pytest.fail.Exception):
        assert_cuda_fallback_logged(corpus, baseline_path=base, use_git=False)


def test_unparsable_file_is_a_failure_and_floor_is_enforced(tmp_path):
    (tmp_path / "ok.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(UnparsedFilesError):
        find_cuda_fallback_logged(tmp_path, use_git=False)
    with pytest.raises(EmptyScanError):
        find_cuda_fallback_logged(tmp_path, use_git=False, min_files=5, allow_unparsed=True)


def _rules(tmp_path: Path, body: str, **kw):
    return [(f.line, f.rule) for f in _find(tmp_path, body, **kw)]


@pytest.mark.parametrize(
    "value",
    ["float(-(p * np.log(p)).sum())", "math.log(p)", "np.log1p(p)", "logsumexp(p)", "log_loss(p, p)", "log_softmax(p)", "np.logspace(0, 1, p)", "p.log()", "catalog(p)", "login(p)"],
)
def test_a_logarithm_is_no_log_line(tmp_path, value):
    body = f"def f(p):\n    try:\n        return entropy_gpu(p)\n    except Exception:\n        return {value}\n"
    assert _rules(tmp_path, body) == [(9, RULE)]


@pytest.mark.parametrize(
    "line",
    ["self._logger.error('x')", "logging.getLogger('m').error('x')", "self.log('x')", "warn_once('x')", "logFallback('x')", "LOG.error('x')", "run_logger.exception('x')"],
)
def test_each_way_to_log_counts(tmp_path, line):
    assert _rules(tmp_path, f"def f(self, p):\n    try:\n        return entropy_gpu(p)\n    except Exception:\n        {line}\n        return 0\n") == []


def test_a_logarithm_above_the_try_does_not_excuse_the_handler(tmp_path):
    body = "def f(p):\n    n = np.log(len(p))\n    try:\n        cp.asarray(p)\n    except Exception:\n        pass\n"
    assert _rules(tmp_path, body) == [(10, RULE)]


@pytest.mark.skipif(not hasattr(ast, "TryStar"), reason="except* needs Python 3.11+")
def test_except_star_is_judged(tmp_path):
    assert _rules(tmp_path, "def f(x):\n    try:\n        x = dtw_gpu(x)\n    except* Exception:\n        pass\n    return x\n") == [(9, RULE)]


@pytest.mark.parametrize("imports", ["import contextlib", "from contextlib import suppress as quietly"])
def test_suppress_around_gpu_work_is_a_silent_handler(tmp_path, imports):
    name = "quietly" if "quietly" in imports else "contextlib.suppress"
    body = imports + "\n\n\ndef f(x):\n    with {name}({caught}):\n        x = dtw_gpu(x){marker}\n    return x\n"
    assert _rules(tmp_path, body.format(name=name, caught="Exception", marker="")) == [(10, RULE)]
    assert _rules(tmp_path, body.format(name=name, caught="KeyError, ImportError", marker="")) == []
    assert _rules(tmp_path, body.format(name=name, caught="Exception", marker="  # fallback-logged-ok: the caller logs")) == []


@pytest.mark.parametrize(
    "imports", ["from ._compat import cp as xq", "from ._compat import cupy", "try:\n    import cupy as gpu\nexcept ImportError:\n    import numpy as gpu"]
)
def test_cupy_that_a_project_module_hands_on_is_gpu_work(tmp_path, imports):
    name = imports.split()[-1]
    (tmp_path / "m.py").write_text(f"{imports}\n\n\ndef f(x):\n    try:\n        {name}.asarray(x)\n    except Exception:\n        pass\n", encoding="utf-8")
    assert [f.rule for f in find_cuda_fallback_logged(tmp_path, use_git=False)] == [RULE]


QUIET = "def f(p):\n    try:\n        q = cp.asarray(p)\n        return float(-(q * cp.log(q)).sum())\n    except Exception as e:\n        {handler}\n    {below}\n"


@pytest.mark.parametrize(
    "handler",
    ["logger.debug('GPU failed: %s', e)", "logger.info('GPU failed: %s', e)", "log_throttle(logger, logging.DEBUG, 'GPU failed')", "logger.log(logging.INFO, 'x')"],
)
def test_a_fallback_that_only_a_debug_line_tells_about_is_reported(tmp_path, handler):
    assert _rules(tmp_path, QUIET.format(handler=handler, below="return entropy_cpu(p)")) == [(10, RULE_QUIET)]


@pytest.mark.parametrize(
    ("handler", "below"),
    [
        ("logger.warning('GPU failed: %s', e)", "return entropy_cpu(p)"),
        ("logger.debug('x')  # fallback-logged-ok: the caller logs it", "return entropy_cpu(p)"),
        ("logger.debug('x')", "return None"),
        ("logger.debug('x')", "raise RuntimeError('no device')"),
        ("logger.debug('x')", "return entropy_gpu(p[:10])"),
        ("logger.debug('x')", "logger.warning('on the CPU')\n    return entropy_cpu(p)"),
    ],
    ids=["warning", "marker", "declines", "raises", "another-device-route", "warns-below"],
)
def test_a_fallback_that_is_told_or_is_none_is_clean(tmp_path, handler, below):
    assert _rules(tmp_path, QUIET.format(handler=handler, below=below)) == []


def test_a_stored_result_that_is_tested_for_none_is_a_fallback(tmp_path):
    body = "def f(p):\n    out = None\n    try:\n        out = dtw_cupy(p)\n    except Exception:\n        logger.debug('x')\n    if out is None:\n        out = dtw_cpu(p)\n    return out\n"
    assert _rules(tmp_path, body) == [(10, RULE_QUIET)]
    assert _rules(tmp_path, body.replace("out is None", "p is None")) == []


def test_a_probe_of_the_device_is_no_device_work(tmp_path):
    body = "def f():\n    try:\n        return gpu_uuids()\n    except Exception:\n        logger.debug('x')\n    return enumerate_cards()\n"
    assert _rules(tmp_path, body) == []


def test_a_quiet_log_line_can_be_silence(tmp_path):
    body = "def f(p):\n    try:\n        return dtw_gpu(p)\n    except Exception:\n        logger.debug('x')\n        return None\n"
    assert _rules(tmp_path, body) == []
    assert _rules(tmp_path, body, quiet_log_is_silent=True) == [(9, RULE)]
    assert _rules(tmp_path, body.replace("debug", "warning"), quiet_log_is_silent=True) == []
