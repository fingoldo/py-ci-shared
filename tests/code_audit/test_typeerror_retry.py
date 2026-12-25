"""Scanner tests for typeerror_retry_with_fewer_arguments."""

from __future__ import annotations

import pytest

from py_ci_shared.code_audit import scan_typeerror_retry_with_fewer_arguments


def _lines(tmp_path, body: str) -> "list[int]":
    (tmp_path / "m.py").write_text(f"import pandas as pd\n\ndef f(model, fn, X, y, frame, log):\n{body}", encoding="utf-8")
    return [finding.line for finding in scan_typeerror_retry_with_fewer_arguments(tmp_path)]


@pytest.mark.parametrize(
    "body",
    [
        "    try:\n        model.fit(X, y)\n    except TypeError:\n        model.fit(X)\n",
        "    try:\n        return fn(X, y)\n    except (TypeError, ValueError):\n        return fn(X)\n",
        "    try:\n        p = model.predict(X, check=True)\n    except TypeError:\n        log.debug('old')\n        p = model.predict(X)\n",
    ],
    ids=["fit", "callable", "predict"],
)
def test_a_retry_without_an_argument_is_reported(tmp_path, body):
    assert len(_lines(tmp_path, body)) == 1


@pytest.mark.parametrize(
    "body",
    [
        "    try:\n        return pd.concat(X, copy=False)\n    except TypeError:\n        return pd.concat(X)\n",
        "    try:\n        return frame.to_pandas(split_blocks=True)\n    except TypeError:\n        return frame.to_pandas()\n",
        "    try:\n        model.fit(X, y)\n    except TypeError as e:\n        if 'y' not in str(e):\n            raise\n        model.fit(X)\n",
        "    try:\n        model.fit(X, y)\n    except TypeError:\n        model.fit(y)\n",
        "    try:\n        model.fit(X, y)\n    except TypeError:  # audit-exempt: typeerror_retry_with_fewer_arguments -- this model really takes no target\n        model.fit(X)\n",
    ],
    ids=["library", "shim", "reraise", "other-argument", "marked"],
)
def test_a_repair_a_shim_or_a_marked_retry_is_not_reported(tmp_path, body):
    assert _lines(tmp_path, body) == []


def test_the_finding_names_the_handler(tmp_path):
    (tmp_path / "m.py").write_text("def f(model, X, y):\n    try:\n        model.fit(X, y)\n    except TypeError:\n        model.fit(X)\n", encoding="utf-8")
    findings = scan_typeerror_retry_with_fewer_arguments(tmp_path)
    assert [(f.check, f.severity, f.line) for f in findings] == [("typeerror_retry_with_fewer_arguments", "P1", 4)]


def test_a_single_call_is_clean(tmp_path):
    (tmp_path / "m.py").write_text("def f(model, X, y):\n    try:\n        model.fit(X, y)\n    except TypeError:\n        raise\n", encoding="utf-8")
    assert scan_typeerror_retry_with_fewer_arguments(tmp_path) == []
