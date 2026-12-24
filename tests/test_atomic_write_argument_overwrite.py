"""``atomic_write_staging``: a file the caller named is not to be truncated before the new content is there."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared.atomic_write_staging import find_atomic_write_staging


def _rules(tmp_path: Path, source: str) -> list[str]:
    (tmp_path / "lib.py").write_text("import gzip, os, tempfile\n" + source, encoding="utf-8")
    findings, _ = find_atomic_write_staging(tmp_path, use_git=False)
    return [f.rule for f in findings]


@pytest.mark.parametrize(
    "body",
    [
        "with open(target, 'wb') as out:\n        out.write(data)",
        "with gzip.open(target, 'wb') as out:\n        out.write(data)",
        "target.write_bytes(data)",
        "full = os.path.join(target, 'x')\n    open(full, 'w').write(data)",
        "os.replace(data, data)\n    target.write_text(data)",
    ],
)
def test_truncating_the_callers_file_is_reported(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, f"def save(target, data):\n    {body}\n") == ["argument-overwrite"]


@pytest.mark.parametrize(
    "body",
    [
        "tmp = str(target) + '.part'\n    open(tmp, 'wb').write(data)\n    os.replace(tmp, target)",
        "folder = tempfile.mkdtemp(dir=target)\n    open(os.path.join(folder, 'x'), 'wb').write(data)",
        "with tempfile.TemporaryDirectory() as folder:\n        open(os.path.join(folder, target), 'wb').write(data)",
        "open(target, 'rb').read()",
        "open(target, 'ab').write(data)",
        "target.write_bytes(data)  # atomic-ok: the folder is ours",
        "open('report.txt', 'w').write(data)",
    ],
)
def test_staged_scratch_read_append_and_marked_writes_are_clean(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, f"def save(target, data):\n    {body}\n") == []
