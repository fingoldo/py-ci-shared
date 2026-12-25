"""Tests for py_ci_shared.cuda_warp_intrinsics."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.cuda_warp_intrinsics import (
    RULE_ACTIVEMASK,
    RULE_FULL_MASK,
    RULE_SHFL,
    RULE_VOTE,
    assert_cuda_warp_intrinsics,
    find_cuda_warp_intrinsics,
)

BOM = b"\xef\xbb\xbf"
PARAMS = "float* x, int* out, const int n"
Q = '"' * 3


def _src(body: str, params: str = PARAMS, head: str = "") -> bytes:
    return f'K_SRC = r{Q}\n{head}extern "C" __global__ void k({params}) {{\n{body}\n}}\n{Q}\n'.encode()


def _rules(tmp_path: Path, body: str, *, advisory: bool = True, head: str = ""):
    (tmp_path / "m.py").write_bytes(_src(body, head=head))
    return [(f.line, f.rule) for f in find_cuda_warp_intrinsics(tmp_path, include_advisory=advisory, use_git=False)]


@pytest.mark.parametrize("name", ["__shfl", "__shfl_up", "__shfl_down", "__shfl_xor"])
def test_legacy_shfl_is_hard(tmp_path, name):
    assert _rules(tmp_path, f"    float v = x[threadIdx.x];\n    v += {name}(v, 1);\n    x[0] = v;", advisory=False) == [(4, RULE_SHFL)]


@pytest.mark.parametrize("name", ["__ballot", "__any", "__all"])
def test_legacy_vote_is_advisory(tmp_path, name):
    body = f"    int b = {name}(x[0] > 0);\n    out[0] = b;"
    assert _rules(tmp_path, body) == [(3, RULE_VOTE)]
    assert _rules(tmp_path, body, advisory=False) == []


def test_sync_forms_with_a_full_mask_in_a_full_warp_loop_are_clean(tmp_path):
    body = "    float v = x[threadIdx.x];\n    for (int o = 16; o > 0; o >>= 1) v += __shfl_down_sync(0xffffffffu, v, o);\n    if ((threadIdx.x & 31) == 0) x[blockIdx.x] = v;"
    assert _rules(tmp_path, body) == []


def test_ballot_sync_with_an_explicit_mask_is_clean(tmp_path):
    body = "    const int i = blockIdx.x * blockDim.x + threadIdx.x;\n    const unsigned b = __ballot_sync(0xffffffffu, i < n && x[i] > 0);\n    if ((threadIdx.x & 31) == 0) atomicAdd(&out[0], __popc(b));"
    assert _rules(tmp_path, body) == []


def test_full_mask_inside_a_thread_dependent_if(tmp_path):
    body = "    float v = x[threadIdx.x];\n    if (threadIdx.x < n) { v += __shfl_down_sync(0xffffffffu, v, 1); }\n    x[threadIdx.x] = v;"
    assert _rules(tmp_path, body, advisory=False) == [(4, RULE_FULL_MASK)]


def test_full_mask_in_the_else_branch_and_through_a_variable(tmp_path):
    body = "    const int i = blockIdx.x * blockDim.x + threadIdx.x;\n    const unsigned FULL = 0xFFFFFFFFu;\n    float v = x[i];\n    if (i < n) { v = 1.0f; } else { v = __shfl_sync(FULL, v, 0); }\n    x[i] = v;"
    assert _rules(tmp_path, body, advisory=False) == [(6, RULE_FULL_MASK)]


def test_full_mask_through_a_define(tmp_path):
    body = "    if (threadIdx.x < n) { x[0] = __shfl_sync(FULL_MASK, x[0], 0); }"
    assert _rules(tmp_path, body, head="#define FULL_MASK 0xffffffff\n", advisory=False) == [(4, RULE_FULL_MASK)]


@pytest.mark.parametrize(
    "cond",
    ["blockIdx.y < n", "n > 3", "blockIdx.x == 0", "(threadIdx.x >> 5) == 0", "threadIdx.x / 32 < 2"],
)
def test_full_mask_under_a_warp_or_block_uniform_condition_is_clean(tmp_path, cond):
    """`blockIdx.y` is not a variable `y`; a warp-index condition keeps all 32 lanes together."""
    body = f"    const int y = threadIdx.x;\n    if ({cond}) {{ x[0] = __shfl_sync(0xffffffffu, x[0], 0); }}"
    assert _rules(tmp_path, body) == []


def _under(tmp_path: Path, cond: str, before: str = "") -> bool:
    """Whether a shuffle with the full mask is reported under *cond*, with the thread index in ``tid``."""
    body = f"    const int tid = threadIdx.x, warp = tid >> 5;\n{before}\n    if ({cond}) {{ x[0] = __shfl_sync(0xffffffffu, x[0], 0); }}"
    found = _rules(tmp_path, body, advisory=False)
    assert found in ([], [(5, RULE_FULL_MASK)])
    return bool(found)


WARP_INDICES = [
    "warp",
    "tid >> 5",
    "tid >> 5u",
    "tid >> 0x5",
    "tid >> 6",
    "tid / 32",
    "tid / 32u",
    "tid / 64",
    "tid / warpSize",
    "threadIdx.x >> 5u",
    "threadIdx.x / warpSize",
    "(tid) >> 5",
    "(tid >> 5)",
    "(int)tid >> 5",
    "(unsigned int)(tid) / 32",
    "((long long)threadIdx.x) >> 5",
    "int(tid) >> 5",
    "static_cast<int>(tid) / 32",
    "n - tid / 32",
    "blockIdx.x * 4 + (tid >> 5)",
    "tid / 32 % 2",
    "f(n) + tid / 32",
]
#: Not the same in all lanes of a warp, although a thread index and a split by 32 stand in it.
LANE_INDICES = [
    "tid",
    "tid & 31",
    "tid % 32",
    "tid >> 4",
    "tid / 16",
    "tid / 48",
    "tid / n",
    "(tid + 7) >> 5",
    "tid + 7 >> 5",
    "7 + tid >> 5",
    "n - tid >> 5",
    "tid * 3 >> 5",
    "tid * 3 / 32",
    "3 * tid / 32",
    "tid << 1 >> 5",
    "1 << tid >> 5",
    "tid >> 5 - 1",
    "~tid >> 5",
    "tid / 32.0f",
    "(float)tid / 32",
    "(float)(tid) / 32",
    "float(tid) / 32",
    "static_cast<float>(tid) / 32",
    "x[tid] / 32",
    "out[tid] >> 5",
    "f(tid) >> 5",
    "half<int>(tid) >> 5",
    "tid / 32 + (tid & 1)",
]


@pytest.mark.parametrize("index", WARP_INDICES)
def test_the_warp_index_in_any_spelling_keeps_the_lanes_together(tmp_path, index):
    assert not _under(tmp_path, f"{index} == 0")
    assert not _under(tmp_path, "part == 0", f"    const int part = {index};")


@pytest.mark.parametrize("index", LANE_INDICES)
def test_a_split_of_anything_but_the_thread_index_is_no_warp_index(tmp_path, index):
    assert _under(tmp_path, f"{index} == 0")
    assert _under(tmp_path, "part == 0", f"    const int part = {index};")


@pytest.mark.parametrize(
    "before, reported",
    [
        pytest.param("int t = threadIdx.x;", False, id="copy"),
        pytest.param("int s = tid; long long t = (long long)s;", False, id="copy of a copy"),
        pytest.param("int a = n, t = tid;", False, id="second name of a declaration"),
        pytest.param("auto t = threadIdx.x;", False, id="auto"),
        pytest.param("int t = tid; { int t = tid & 3; } ", False, id="another variable of that name, gone"),
        pytest.param("int t = tid + 1;", True, id="not a copy"),
        pytest.param("float t = threadIdx.x;", True, id="float"),
        pytest.param("float a = 0, t = threadIdx.x;", True, id="float, second name"),
        pytest.param("unsigned char t = threadIdx.x;", True, id="too narrow"),
        pytest.param("int t = tid; t += 3;", True, id="changed"),
        pytest.param("int t = tid; t = out[tid];", True, id="another value"),
        pytest.param("int t = tid; t++;", True, id="stepped"),
        pytest.param("int t = tid; out[--t] = 1;", True, id="stepped inside an expression"),
        pytest.param("int t = tid; if (n > 3) t = out[tid];", True, id="changed in a branch"),
        pytest.param("int t = tid; while (t++ < n) { out[0] = 1; }", True, id="stepped in a condition"),
        pytest.param("int t = tid; for (int k = 0; k < 3; ++k, t += k) { out[0] = 1; }", True, id="changed by a loop"),
    ],
)
def test_a_variable_is_the_thread_index_only_while_it_holds_it(tmp_path, before, reported):
    assert _under(tmp_path, "t >> 5 == 0", f"    {before}") is reported


def test_a_loop_that_starts_at_the_thread_index_moves_away_from_it(tmp_path):
    body = "    for (int r = threadIdx.x; r < n; r += 3) {\n        if (r >> 5 == 0) { x[0] = __shfl_sync(0xffffffffu, x[0], 0); }\n    }"
    assert _rules(tmp_path, body, advisory=False) == [(4, RULE_FULL_MASK)]


def test_a_partial_mask_in_a_divergent_branch_is_not_the_full_mask_rule(tmp_path):
    assert _rules(tmp_path, "    if (threadIdx.x < 16) { x[0] = __shfl_sync(0x0000ffffu, x[0], 0); }") == []


def test_a_sync_call_inside_the_condition_is_outside_the_branch(tmp_path):
    assert _rules(tmp_path, "    if (__any_sync(0xffffffffu, threadIdx.x < n)) { x[0] = 1.0f; }") == []


def test_activemask_as_mask_is_advisory_directly_and_through_a_variable(tmp_path):
    body = "    unsigned m = __activemask();\n    x[0] = __shfl_sync(__activemask(), x[0], 0);\n    x[1] = __shfl_down_sync(m, x[1], 1);"
    assert _rules(tmp_path, body) == [(4, RULE_ACTIVEMASK), (5, RULE_ACTIVEMASK)]
    assert _rules(tmp_path, body, advisory=False) == []


def test_activemask_alone_is_not_a_finding(tmp_path):
    assert _rules(tmp_path, "    unsigned m = __activemask();\n    out[0] = __popc(m);") == []


def test_a_device_helper_is_checked_too(tmp_path):
    src = f'K_SRC = r{Q}\n__device__ float h(float v) {{ return __shfl_xor(v, 1); }}\nextern "C" __global__ void k(float* x) {{ x[0] = h(x[0]); }}\n{Q}\n'
    (tmp_path / "m.py").write_text(src)
    assert [f.rule for f in find_cuda_warp_intrinsics(tmp_path, use_git=False)] == [RULE_SHFL]


def test_a_comment_naming_a_legacy_intrinsic_is_prose(tmp_path):
    assert _rules(tmp_path, "    // was __shfl_down(v, 1) before sm_70\n    /* __ballot(p) */\n    x[0] = 1.0f;") == []


def test_a_sync_suffixed_name_is_not_legacy(tmp_path):
    assert _rules(tmp_path, "    x[0] = __shfl_sync(0xffffffffu, x[0], 0) + __shfl_xor_sync(0xffffffffu, x[0], 1);") == []


def test_marker_with_a_reason_suppresses_and_an_empty_one_does_not(tmp_path):
    assert _rules(tmp_path, "    x[0] = __shfl_down(x[0], 1); // warp-ok: sm_61-only build") == []
    assert _rules(tmp_path, "    // warp-ok: sm_61-only build\n    x[0] = __shfl_down(x[0], 1);") == []
    assert [r for _, r in _rules(tmp_path, "    x[0] = __shfl_down(x[0], 1); // warp-ok:")] == [RULE_SHFL]
    assert [r for _, r in _rules(tmp_path, "    x[0] = __shfl_down(x[0], 1); // dtype-ok: why")] == [RULE_SHFL]


def test_marker_on_the_guarding_if_suppresses_the_mask_rule(tmp_path):
    body = "    if (threadIdx.x < n) { // warp-ok: n is a multiple of 32 by construction\n        x[0] = __shfl_sync(0xffffffffu, x[0], 0);\n    }"
    assert _rules(tmp_path, body) == []


def test_python_side_marker(tmp_path):
    (tmp_path / "m.py").write_text(f'K_SRC = r{Q}\nextern "C" __global__ void k(float* x) {{ x[0] = __shfl_down(x[0], 1); }}\n{Q}  # warp-ok: sm_61 build\n')
    assert find_cuda_warp_intrinsics(tmp_path, use_git=False) == []


def test_bom_file_is_reported_like_the_plain_one(tmp_path):
    (tmp_path / "m.py").write_bytes(BOM + _src("    x[0] = __shfl_down(x[0], 1);"))
    assert [f.rule for f in find_cuda_warp_intrinsics(tmp_path, use_git=False)] == [RULE_SHFL]


def test_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    (tmp_path / "bad.py").write_text("def broken(:\n")
    (tmp_path / "ok.py").write_text("x = 1\n")
    with pytest.raises(UnparsedFilesError, match=r"bad.py"):
        find_cuda_warp_intrinsics(tmp_path, use_git=False)
    assert find_cuda_warp_intrinsics(tmp_path, allow_unparsed=True, use_git=False) == []


def test_empty_corpus_fails_the_floor(tmp_path):
    with pytest.raises(EmptyScanError):
        find_cuda_warp_intrinsics(tmp_path, min_files=1, use_git=False)


def test_assert_raises_with_guidance_and_passes_clean(tmp_path):
    (tmp_path / "m.py").write_bytes(_src("    x[0] = __shfl_down(x[0], 1);"))
    with pytest.raises(AssertionError, match=r"(?s)warp-ok.*m\.py:3: \[cuda-legacy-shfl\]"):
        assert_cuda_warp_intrinsics(tmp_path, use_git=False)
    (tmp_path / "m.py").write_bytes(_src("    x[0] = __shfl_down_sync(0xffffffffu, x[0], 1);"))
    assert_cuda_warp_intrinsics(tmp_path, use_git=False)


def test_baseline_accepts_known_findings_and_fails_new_ones(tmp_path, monkeypatch):
    monkeypatch.setenv("PY_CI_SHARED_REFRESH_ALLOW_GROW", "1")
    (tmp_path / "m.py").write_bytes(_src("    x[0] = __shfl_down(x[0], 1);"))
    base = tmp_path / "baseline.json"
    with pytest.raises(pytest.skip.Exception):
        assert_cuda_warp_intrinsics(tmp_path, baseline_path=base, refresh=True, use_git=False)
    data = json.loads(base.read_text(encoding="utf-8"))
    reasons = {
        "cuda-legacy-shfl::m.py::legacy `__shfl_down` has no `_sync` form: it compiles for sm_61 and is undefined for sm_70 and later (NVRTC error); use `__shfl_down_sync(0xffffffffu, ...)` with the participating-lane mask": (
            "The finding cuda-legacy-shfl::m.py::legacy `__shfl_down` has no `_sync` form is seeded by "
            "tests/test_cuda_warp_intrinsics.py::test_baseline_accepts_known_findings_and_fails_new_ones to exercise the legacy-shuffle branch "
            "of the gate, and it is not a defect in repo code."
        ),
    }
    for key, entry in data["entries"].items():
        entry["note"] = reasons[key]
    base.write_bytes(json.dumps(data, indent=2, sort_keys=True).encode("utf-8"))
    assert_cuda_warp_intrinsics(tmp_path, baseline_path=base, use_git=False)
    (tmp_path / "n.py").write_bytes(_src("    x[0] = __shfl_xor(x[0], 1);"))
    with pytest.raises(pytest.fail.Exception):
        assert_cuda_warp_intrinsics(tmp_path, baseline_path=base, use_git=False)


@pytest.mark.parametrize(
    ("before", "reported"),
    [
        ("    int t; t = threadIdx.x;", False),
        ("    int t = 0; t = (int)threadIdx.x;", False),
        ("    unsigned t; { t = threadIdx.x; }", False),
        ("    float t; t = threadIdx.x;", True),
        ("    int t; t = threadIdx.x; t += 7;", True),
        ("    int t = 0; if (x[0] > 0) t = threadIdx.x;", True),
        ("    int t; t = threadIdx.x + 1;", True),
    ],
    ids=["later", "again", "in-a-block", "float", "changed", "only-sometimes", "not-the-index"],
)
def test_a_variable_that_is_given_the_thread_index_later_is_a_copy_too(tmp_path, before, reported):
    assert _under(tmp_path, "(t >> 5) == 0", before) is reported


@pytest.mark.parametrize(
    ("macro", "reported"), [("threadIdx.x", False), ("(threadIdx.x)", False), ("((int)threadIdx.x)", False), ("(threadIdx.x + 1)", True), ("threadIdx.y", True)]
)
def test_a_macro_for_the_thread_index_is_the_thread_index(tmp_path, macro, reported):
    body = "    if ((TID >> 5) == 0) { x[0] = __shfl_sync(0xffffffffu, x[0], 0); }"
    assert bool(_rules(tmp_path, body, advisory=False, head=f"#define TID {macro}\n")) is reported
