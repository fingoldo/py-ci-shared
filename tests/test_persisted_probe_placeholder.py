"""A placeholder that a failed probe leaves behind is stored through a second name and a helper."""

from __future__ import annotations

from py_ci_shared.persisted_negative_probe import find_persisted_negative_probe

SOURCE = """def fingerprint(probe_gpu, write_to_disk, show):
    try:
        identity = probe_gpu()
    except Exception:
        identity = "dx"
    base = f"gpu_{identity}"
    write_to_disk(base)


def shown_only(probe_gpu, show):
    try:
        identity = probe_gpu()
    except Exception:
        identity = "dx"
    show(f"gpu_{identity}")


def stored_on_success(probe_gpu, save_key):
    try:
        identity = probe_gpu()
        save_key(identity)
    except Exception:
        identity = "dx"
    return identity
"""


def test_only_the_stored_placeholder_is_reported(tmp_path):
    (tmp_path / "mod.py").write_text(SOURCE, encoding="utf-8")
    assert [finding.line for finding in find_persisted_negative_probe(tmp_path, use_git=False)] == [4]
