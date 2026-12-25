"""Tests for py_ci_shared.cuda_kernel_sources: every source shape the extractor reads, and the ones it must leave alone."""

from __future__ import annotations

from pathlib import Path

import pytest

from py_ci_shared._core import EmptyScanError, UnparsedFilesError
from py_ci_shared.cuda_kernel_sources import find_cuda_kernel_sources, module_str_constant

KERNEL = "__global__ void k(float* x) { x[threadIdx.x] = 1.0f; }"


def _corpus(tmp_path: Path, files: dict) -> Path:
    """Write *files* (relative path to text) under *tmp_path* and return it."""
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return tmp_path


def _find(root: Path, **kw):
    """The extractor on a plain directory (no git listing)."""
    return find_cuda_kernel_sources(root, use_git=False, **kw)


def _lines(*rows: str) -> str:
    """Source text of one file from its lines."""
    return "\n".join(rows) + "\n"


def test_a_plain_constant_is_found_with_its_path_and_name(tmp_path):
    """The key is the posix path relative to the root and the assigned name; the value is the literal as written."""
    root = _corpus(tmp_path, {"pkg/sub/mod.py": _lines(f'SRC = "{KERNEL}"', 'OTHER = "not a kernel"')})
    assert _find(root) == {"pkg/sub/mod.py::SRC": KERNEL}


def test_wrapped_concatenated_and_annotated_values_are_found(tmp_path):
    """``render(...)``, ``.replace(...)``, a sum of literals and an annotated assignment all give their kernel literal."""
    text = _lines(
        f'A = render("{KERNEL}", REAL="float")',
        f'B = "{KERNEL}".replace("float", "double")',
        f'C = "// head" + "{KERNEL}"',
        f'D: str = "{KERNEL}"',
    )
    assert sorted(_find(_corpus(tmp_path, {"m.py": text}))) == ["m.py::A", "m.py::B", "m.py::C", "m.py::D"]


def test_an_fstring_keeps_its_text_and_marks_each_interpolation(tmp_path):
    """The text around an interpolation stays, the interpolation becomes ``{__FSTRING__}``."""
    text = _lines("def build(t):", '    SRC = f"__global__ void k_{t}(float* x) {{ x[0] = 1; }}"', "    return SRC")
    found = _find(_corpus(tmp_path, {"m.py": text}))
    assert found == {"m.py::SRC": "__global__ void k_{__FSTRING__}(float* x) { x[0] = 1; }"}, "a piece of the f-string is no source of its own"


def test_assignments_inside_functions_and_attributes_are_found(tmp_path):
    """A source built at call time and ``self.SRC = ...`` (keyed by the attribute name) are not lost."""
    text = _lines("def make():", f'    LOCAL = "{KERNEL}"', "    return LOCAL", "", "class K:", "    def __init__(self):", f'        self.SRC = "{KERNEL}"')
    assert sorted(_find(_corpus(tmp_path, {"m.py": text}))) == ["m.py::LOCAL", "m.py::SRC"]


def test_several_kernel_literals_of_one_assignment_each_get_a_key(tmp_path):
    """A dict of kernels or a sum of sources keeps every literal: ``NAME``, ``NAME#2``, ``NAME#3``."""
    other = "__global__ void j() {}"
    third = "__global__ void i() {}"
    text = _lines(f'KERNELS = {{"a": "{KERNEL}", "b": "{other}", "c": "{third}"}}')
    assert _find(_corpus(tmp_path, {"m.py": text})) == {"m.py::KERNELS": KERNEL, "m.py::KERNELS#2": other, "m.py::KERNELS#3": third}


def test_the_same_name_twice_in_a_file_keeps_the_first_source(tmp_path):
    """``setdefault`` semantics: a later assignment of the same name does not replace the first."""
    first, second = "__global__ void a() {}", "__global__ void b() {}"
    text = _lines(f'SRC = "{first}"', f'SRC = "{second}"')
    assert _find(_corpus(tmp_path, {"m.py": text})) == {"m.py::SRC": first}


def test_negative_control_text_without_a_kernel_or_built_from_non_literals_is_not_reported(tmp_path):
    """A docstring that names ``__global__`` is not an assignment; a source assembled only from variables has no literal to read."""
    text = _lines('"""the word __global__ in a docstring"""', "PARTS = [str(x) for x in range(3)]", 'SRC = "".join(PARTS)', 'NOTE = "plain text"')
    assert _find(_corpus(tmp_path, {"m.py": text})) == {}


def test_excluded_path_parts_are_out_of_scope(tmp_path):
    """A file under ``_benchmarks`` is skipped; the same source elsewhere is found."""
    text = _lines(f'SRC = "{KERNEL}"')
    root = _corpus(tmp_path, {"pkg/_benchmarks/b.py": text, "pkg/real.py": text})
    assert sorted(_find(root, exclude=("_benchmarks",))) == ["pkg/real.py::SRC"]
    assert sorted(_find(root)) == ["pkg/_benchmarks/b.py::SRC", "pkg/real.py::SRC"]


def test_key_base_sets_the_prefix_of_the_keys(tmp_path):
    """Keys can be relative to the parent of the scanned package (``pkg/...``), as a consumer's tables expect."""
    root = _corpus(tmp_path, {"src/pkg/m.py": _lines(f'SRC = "{KERNEL}"')})
    assert sorted(_find(root / "src" / "pkg", key_base=root / "src")) == ["pkg/m.py::SRC"]


def test_a_bom_prefixed_file_is_read_like_the_plain_one(tmp_path):
    """A UTF-8 BOM in front of the file does not hide the kernel."""
    (tmp_path / "m.py").write_bytes(chr(0xFEFF).encode("utf-8") + _lines(f'SRC = "{KERNEL}"').encode())
    assert _find(tmp_path) == {"m.py::SRC": KERNEL}


def test_an_unparsable_file_fails_by_name_unless_allowed(tmp_path):
    """A syntax error is an error naming the file, never a silently kernel-free file; ``allow_unparsed`` skips it."""
    root = _corpus(tmp_path, {"good.py": _lines(f'SRC = "{KERNEL}"'), "broken.py": _lines("def f(:")})
    with pytest.raises(UnparsedFilesError, match=r"broken\.py"):
        _find(root)
    assert _find(root, allow_unparsed=True) == {"good.py::SRC": KERNEL}


def test_an_empty_corpus_fails_the_floor(tmp_path):
    """Fewer parsed files than ``min_files`` is an error: a wrong root must not read as 'no kernels'."""
    with pytest.raises(EmptyScanError):
        _find(tmp_path, min_files=1)


def test_module_str_constant_reads_plain_and_annotated_constants(tmp_path):
    """A module-level string by name, assigned plainly or with an annotation."""
    file = tmp_path / "m.py"
    file.write_text(_lines('HELPERS = "__device__ int h() { return 1; }"', 'TYPED: str = "typed"', 'USED = HELPERS + "x"'), encoding="utf-8")
    assert module_str_constant(file, "HELPERS") == "__device__ int h() { return 1; }"
    assert module_str_constant(file, "TYPED") == "typed"


@pytest.mark.parametrize("name", ["USED", "MISSING"])
def test_module_str_constant_names_the_file_and_constant_it_cannot_read(tmp_path, name):
    """A computed value and an absent name both raise ``KeyError`` with ``file::name``."""
    file = tmp_path / "m.py"
    file.write_text(_lines('HELPERS = "x"', 'USED = HELPERS + "y"'), encoding="utf-8")
    with pytest.raises(KeyError, match=name):
        module_str_constant(file, name)


# --- round 2026-11-16 (audit 53-T6) ---------------------------------------------------------------------------------------------------------------


def test_inline_rawkernel_argument_in_a_return_is_extracted(tmp_path):
    """53-T6: a source written inline in the constructor call, with no assignment, is keyed by the enclosing function."""
    body = 'import cupy as cp\n\ndef build():\n    return cp.RawKernel("""extern "C" __global__ void inl(float* x) { x[0] = 1; }""", "inl")\n'
    found = _find(_corpus(tmp_path, {"m.py": body}))
    assert list(found) == ["m.py::build"] and "void inl" in found["m.py::build"]


def test_inline_sources_of_every_constructor_kind(tmp_path):
    body = (
        "import cupy as cp\n\n"
        "def a():\n    return cp.RawModule(code='__global__ void ma(float* x) {}')\n\n"
        "def b():\n    return cp.RawKernel(code='__global__ void mb(float* x) {}', name='mb')\n\n"
        "def c():\n    helper(cp.RawKernel('__global__ void mc(float* x) {}', 'mc'))\n"
    )
    assert list(_find(_corpus(tmp_path, {"m.py": body}))) == ["m.py::a", "m.py::b", "m.py::c"]


def test_an_assigned_inline_source_is_not_extracted_twice(tmp_path):
    root = _corpus(tmp_path, {"m.py": 'import cupy as cp\nK = cp.RawKernel("__global__ void k(float* x) {}", "k")\n'})
    assert list(_find(root)) == ["m.py::K"]


def test_a_source_concatenated_from_module_constants_is_joined(tmp_path):
    """53-T6: `SRC = HEAD + BODY` is one kernel, not the half in HEAD."""
    body = "HEAD = '__global__ void parts(float* x) {'\nBODY = ' x[0] = 1; }'\nSRC = HEAD + BODY\n"
    found = _find(_corpus(tmp_path, {"m.py": body}))
    assert found["m.py::SRC"] == "__global__ void parts(float* x) { x[0] = 1; }"


OTHER = "__global__ void j(float* x) { x[0] = 2.0f; }"


@pytest.mark.parametrize(
    "rows, keys",
    [
        ([f'CACHE["k"] = cp.RawKernel("{KERNEL}", "k")', f'CACHE["j"] = "{OTHER}"'], ["CACHE[k]", "CACHE[j]"]),
        ([f'self.cache[n + 1] = "{KERNEL}"', f'self.cache[n] = "{OTHER}"'], ["cache[n + 1]", "cache[n]"]),
        ([f'A, B = "{KERNEL}", "{OTHER}"'], ["A", "B"]),
        ([f'A, B = make("{KERNEL}", "{OTHER}")'], ["A", "A#2"]),
        ([f'CACHE["k"] = self.k = K = "{KERNEL}"', f'CACHE["j"] = self.j = "{OTHER}"'], ["K", "j"]),
        ([f'use(K := "{KERNEL}")', f'use("{OTHER}")'], ["K", "<module>"]),
        (["def one():", f'    return "{KERNEL}"', f'def two(src="{OTHER}"):', "    return src"], ["one", "two"]),
        (["def both():", f'    return ["{KERNEL}", "{OTHER}"]'], ["both", "both#2"]),
        ([f'for src in ("{KERNEL}", "{OTHER}"):', "    use(src)"], ["<module>", "<module>#2"]),
    ],
)
def test_a_kernel_is_read_wherever_it_is_written(tmp_path, rows, keys):
    assert _find(_corpus(tmp_path, {"m.py": _lines(*rows)})) == dict(zip((f"m.py::{key}" for key in keys), (KERNEL, OTHER)))


def test_a_kernel_put_together_from_parts_keeps_a_hole_for_each_unknown_one(tmp_path):
    text = _lines("def make(name, kind):", '    return "__global__ void " + name + f"({kind}* x) {{" + " x[0] = 1; }"')
    hole = "{__FSTRING__}"
    assert _find(_corpus(tmp_path, {"m.py": text})) == {"m.py::make": f"__global__ void {hole}({hole}* x) {{ x[0] = 1; }}"}


@pytest.mark.parametrize(
    "row",
    [
        f'"""{KERNEL}"""',
        'raise ValueError("no __global__ void function in the text; {found}")',
        'found = [m for m in re.finditer(r"__global__\\s+void\\s+(\\w+)\\s*\\{", text)] if "__global__" in text else []',
        'check("__global__ void k(float* x);")',
        'print("__global__ void k({REAL}* x)")',
    ],
)
def test_text_about_a_kernel_is_no_kernel(tmp_path, row):
    """A string in a statement that assigns nothing counts only when it holds a kernel with its body."""
    assert _find(_corpus(tmp_path, {"m.py": _lines("def f(text):", "    x = 1", "    " + row.replace("found = ", "return "))})) == {}


def test_a_concatenation_with_an_unresolvable_name_keeps_the_literals_it_has(tmp_path):
    body = "SRC = '__global__ void parts(float* x) {' + other_module.TAIL\n"
    assert _find(_corpus(tmp_path, {"m.py": body})) == {"m.py::SRC": "__global__ void parts(float* x) {"}


HEAD_ROW = 'H = "#define N 3\\n"'


@pytest.mark.parametrize(
    ("expression", "sources"),
    [
        (f'H + "{KERNEL}"', ["#define N 3\n" + KERNEL]),
        (f'helpers() + "{KERNEL}"', [KERNEL]),
        (f'H + helpers() + "#define M 4\\n" + "{KERNEL}"', ["#define M 4\n" + KERNEL]),
        (f'"{KERNEL}" + helpers()', [KERNEL]),
        (f'"{KERNEL}" + helpers() + "{OTHER}"', [KERNEL, OTHER]),
        (f'"{KERNEL}" + "{OTHER}"', [KERNEL + OTHER]),
        ('"\\n".join([H, "__global__ void k(int n) {", "  int a = n;", "}"])', ["#define N 3\n\n__global__ void k(int n) {\n  int a = n;\n}"]),
        ('"\\n".join(["__global__ void k(int n) {", body, "}"])', ["__global__ void k(int n) {\n{__FSTRING__}\n}"]),
        (f'["{KERNEL}"] + ["{OTHER}"]', [KERNEL, OTHER]),
        (
            'f"__global__ __launch_bounds__(128) void {name}(int* x) {{ {body} }}"',
            ["__global__ __launch_bounds__(128) void {__FSTRING__}(int* x) { {__FSTRING__} }"],
        ),
    ],
)
def test_the_parts_of_a_kernel_are_joined_as_far_as_they_are_known(tmp_path, expression, sources):
    found = _find(_corpus(tmp_path, {"m.py": _lines(HEAD_ROW, "def f(cp, name, body, helpers):", f"    return cp.RawKernel({expression})")}))
    assert list(found.values()) == sources


def test_an_assigned_join_is_one_source(tmp_path):
    row = 'SRC = "\\n".join(["__global__ void k(int n) {", "  int a = n;", "}"])'
    assert _find(_corpus(tmp_path, {"m.py": _lines(row)})) == {"m.py::SRC": "__global__ void k(int n) {\n  int a = n;\n}"}


@pytest.mark.parametrize(
    "expression",
    [
        'f"no `__global__ void {name}` in the source: expected `__global__ void {name}(...) {{`"',
        're.search(r"__global__[^{]*{", body)',
        '"__global__ void k(int n) {"',
        '"write __global__ in front {like so}"',
        '"__global__ " + "a ( " * 9',
    ],
)
def test_a_message_or_a_pattern_is_no_kernel(tmp_path, expression):
    assert _find(_corpus(tmp_path, {"m.py": _lines("def f(name, body):", f"    return {expression}")})) == {}


def test_a_long_text_without_a_kernel_is_read_in_a_moment(tmp_path):
    """No nested repetition: a pattern that tries every way to split this text does not come to an end."""
    text = "__global__ " + "a () " * 20_000
    assert _find(_corpus(tmp_path, {"m.py": _lines("def f():", f'    return "{text}"')})) == {}
