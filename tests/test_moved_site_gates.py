"""The gates moved from mlframe's meta-tests: each flags its shapes and passes the nearest correct code."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.array_copy_for_size import assert_no_array_copy_for_size, find_array_copy_for_size
from py_ci_shared.eager_log_format import assert_no_eager_log_format, find_eager_log_format
from py_ci_shared.global_write_via_reexport_alias import find_global_write_via_reexport_alias
from py_ci_shared.module_cache_thread_safety import RULE_CACHE, RULE_IMPORT, find_thread_unsafe_module_state
from py_ci_shared.module_level_logging_disable import assert_no_module_level_logging_disable, find_module_level_logging_disable
from py_ci_shared.numba_config_env_mutation import assert_no_numba_config_env_mutation, find_numba_config_env_mutation


def _write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _lines(found: list) -> list:
    return [(f.path, f.line) for f in found]


def test_eager_log_format_flags_formatting_at_debug_and_info_only(tmp_path: Path) -> None:
    _write(tmp_path, "m.py", "logger.info(f'x {v}')\nlog.debug('x %s' % v)\nlogger.info('x {}'.format(v))\nlogger.info('a' + v)\nlogger.info('x %s', v)\nlogger.warning(f'x {v}')\nlogger.info(f'plain')\n")
    assert _lines(find_eager_log_format(tmp_path)) == [("m.py", 1), ("m.py", 2), ("m.py", 3), ("m.py", 4)]
    assert _lines(find_eager_log_format(tmp_path, levels=("warning",))) == [("m.py", 6)]
    with pytest.raises(AssertionError, match="4 eager_log_format"):
        assert_no_eager_log_format(tmp_path)
    assert_no_eager_log_format(tmp_path, exclude_parts=("m.py",))


def test_logging_disable_at_import_without_restore(tmp_path: Path) -> None:
    _write(tmp_path, "test_bad.py", "import logging\n\nif True:\n    logging.disable(logging.CRITICAL)\n")
    _write(tmp_path, "test_restored.py", "import logging\nlogging.disable(50)\nlogging.disable(logging.NOTSET)\n")
    _write(tmp_path, "test_scoped.py", "import logging\n\ndef test_x():\n    logging.disable(logging.CRITICAL)\n")
    _write(tmp_path, "helper.py", "import logging\nlogging.disable(50)\n")
    assert _lines(find_module_level_logging_disable(tmp_path)) == [("test_bad.py", 4)]
    with pytest.raises(AssertionError, match="test_bad"):
        assert_no_module_level_logging_disable(tmp_path)


def test_numba_config_env_writes_in_process_are_flagged_and_subprocess_dicts_are_not(tmp_path: Path) -> None:
    text = (
        "import os\n\nos.environ['NUMBA_DISABLE_CUDA'] = '1'\nos.environ.setdefault('NUMBA_DISABLE_JIT', '1')\nos.environ.update({'NUMBA_DISABLE_CUDA': '1'})\n"
        "os.putenv('NUMBA_DISABLE_CUDA', '1')\n\ndef test_a(monkeypatch):\n    monkeypatch.setenv('NUMBA_DISABLE_CUDA', '1')\n\ndef env():\n    e = dict(os.environ)\n"
        "    e['NUMBA_DISABLE_CUDA'] = '1'\n    os.environ['CUDA_VISIBLE_DEVICES'] = ''\n"
    )
    _write(tmp_path, "test_env.py", text)
    assert [f.line for f in find_numba_config_env_mutation(tmp_path)] == [3, 4, 5, 6, 9]
    with pytest.raises(AssertionError, match="5 numba_config_env_mutation"):
        assert_no_numba_config_env_mutation(tmp_path)


def test_copy_made_only_to_read_a_size(tmp_path: Path) -> None:
    text = "import numpy as np\n\ndef f(x):\n    a = np.asarray(x).shape[0]\n    b = len(np.asarray(x))\n    c = np.array(x).size\n    d = np.asarray(x).sum()\n    return np.asarray(x).ndim  # length-ok: host list\n"
    _write(tmp_path, "m.py", text)
    assert [f.line for f in find_array_copy_for_size(tmp_path)] == [4, 5, 6]
    with pytest.raises(AssertionError, match="in f copies"):
        assert_no_array_copy_for_size(tmp_path)


def test_thread_safety_rules_can_be_asked_for_alone(tmp_path: Path) -> None:
    _write(tmp_path, "m.py", "_CACHE = {}\n\ndef w(k):\n    from os import sep\n    _CACHE[k] += sep\n\ndef run():\n    delayed(w)(1)\n")
    assert [f.rule for f in find_thread_unsafe_module_state(tmp_path, rules=(RULE_IMPORT,))] == [RULE_IMPORT]
    assert [f.rule for f in find_thread_unsafe_module_state(tmp_path, rules=(RULE_CACHE,))] == [RULE_CACHE]
    with pytest.raises(ValueError, match="unknown rule"):
        find_thread_unsafe_module_state(tmp_path, rules=("nope",))


def test_reexport_write_of_an_unbound_name_and_a_consumers_own_marker(tmp_path: Path) -> None:
    _write(tmp_path, "facade.py", "from .impl import _LIMIT\n")
    _write(tmp_path, "impl.py", "_LIMIT = 1\n")
    _write(tmp_path, "user.py", "from . import facade as _f\n\n_f._LIMIT = 2\n_f._OTHER = 2\n_f._LIMIT = 3  # accepted-here\n")
    assert [f.line for f in find_global_write_via_reexport_alias(tmp_path)] == [3, 5]
    assert [f.line for f in find_global_write_via_reexport_alias(tmp_path, flag_unbound=True, accept_lines=("accepted-here",))] == [3, 4]
