"""Tests for py_ci_shared.cuda_launch_geometry."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.cuda_launch_geometry import RULE, assert_cuda_launch_geometry, find_cuda_launch_geometry

BOM = b"\xef\xbb\xbf"


def _find(root, **kw):
    return find_cuda_launch_geometry(root, use_git=False, **kw)


def _assert(root, **kw):
    return assert_cuda_launch_geometry(root, use_git=False, **kw)


def _corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return tmp_path


def _module(body: str) -> bytes:
    return ("THREADS = 256\n\n\ndef run(kernel, x, out, n, dev):\n" + "".join("    " + line + "\n" for line in body.splitlines())).encode()


def _found(tmp_path: Path, body: str):
    return _find(_corpus(tmp_path, {"m.py": _module(body)}))


def test_reports_the_seeded_violation(tmp_path):
    """A literal block size is reported at the launch line, with the rule and the size."""
    found = _found(tmp_path, "kernel((n,), (256,), (x, out))")
    assert [(f.path, f.line, f.rule) for f in found] == [("m.py", 5, RULE)]
    assert "(256,)" in found[0].message


def test_negative_control_the_nearest_correct_code_is_not_reported(tmp_path):
    """A block from the device, an arithmetic expression over names, a one-thread kernel, and a call with only two tuples (not a launch)."""
    body = "\n".join(
        [
            "block = min(256, dev.max_threads)",
            "kernel(((n + block - 1) // block,), (block,), (x, out))",
            "kernel((n,), (dev.width(kernel),), (x, out))",
            "kernel((1,), (1,), (x, out))",
            "other((1, 2), (256,))",
        ]
    )
    assert _found(tmp_path, body) == []


def test_a_module_constant_and_a_local_literal_are_the_same_literal(tmp_path):
    """A name bound once to an integer literal, at module level or in the function, is the literal."""
    body = "kernel((n,), (THREADS,), (x, out))\nwidth = 128\nkernel((n,), (width,), (x, out))"
    assert [f.line for f in _found(tmp_path, body)] == [5, 7]


def test_a_cartesian_grid_of_strings_and_numbers_is_not_a_launch(tmp_path):
    """``itertools.product(("a", "b"), (3, 5), (0.1, 0.2))`` has the shape of a launch but its first two tuples hold strings and floats, not sizes."""
    body = 'grid = list(itertools.product(("full", "pick"), (3, 5, 7), (0.01, 0.05)))\nratio = list(itertools.product((0.5, 1.0), (256, 128), (x, out)))'
    assert _found(tmp_path, body) == []


def test_a_name_bound_twice_or_to_something_else_is_not_a_literal(tmp_path):
    """A name that is rebound, or bound to a call, is not judged."""
    body = "width = 128\nwidth = dev.pick()\nkernel((n,), (width,), (x, out))\nsize = dev.pick()\nkernel((n,), (size,), (x, out))"
    assert _found(tmp_path, body) == []


def test_a_two_dimensional_block_is_reported_once(tmp_path):
    """A (32, 8) tile is one finding listing its sizes."""
    found = _found(tmp_path, "kernel((n, n), (32, 8), (x, out))")
    assert len(found) == 1 and "(32, 8)" in found[0].message


def test_a_review_marker_with_a_reason_suppresses(tmp_path):
    """`# launch-ok: reason` on the call line is the review."""
    assert _found(tmp_path, "kernel((n,), (32,), (x, out))  # launch-ok: one warp per item") == []
    assert len(_found(tmp_path, "kernel((n,), (32,), (x, out))  # fine")) == 1


def test_a_multiline_launch_is_marked_on_its_last_line(tmp_path):
    """The marker may sit on the first or the last line of the call."""
    body = "kernel(\n    (n,),\n    (256,),\n    (x, out),\n)  # launch-ok: shared array sized by the block"
    assert _found(tmp_path, body) == []


def test_a_bom_prefixed_file_is_reported_like_the_plain_one(tmp_path):
    """The BOM must not hide the launch."""
    plain = _found(tmp_path / "a", "kernel((n,), (256,), (x, out))")
    bom = _find(_corpus(tmp_path / "b", {"m.py": BOM + _module("kernel((n,), (256,), (x, out))")}))
    assert [(f.line, f.rule) for f in bom] == [(f.line, f.rule) for f in plain] == [(5, RULE)]


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    """A file the gate cannot read is a finding of its own, not a pass."""
    root = _corpus(tmp_path, {"broken.py": b"def broken(:\n", "ok.py": b"x = 1\n"})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        _find(root)
    assert _find(root, allow_unparsed=True) == []


def test_an_empty_corpus_fails_the_floor(tmp_path):
    """A root with no Python files must not pass for a clean scan."""
    with pytest.raises(EmptyScanError):
        _find(tmp_path, min_files=1)


def test_assert_raises_with_the_guidance_and_passes_a_clean_corpus(tmp_path):
    """The assertion names the fix; a corpus whose launches take the block from the device passes."""
    with pytest.raises(AssertionError, match=r"device.*launch-ok"):
        _assert(_corpus(tmp_path / "bad", {"m.py": _module("kernel((n,), (256,), (x, out))")}))
    _assert(_corpus(tmp_path / "good", {"m.py": _module("block = dev.block(kernel)\nkernel((n,), (block,), (x, out))")}))


def test_a_baseline_accepts_known_findings_and_fails_new_ones(tmp_path, monkeypatch):
    """With a baseline file, a recorded launch passes and a new one fails; refresh writes the baseline."""
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")
    root = _corpus(tmp_path / "src", {"m.py": _module("kernel((n,), (256,), (x, out))")})
    baseline = tmp_path / "baseline.json"
    with pytest.raises(pytest.skip.Exception):
        _assert(root, baseline_path=baseline, refresh=True)
    data = json.loads(baseline.read_text(encoding="utf-8"))
    reasons = {
        "cuda-literal-block-size::m.py::the block size (256,) of this kernel launch is a literal: derive it from the device (occupancy over the kernel's registers and shared memory and the card's limits) or mark `# launch-ok: <reason>`": (
            "The finding cuda-literal-block-size::m.py::the block size (256,) of this kernel launch is a literal is seeded by "
            "tests/test_cuda_launch_geometry.py::test_a_baseline_accepts_known_findings_and_fails_new_ones to exercise the literal-block-size branch "
            "of the gate, and it is not a defect in repo code."
        ),
    }
    for key, entry in data["entries"].items():
        entry["note"] = reasons[key]
    baseline.write_bytes(json.dumps(data, indent=2, sort_keys=True).encode("utf-8"))
    _assert(root, baseline_path=baseline)
    (root / "n.py").write_bytes(_module("kernel((n,), (128,), (x, out))"))
    with pytest.raises(pytest.fail.Exception):
        _assert(root, baseline_path=baseline)


def test_a_block_size_imported_from_another_module_is_followed_to_its_binding(tmp_path):
    """``from .kernel import BLOCK`` and a launch using ``(BLOCK,)`` is caught even though ``BLOCK`` has no local binding in the launching file."""
    kernel_mod = b"BLOCK = 128\n"
    launcher = b"from .kernel import BLOCK\n\n\n" b"def run(kernel, x, out, n, dev):\n" b"    kernel((n,), (BLOCK,), (x, out))\n"
    found = _find(_corpus(tmp_path, {"kernel.py": kernel_mod, "launcher.py": launcher}))
    assert [f.line for f in found] == [5]


def test_a_cross_module_block_size_is_suppressed_by_a_marker_on_the_launch(tmp_path):
    """The same cross-module import, with ``# launch-ok:`` on the launch call, is not reported."""
    kernel_mod = b"BLOCK = 128\n"
    launcher = (
        b"from .kernel import BLOCK\n\n\n"
        b"def run(kernel, x, out, n, dev):\n"
        b"    kernel((n,), (BLOCK,), (x, out))  # launch-ok: fixed by the kernel's own tree-fold\n"
    )
    found = _find(_corpus(tmp_path, {"kernel.py": kernel_mod, "launcher.py": launcher}))
    assert found == []


def test_a_block_size_imported_from_outside_the_corpus_is_not_followed(tmp_path):
    """A name imported from a module the corpus does not itself contain (an absolute, external import) is not resolved - only same-corpus relative imports are followed."""
    launcher = b"from somewhere.external import BLOCK\n\n\n" b"def run(kernel, x, out, n, dev):\n" b"    kernel((n,), (BLOCK,), (x, out))\n"
    found = _find(_corpus(tmp_path, {"launcher.py": launcher}))
    assert found == []


def test_a_cross_module_name_bound_to_something_else_in_the_target_is_not_followed(tmp_path):
    """The imported name resolves in the TARGET module's own scope; if that module never binds it to a literal (bound twice, or to a call), nothing is reported."""
    kernel_mod = b"BLOCK = 128\nBLOCK = 256\n"  # bound twice: _bindings maps it to None
    launcher = b"from .kernel import BLOCK\n\n\n" b"def run(kernel, x, out, n, dev):\n" b"    kernel((n,), (BLOCK,), (x, out))\n"
    found = _find(_corpus(tmp_path, {"kernel.py": kernel_mod, "launcher.py": launcher}))
    assert found == []


@pytest.mark.parametrize(
    "body",
    [
        "kernel(grid, (256,), (x, out))",
        "args = (x, out)\nkernel((n,), (256,), args)",
        "kernel(grid, (256,), args)",
        "kernel((n,), (2 * 128,), (x, out))",
        "kernel((n,), (int(256),), (x, out))",
        "kernel[blocks, 256](x, out)",
        "kernel[blocks, (16, 32)](x, out)",
        "make()(grid, (256,), (x, out))",
        "kernels[3](grid, (512,), (x, out))",
    ],
)
def test_loose_launch_shapes_with_a_literal_block_are_reported(tmp_path, body):
    """The launches the strict shape missed (grid or arguments in a name, a block spelled as arithmetic or ``int(...)``, a numba launch, a launch through a subscript or a call) are reported."""
    assert len(_found(tmp_path, body)) == 1, body


@pytest.mark.parametrize(
    "body",
    [
        "kernel(grid, (width,), (x, out))",
        "kernel(grid, (1,), (x, out))",
        "kernel(grid, (16,), (x, out))",
        "kernel[blocks, width](x, out)",
        "kernel[blocks, 1](x, out)",
        "np.zeros(n, (256,), dtype)",
        "cp.empty(n, (256,), dtype)",
        "ratio = list(itertools.product((0.5, 1.0), (256, 128), (x, out)))",
        "pairs = list(itertools.product(rows, (256, 128), cols))",
        "kernel(grid, (2 * width,), (x, out))",
    ],
)
def test_loose_shapes_that_are_not_a_literal_block_are_not_reported(tmp_path, body):
    """A block from a name or a call, a one-thread block, a loose tuple under a warp (a shape), a numpy or cupy constructor and an ``itertools`` product are not."""
    assert _found(tmp_path, body) == [], body


def test_a_loose_launch_with_a_reason_is_suppressed(tmp_path):
    """The marker works on a loose launch too."""
    assert _found(tmp_path, "kernel(grid, (256,), args)  # launch-ok: the kernel's shared tile is 256 wide") == []
    assert len(_found(tmp_path, "kernel(grid, (256,), args)")) == 1


# --- round 2026-11-16 (audit 53-T9) ---------------------------------------------------------------------------------------------------------------


def test_launch_marker_without_a_reason_does_not_suppress(tmp_path):
    """53-T9: `# launch-ok:` with an empty reason is not a review."""
    assert len(_found(tmp_path, "kernel((n,), (256,), (x, out))  # launch-ok:")) == 1
    assert len(_found(tmp_path, "kernel((n,), (256,), (x, out))  # launch-ok:   ")) == 1
    assert _found(tmp_path, "kernel((n,), (256,), (x, out))  # launch-ok: warp per item") == []


@pytest.mark.parametrize(
    "body",
    [
        "b = 64\nb *= width(x)\nkernel((n,), (b,), (x,))",
        "b = 64\nfor b in widths(x):\n    kernel((n,), (b,), (x,))",
        "b = 64\nwith width(x) as b:\n    kernel((n,), (b,), (x,))",
        "launch = lambda THREADS: kernel((n,), (THREADS,), (x,))",
        "def inner(THREADS):\n    kernel((n,), (THREADS,), (x,))",
        "[kernel((n,), (THREADS,), (x,)) for THREADS in widths(x)]",
    ],
    ids=["grown", "loop", "with", "lambda-parameter", "parameter", "comprehension"],
)
def test_a_size_that_changes_is_no_literal(tmp_path, body):
    assert _found(tmp_path, body) == []


@pytest.mark.parametrize(
    "body",
    ["kernel((n,), (THREADS,), (x,))", "b = 64\nkernel((n,), (b,), (x,))", "b = 64\ndef inner():\n    kernel((n,), (b,), (x,))", "b: int = 64\nkernel((n,), (b,), (x,))"],
    ids=["module", "local", "enclosing-function", "annotated"],
)
def test_a_size_that_is_bound_once_is_its_literal(tmp_path, body):
    assert len(_found(tmp_path, body)) == 1
