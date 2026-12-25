# R3: the GPU, numba, pandas, polars and machine learning gates

Reviewed at ba2919a against 9c77ed4 (its source exported to `audit_R/scratch/R3/old`). Every sample below was run in both versions: `audit_R/scratch/R3/final.py` and `final2.py` hold them as they stand here, `p1.py` to
`p29.py` the wider probes; `bash cmp.sh <probe>` runs one in both versions. "old" is 9c77ed4, "new" is ba2919a. The gates of the slice were also run in both versions over 30 chunks of the consumer copies
(mlframe_00 to 19, pyutilz_00 and 01, finance_00, social_00 and 01, autopsia_00 to 04; `corpus_run.py`, `cdiff.py`). Line numbers are those of `review/src/py_ci_shared`.

25 findings: 2 P1, 11 P2, 12 P3. 18 of them are regressions of this branch (R3-18 of the documentation only).

## P1

### R3-1 (P1, no regression): a fallback import of njit switches two numba gates off for the whole file
`njit_fastmath_nan.py:76` and `njit_unsupported_calls.py:59` ask `aliases.qualified_name(...)` and want a target that starts with `numba.`. `qualified_name` gives the LAST import of a name, so after
`try: from numba import njit` / `except ImportError: from mlframe._numba_fallback import njit` the decorator is `mlframe._numba_fallback.njit` and no kernel of the file is judged. Nothing says so.
- Sample: `import numpy as np` / `try:` `from numba import njit` / `except ImportError:` `from ._compat import njit` / `@njit(fastmath=True)` / `def foo(x): return np.isnan(x)`.
- Observed: `njit-fastmath-nan` 0 findings, with `njit = None` in the `except` 1. The same for `np.median(x)` and `njit-unsupported-call`: 0 against 1. Both versions.
- Measured on the consumers (`fallback_files.py`, `fallback_mutate.py`): 21 files of mlframe and pyutilz have this import (`mlframe_00/src/mlframe/data/synthetic.py:36`, `mlframe_01/src/mlframe/feature_engineering/basic.py:27`,
  `mlframe_03/src/mlframe/feature_selection/filters/_hermite_fe_mi.py`, `pyutilz_00/src/pyutilz/core/pythonlib/numerics.py:82` ...) with 57 njit kernels, 21 of them with `fastmath=`. With `np.median` and `np.isnan` put into
  every one of these kernels (copies in my scratch folder) both gates report 0; the same files without the fallback import give 21 and 57 findings. Today none of the 57 holds such a call.
- Impact: the two gates vouch for 57 kernels of the consumers' main source that they never looked at.
- Fix: `ImportAliases.qualified_names` (all targets of a name); the docstring of `_core/aliases.py` asks for it in this very case ("a gate that bans a target asks `qualified_names`"). A canary with the fallback import for both gates.

- **Disposition:** RESOLVED in b4f3f73. Fixed; the commit says how.

### R3-25 (P1, REGRESSION, false positive that autopsia meets at one line): an attribute of another package's object is called "never written"
`code_audit/provenance_flow.py:197` compares the name of `getattr(o, "k", default)` with every attribute that the tree gives to any object (`fields.given`); the old rule compared it with dictionary keys. Whose object `o` is, is not asked.
- Sample: `a.py`: `class Entry:` / `def __init__(self, name): self.module_name = name`; `b.py`: `def f(prov): return f"no cap for {getattr(prov, 'model_name', prov)!r}"`. `scan_record_field_flow`: old 0, new 1
  ("'model_name' is read with a default but nothing in this tree writes it -- the default wins on every run ... Did you mean 'module_name'?"). The same for CatBoost's `best_iteration_` beside `self.best_iteration = n` and
  LightGBM's `feature_name_` beside `self.feature_names = n` (`final3.py`): old 0, new 1 each.
- Expected: 0. The tree cannot know what a foreign object has; here the statement "the default wins on every run" is wrong.
- The consumer: the whole autopsia copy with the arguments of its own meta-test (`tests/test_meta/test_shared_code_audit_rules.py:606`; `prov_aut.py`): old 14 findings, new 5. Four are in both, one is new:
  `autopsia/ingest/extract_windowing.py:46`, the line of the sample. `prov` is a provider of pyutilz, and `pyutilz/llm/openai_compat.py:112` says `self.model_name = model`.
- Impact: `test_no_new_field_read_but_never_written` of autopsia turns red on a right line after the update, and "What to do: refresh the baseline" (CHANGELOG line 61) would bury the wrong verdict there. On the whole the rule got better: over the source of
  mlframe (chunks 00 to 08 as one tree, `prov_src.py`) 117 findings became 15; five of the 15 are new, and two of these name methods of CatBoost models (`src/mlframe/training/_oof_round_budget.py:31` `get_best_iteration`,
  `_training_loop_cb_utils.py:90` `get_param`), three more are attributes of scikit-learn and LightGBM objects that the old version reported too. mlframe has no meta-test for this scanner in the copies.
- Fix: judge a `getattr` only when its object is one of ours. `_receivers_defined_in_tree` of `getattr_unknown_attribute.py:153` knows these objects (`self`, a name bound to a class of the tree); stay silent for all others, as for a
  mapping that is filled outside. A test with `prov` above beside `self.module_name`.

- **Disposition:** RESOLVED in 1b1af82. Fixed; the commit says how.

## P2

### R3-2 (P2, REGRESSION, miss): cupy handed out by a project module is no longer device work
`gpu_timing_sync.py:180` (`qualified = aliases.qualified_name(node.func) or name`) and `cuda_device_idioms.py:72` judge the resolved name alone. `from ._facade import cupy` resolves to `._facade.cupy.matmul`, whose root is no GPU module.
- Sample A: `import time` / `from ._facade import cupy` / `def f(x, y):` `t0 = time.perf_counter()` / `z = cupy.matmul(x, y)` / `dt = time.perf_counter() - t0` / `return z, dt`. old 1 (`times cupy.matmul() with no device synchronize`), new 0.
- Sample B: the same with `try: import cupy as cp` / `except ImportError: import numpy as cp` and `cp.matmul(x, y)`: old 1, new 0 (the last import wins).
- Sample C: `from ._gpu import cp` / `def f(x): return cp.power(x, 2) + cp.sort(x, axis=0)`: old 2 (`cuda-cupy-small-power`, `cuda-direct-device-sort`), new 0.
- Expected: the findings of `import cupy as cp`. The docstring of the timing gate says "a callee whose dotted name is rooted at `cuda`, `cupy`, `cp`".
- Impact: mlframe hands cupy out like this (`src/mlframe/feature_selection/filters/_batch_mi_noise_gate_screen_v1.py:12`, `batch_mi_noise_gate_gpu.py:60`: `from ._batch_mi_noise_gate_kernels import (cupy, ...)`), so an unsynchronised
  timing written there passes now. No finding of today is lost.
- Fix: judge every name of `aliases.qualified_names(node.func)` and the spelled name; in `cuda_device_idioms` compare the last part of the module path (`module.rpartition(".")[2] in _ARRAY_MODULES`).
  `cuda_fallback_logged` has the same hole in both versions: `cp` stands in `DEFAULT_GPU_MODULES`, but `from ._compat import cp` is not seen.

- **Disposition:** RESOLVED in 4e65ea7. Fixed; the commit says how.

### R3-3 (P2, REGRESSION, miss): a Series behind a name is taken for Python lists, but pandas copies it
`pandas_frame_copy_default.py:154` (`_no_array`): line 161 follows a name to `pd.Series([1.0] * n)` and calls the frame free of arrays.
- Sample: `import pandas as pd` / `def f(n):` `ser = pd.Series([1.0] * n)` / `return pd.DataFrame({'x': ser})`: old 1, new 0. The same for `cols = {'x': pd.Series([1.0] * n)}` / `pd.DataFrame(cols)`.
- What pandas does (3.0.3, the harness `_peak` of `tests/test_pandas_frame_gate_against_pandas.py`): peak 1.02 of the data by default, 0.04 with `copy=False`. With 1M rows 8.2 MB are allocated and no memory is shared; with
  `copy=False` 0.0 MB and shared memory (`pandas_series.py`, `pandas_str.py`; numbers and `dtype=object`; text in the new `str` dtype lies in arrow and is copied in neither case). The gate, its docstring and CHANGELOG line 54 say
  that `copy=False` saves nothing here. It is true only for a Series that is built in the call itself.
- Impact: a frame over number columns that exist already doubles the memory of the step unseen, the case the gate was made for. In the consumer copies 9 of the 280 dropped sites hold a Series behind a name: six hold text, one
  400 categories, two `dtype='object'` of five rows (mlframe `tests/feature_selection/mrmr/core/test_mrmr_cov_sweep_four_paths.py:366` and `:384`), so nothing of size is lost there today. The test that compares the gate with pandas has only the
  Series in the call among its `FORMS`.
- Fix: accept a `pandas.Series(<list>)` call only where it stands in the frame's own argument, not behind a name (`_always`) nor in a dict behind a name; add both forms to `FORMS`.

- **Disposition:** RESOLVED in 1883182. Fixed; the commit says how.

### R3-4 (P2, REGRESSION, miss): a defaulted read is its own proof that the field is written
`code_audit/provenance_flow.py:110` counts every keyword name as a way to give the field (`found.named.update(keyword.arg ...)`), line 121 every `o.k = ...`, also when the value is the very read that the rule judges.
- Sample: `save.py`: `def save(t, v): t['mechanism_modalities'] = v`; `load.py`: `def load(raw): return Record(mechanism_modality=raw.get('mechanism_modality', ''))`. `scan_record_field_flow`: old 1
  (`'mechanism_modality' is read with a default but nothing in this tree writes it`), new 0. The same for `dict(mechanism_modality=raw.get('mechanism_modality', ''))` and `self.mechanism_modality = raw.get('mechanism_modality', '')`.
  `modality = raw.get('mechanism_modality', '')` is reported in both.
- Expected: 1. No producer writes the key; the keyword hands the default on. This is the defect of the module's own story, in its most usual spelling (an adapter that fills a record).
- Impact: over the whole autopsia copy (3,600 files) 86 keys are read like this. All of them have another witness today, so no finding is lost there now; the next misspelt key of an adapter is.
- Fix: in `_collect` leave out a keyword (and an attribute store) whose value holds a defaulted read of the same key, that is, whose key constant is in `asked`. `test_record_field_flow_knows_every_way_to_give_a_field` needs the
  form among `_ONLY_ASKS`.

- **Disposition:** RESOLVED in 1b1af82. Fixed; the commit says how.

### R3-5 (P2, REGRESSION, false positive): a comparison of two dtypes is reported as a comparison of columns
`polars_null_equality.py:64` (`_LEAVES_POLARS`) has no `schema` / `collect_schema`, and line 118 tests it for called methods alone, so `left.schema["key"]` counts as a column of a frame.
- Sample: `import polars as pl` / `def f(path):` `left = pl.read_parquet(path)` / `right = pl.read_parquet(path + '2')` / `if left.schema['key'] != right.schema['key']: raise TypeError('key')`: old 0, new 1 (`polars-null-propagating-eq`:
  "drops rows where either side is null"). The same for `left.collect_schema()['key'] == right.collect_schema()['key']` on two `scan_parquet`. `pl.read_parquet_schema(path)['a'] == pl.read_parquet_schema(path2)['b']` is reported in both.
- Expected: 0. A `DataType` has no nulls; the proposed `eq_missing` does not exist there.
- Impact: the usual check of the key types before a join is told to use a method that a dtype does not have (a warning by default, a failure with `advisory=False`).
- Fix: `schema`, `collect_schema`, `dtypes` as links that leave polars, for an `ast.Attribute` as for a call, and the functions `read_*_schema`.

- **Disposition:** RESOLVED in bcb6e22. Fixed; the commit says how.

### R3-6 (P2, REGRESSION, false positive): `== value` "is always null" although value is a parameter or a loop variable
`polars_null_equality.py:185` (`_single_assignments`) counts only what `name_bindings` gives, so one `value = None` beside a parameter, a loop, `with`, `except`, `case` or comprehension target passes for the only binding.
- Sample: `import polars as pl` / `def f(df, value):` `if value == '': value = None` / `return df.filter(pl.col('a') == value)`: old 0, new 1 (`polars-compare-none`: "`pl.col('a') == value` is always null").
- Also old 0, new 1: `value = None` / `for value in xs: df = df.filter(pl.col('a') == value)`; `[df.filter(pl.col('a') == value) for value in xs]` below `value = None`; `vals = [None, 1]` / `vals.remove(None)` / `pl.col('a').is_in(vals)`.
- Expected: 0; in the first sample the comparison is null for the empty string alone.
- Impact: "is always null" is wrong for code that filters by an argument, and the advice (`is_null()`) would break it.
- Fix: `ImportAliases.from_tree(tree, scoped=True).value_of(name)`, which knows parameters and every other target; `_core.shared_helpers.constant_of` rests on it. For `is_in` a list that is only read.

- **Disposition:** RESOLVED in bcb6e22. Fixed; the commit says how.

### R3-7 (P2, REGRESSION, miss): an unguarded global index is no longer found in five usual spellings
`numba_cuda_kernels.py:208` (`_is_grid_sum`) wants every part of `blockIdx.x * blockDim.x + threadIdx.x` from `_names_made_of`, and line 346 there reads `ast.Assign` with one plain target only.
- Sample, in `@cuda.jit` / `def k(x, out, acc, n):`: `tid, bid, bs = cuda.threadIdx.x, cuda.blockIdx.x, cuda.blockDim.x` / `i = bid * bs + tid` / `out[i] = x[i]`: old 2 (`numba-cuda-unguarded-grid-index` for `x` and `out`), new 0.
- Also old 2, new 0: `tid: int = cuda.threadIdx.x` / `bid: int = cuda.blockIdx.x` / `i = bid * cuda.blockDim.x + tid`; `i = np.int64(cuda.blockIdx.x) * cuda.blockDim.x + cuda.threadIdx.x`; the same with `int(...)`;
  `i = (cuda.blockIdx.x + 1) * cuda.blockDim.x - 1 - cuda.threadIdx.x`. With plain assignments one by one: 2 in both.
- Impact: the grid is rounded up to whole blocks, so the tail threads write past the array: the defect this rule exists for, silent for tuple assignment (the usual first line of a kernel) and for the 64-bit cast that other gates ask for.
- Fix: `_core.shared_helpers.assigned_names` in `_names_made_of`; in `_is_made_of` (line 360) let `int(...)`, `np.int32`, `np.int64` and `np.uint32` through to their argument; `ast.Sub` beside `ast.Add` in `_is_grid_sum`.

- **Disposition:** RESOLVED in d2307b7. Fixed; the commit says how.

### R3-8 (P2, REGRESSION, false positive): one thread per block is reported as an unsynchronised update
`numba_cuda_kernels.py:298`: `if _has_return(stmt): exits = (*exits, stmt.test)` records the test whichever arm returns, and line 492 asks what is left over as if the body had returned.
- Sample: `tid = cuda.threadIdx.x` / `if tid == 0:` `v = 1` / `else:` `return` / `acc[0] += v`: old 0, new 1 (`numba-cuda-unsynchronised-rmw`). Also `if tid >= cuda.blockDim.x - 1: acc[0] += 1` (the last thread): old 0, new 1.
- Expected: 0, as for the same guard spelled `if tid == 0: acc[0] += v` or `if tid != 0: return`, which the rule accepts.
- Impact: the rule is hard ("sound by construction"); correct kernels turn a consumer's CI red.
- Fix: keep in `_Ctx.exits` which arm returns and call `picks_threads(test, left_over=<the body returns>)`; let `>=` / `>` against `blockDim.x - 1` count as one thread in `_lets_many_through`.

- **Disposition:** RESOLVED in d2307b7. Fixed; the commit says how.

### R3-9 (P2, REGRESSION, wrong text): a kernel behind a known header constant gets a placeholder and is then not analysed
`cuda_kernel_sources.py:162` (`text = _text(whole)`) never uses `_concatenation(value, consts)`, which the assigned form uses at line 143.
- Sample: `H = "#define N 3\n"` / `def f(cp):` / `return cp.RawKernel(H + "__global__ void b(int* x) { x[0] = 1; }", "b")`: old `__global__ void b(int* x) { x[0] = 1; }`, new `{__FSTRING__}__global__ void b(int* x) { x[0] = 1; }`.
  The assigned form `S = H + "..."` gives `#define N 3\n__global__ void b(...)` in both.
- Follow-up run (`p28.py`, a stub in place of clang-tidy): `python -m py_ci_shared.cuda_clang_tidy` on this file says `SKIPPED, unresolved placeholder(s) __FSTRING__`, "0 kernel(s) checked, 1 skipped", exit code 0; the old
  version checks the kernel ("1 kernel(s) checked, 0 skipped"). Filled in by a consumer the placeholder makes one C word (`X__global__`).
- Expected: `#define N 3\n__global__ ...`; the docstring says "a concatenation whose operands are string literals and module-level string constants is one source: the operands are joined".
- Fix: `_concatenation(whole, consts)` first in `_other_sources`; for an operand that cannot be read in front of the kernel keep the literals alone, as the assigned form does.

- **Disposition:** RESOLVED in 3219fe2. Fixed; the commit says how.

### R3-10 (P2, REGRESSION, miss): the arm WITH numba ends in raise, and the untested fallback is forgiven
`njit_twin_untested.py:184` (`_refuses`) returns `any(arm and isinstance(arm[-1], ast.Raise) for arm in arms)`, for either arm.
- Sample: with `from numba import njit`, `HAS_NUMBA = True` and a kernel `_k`: `def f(x, kind):` `if HAS_NUMBA:` (`if kind == 'a': return _k(x)` / `if kind == 'b': return _k(-x)` / `raise ValueError(kind)`) `else:`
  (`if kind == 'a': return sum(x)` / `return -sum(x)`): old 1 (`njit-flag-fallback-untested`), new 0. Also `if HAS_NUMBA:` (`if x.ndim == 1: return _k(x)` / `raise ValueError('ndim')`) followed by `return sum(x)`: old 1, new 0.
- Expected: 1. The docstring and the CHANGELOG speak of "a function that raises when numba is missing"; here the second implementation is there and untested.
- Impact: every dispatcher that ends in `raise ValueError(<unknown kind>)` loses the obligation. In the consumer copies the two arms that end in `raise` today do refuse, so nothing is lost there now.
- Fix: look at the arm that runs without numba only (`if not FLAG` body, `if FLAG` orelse), and let it count as a refusal only when nothing in it returns a value before the `raise`.

- **Disposition:** RESOLVED in b4f3f73. Fixed; the commit says how.

### R3-11 (P2, no regression, false positive): `.get()` and `float()` wait for the device, but do not end the timed region
`gpu_timing_sync.py:212`: `_IMPLICIT_SYNC_METHODS` has `cpu`, `item`, `numpy`, `tolist`, not cupy's own `get`; `float(...)` of a device value is not known either.
- Sample: `import cupy as cp, time` / `t0 = time.perf_counter()` / `z = cp.matmul(x, y).get()` / `dt = time.perf_counter() - t0`: 1 finding in both versions ("times cp.matmul() with no device synchronize before the timer stop").
  The same for `z = float(cp.matmul(x, y).sum())`.
- Expected: 0. Both copy to the host and return after the device has finished; `cp.asnumpy(...)` and `.item()` are accepted for that reason.
- Impact: the most usual way to end a cupy measurement is reported by a hard gate.
- Fix: `get` without arguments (or with `stream=`/`blocking=`) on a value that `_gpu_call_name` knows, so `dict.get(k)` does not count; `float`, `int`, `bool` around such a value.

- **Disposition:** RESOLVED in 4e65ea7. Fixed; the commit says how.

### R3-12 (P2, REGRESSION, false positive): a chosen column, or a count, is taken for a mask of surviving rows
`survivorship_scoring.py:96` calls every subscript a mask that mentions a name computed from `isfinite`, whatever the name holds and on whichever axis it stands.
- Sample: `import numpy as np` / `def f(Y, P, scores):` `best = int(np.nanargmin(np.where(np.isfinite(scores), scores, np.nan)))` / `return rmse(Y[:, best], P[:, best])`: old 0, new 1 (`rmse(... [(:, best)])`). Also
  `n = int(np.isfinite(p).sum())` / `rmse(y[:n], p[:n])`: old 0, new 1.
- Expected: 0 for the first: one column is chosen and all of its rows are scored. The docstring speaks of "arguments indexed by a mask derived from isfinite".
- Impact: choosing the best candidate and scoring it is everyday code, and the gate is hard.
- Fix: judge the index of the first axis only, and only when it is a mask itself: a name of `masks` or an expression over `isfinite`, `&`, `|`, `~`; a name bound to `int(...)`, `.sum()`, `argmin`, `argmax` is none.

- **Disposition:** RESOLVED in 188932d. Fixed; the commit says how.

## P3

### R3-13 (P3, REGRESSION, both directions): a function known by its name is now known by the name its module gives it, and by that alone
`_core/aliases.py:218` (`called`) returns the last part of the LAST import target. A wrapper that a file imports under the known name is lost in every gate that moved from the spelled name to `called`.
- Samples, all run: `from ._jit import cached_njit as njit` with a `parallel=True` kernel reached from a `ThreadPoolExecutor` (`nested_numba_parallel_guard`: old 1, new 0) and with `foo` / `foo_py` or a `HAS_NUMBA` branch
  (`njit_twin_untested`: old 1, new 0); `from ._pools import DaemonThreadPool as ThreadPoolExecutor` (old 1, new 0); `from .metrics import fast_rmse as rmse` (`survivorship_scoring`: old 1, new 0); `from ._sort import
  stable_argsort as argsort` (`ordinal_rank_scatter`: old 1, new 0); `from ._alloc import aligned_zeros as zeros` (`oof_buffer_zero_init`: old 1, new 0). In the other direction `from ._guard import kernel_entry as
  parallel_kernel_entry` (`nested_numba_parallel_guard`: old 0, new 1) and `from ._fast import fast_isnan as isnan` (`nan_admitted_by_reject_guard`: old 0, new 1).
  `try: from numba import njit` / `except ImportError: from ._compat import noop as njit` is lost too (old 1, new 0), because only the last import counts.
- Consumers: one such import for a known name (mlframe `tests/metrics/regression/test_mape_nan_propagation.py:13`), no verdict changed.
- Fix: a set in place of one name, `{spelled name, last part of every target}`, and the gates test `names & KNOWN`; the helper has about 30 call sites in the slice and in `_core`.

- **Disposition:** RESOLVED in 326274b. Fixed; the commit says how.

### R3-14 (P3, REGRESSION): a message, a regular expression or the first line of a joined list is extracted as a kernel
`cuda_kernel_sources.py:52` (`_DEFINITION`) wants `__global__`, then a `{`, with no parameter list and no body.
- Samples, each old 0, new 1: `raise ValueError(f"no `__global__ void {n}` in the source: expected `__global__ void {n}(...) {{`")`; `re.search(r"__global__[^{]*{", t)`;
  `return "\n".join(["__global__ void k(int n) {", "  int a = n;", "}"])` (the text is its first line alone).
- Impact: an offline compile check that builds what it is given fails on text that is no kernel. No consumer file is hit today.
- Fix: require `__global__ ... name(...)` followed by `{` and a balanced `}`; join the literals of `"\n".join([...])` or leave the list out.

- **Disposition:** RESOLVED in 3219fe2. Fixed; the commit says how.

### R3-15 (P3, REGRESSION, speed): a text with many "select" and no "from" makes the record field scanner quadratic
`code_audit/provenance_flow.py:49`: `\bselect\b.+\bfrom\b` with DOTALL searches to the end of the text again from each `select`.
- Sample: one string constant `"select one thing; " * 6000` (108 KB) in a file: new 21.65 s, old 0.05 s. In the consumers: `social_00/upwork/new_modelling/old_modellling.py:4` (a text of 419,798 characters with 150 `select`) costs 1.56 s.
- Fix: two linear searches, the first `\bselect\b` and then `\bfrom\b` behind it.

- **Disposition:** RESOLVED in 1b1af82. Fixed; the commit says how.

### R3-16 (P3, REGRESSION, false positive): a marker in a later line of a C block comment is no longer read
`_core/markers.py:74` (`_comment`) looks at each line alone, and only a line that holds `//` or `/*` can hold a marker.
- Sample: in a kernel with a halving loop `/* The block is a power of two.` / `pow2-ok: host rounds up */` (`cuda_tree_reduction_block`): old 0, new 1. In a kernel with a strided read `/* The matrix is small.` /
  `coalescing-ok: small matrix that sits in cache */` (`cuda_coalesced_reads`): old 0, new 1. `/* pow2-ok: host rounds` / `up to a power of two */` directly above the kernel is read in neither version, though the docstring allows the marker "alone above it".
- Impact: a reviewed kernel turns red. No consumer kernel of the copies has the form.
- Fix: for `comment="//"` find the comments of the whole text once (as `_TOKEN` of `cuda_kernel_integer_width` does) and give each of their lines, without a leading `*`, to `_pattern`; `_candidates` then walks over them.

- **Disposition:** RESOLVED in 5b246dd. Fixed; the commit says how.

### R3-17 (P3, REGRESSION, false positive): `__launch_bounds__(128u, 4u)` is reported, `(128, 4)` is portable
`cuda_launch_bounds_literal.py:65`: the first number is taken as `\w+` and tested with `isdigit()`, so `128u` counts as "threads are not a literal". The `u` is taken off the second number alone.
- Sample: `__global__ void __launch_bounds__(128u, 4u) k(int* x) { x[0] = 1; }`: old 0, new 1; `(128, 4)`: 0 in both.
- Fix: `(\w+?)[uU]?` for the first number, or `threads.rstrip("uU")` before `isdigit()`.

- **Disposition:** RESOLVED in 5b246dd. Fixed; the commit says how.

### R3-18 (P3, regression of the documentation): the docstring of `cuda_device_idioms` denies what the gate does
`cuda_device_idioms.py`, first rule: "A name, a call (`launch_device_id()`) or `get_current_device()` is not reported". `DEV = 0` / `cp.cuda.Device(DEV)`: old 0, new 1, and `tests/test_cuda_device_idioms.py:75` pins it (`card = 0`).
- Impact: whoever follows the docstring gets a red gate. CHANGELOG line 38 names the keyword (`Device(device=0)`) but not the name.
- Fix: say in the docstring and the CHANGELOG that a name bound once to a literal counts.

- **Disposition:** RESOLVED in 4e65ea7. Fixed; the commit says how.

### R3-19 (P3, no regression, false positive): bounds that are not `if` with `return` do not count in `numba_cuda_kernels`
`numba-cuda-unguarded-grid-index` is reported in both versions for `i = min(cuda.grid(1), n - 1)` / `out[i] = x[i]`, for `i = cuda.grid(1) % n`, for `if i >= n: continue` in a loop, for `if i >= n: break`, and for `if i >= n: raise IndexError`
(2 findings each). The docstring lists the bounds it knows, but also says "every one is sound by construction ... where the code could be right for a reason the AST cannot see, the rule stays silent".
- Fix: `_has_return` (line 262) also takes `Continue`, `Break`, `Raise`; a `min(...)` or `% ...` around the global index bounds it. Otherwise take the promise out of the docstring.

- **Disposition:** RESOLVED in d2307b7. Fixed; the commit says how.

### R3-20 (P3, no regression, false positive): `int tid; tid = threadIdx.x;` is not known as the thread index
`cuda_warp_intrinsics`: `int tid; tid = threadIdx.x; if ((tid >> 5) == 0) { b = __shfl_down_sync(0xffffffffu, b, 1); }` and `#define TID threadIdx.x` with `(TID >> 5) == 0` are reported (`cuda-full-mask-in-divergent-branch`) in both versions;
`int tid = threadIdx.x;` is quiet in the new one. The docstring promises warp-uniform "on a variable that still holds exactly `threadIdx.x`".
- Fix: take the plain assignment to a variable declared before, and expand object-like macros of the kernel before the walk.

- **Disposition:** RESOLVED in 5b246dd. Fixed; the commit says how.

### R3-21 (P3, no regression, false positive): a kernel-local array counts as global memory
`cuda_coalesced_reads.py:235`: `float loc[8]; ... o[tid] = loc[tid * K];` gives `cuda-strided-row-read` ("indexes a global array") in both versions. Arrays declared in the kernel body live in registers or local memory.
- Fix: blank the arrays declared in the body, as the `__shared__` ones are (`_SHARED_DECL_RE`, line 174).

- **Disposition:** RESOLVED in 5b246dd. Fixed; the commit says how.

### R3-22 (P3, no regression, false positive): a block size that changes is called a literal
`cuda_launch_geometry.py:67` (`_bindings`) counts assignments alone. Reported (`cuda-literal-block-size`) in both versions: `b = 64` / `b *= width(x)` / `k((n,), (b,), (x,))`; `b = 64` / `for b in cands(x): k((n,), (b,), (x,))`;
`B = 256` above `def f(x, n, B): k((n,), (B,), (x,))`. The docstring says "Not reported: ... any name bound more than once".
- Fix: `ImportAliases.from_tree(tree, scoped=True).value_of(name)`, as `cuda_grid_caps` does it since this branch.

- **Disposition:** RESOLVED in 5b246dd. Fixed; the commit says how.

### R3-23 (P3, no regression, silent pass): the marker of another statement covers a whole `async for` or `match`
`cuda_memory_share_gates.py:73` (`_statement_spans`) leaves `ast.AsyncFor`, `ast.AsyncWith` and `ast.Match` out of its list of blocks, so a line of their head or of a test inside takes the span of the whole block.
- Sample: `async def f(free, xs):` `async for x in xs:` `a = 1  # share-ok: a pool limit` / `if x > free * 0.5:` `b = 2`: 0 in both versions; the same with a plain `for`: 1.
- Fix: `own_lines(stmt)` of `_core.markers` for the span of a block (its head only).

- **Disposition:** RESOLVED in 5b246dd. Fixed; the commit says how.

### R3-24 (P3, REGRESSION, crash): the pandas gate dies with RecursionError on a long sum
`pandas_frame_copy_default.py:154` (`_no_array`, `_is_list`, `_always`) goes down an expression one call per term.
- Sample (`p29.py`): `v = [1] + [1] + ...` / `pd.DataFrame(v)` with 496 terms, `pd.DataFrame(a + a + ...)` with 493, `a1 = a0`, `a2 = a1` ... up to 249 names: new `RecursionError: maximum recursion depth exceeded`; old no error up to 1,500.
- Impact: one generated file stops the gate for the whole repository. Rare; no file of the consumer copies does it.
- Fix: walk a `+` chain and a chain of names in a loop with a list of open nodes, as `polars_null_equality` does since this branch (`_MOST_LINKS`), and answer "not known" (report) beyond the limit.

- **Disposition:** RESOLVED in 1883182. Fixed; the commit says how.

## What was attacked and held
- Warp and barrier gates (22 forms), kernel sources (50 forms: return, default, yield, dict, tuple, walrus, templates; BOM, CRLF, docstrings), coalesced reads (21 forms; the 3 new consumer hits are true), hardware literals (44 forms),
  launch geometry with tuple constants, launch bounds with a third argument, `double const*`, const and atomic markers, grid caps through locals and constants, block slack under an import alias.
- The gates with small changes (floating types, NVRTC headers, wide loads, kernel names, kernel factories, residency, memory shares, parity tests, sweep tolerances, unsupported njit calls): markers on the line, in the call, directly above, without a
  reason; CRLF; tuple and annotated constants. The new verdicts are right except R3-23.
- GPU timing: `import cupy as xp`, `from cupy import matmul as mm`, an aliased `synchronize`, kernel objects (26 forms). Device idioms: float exponents, a positional axis, numpy handed in as `xp`.
- numba: nested parallel guard (22 forms), seeds, fastmath and NaN under aliases; the new twin finding `_residual_audit_moments.py:15` is true and the two dropped ones (`wavelet_dwt.py:364`, `rank_correlation.py:211`) raise ImportError first; five new ones in autopsia (`from numba import njit as _njit`,
  `eliminate.py:280` ...) are real second implementations.
- Machine learning: `ml_api_contracts` (32 forms), renamed `KFold`, walrus and tuple targets in the OOF gate; the 7 new `ordinal_rank_scatter` hits in mlframe and the 4 new `caller_frame_mutation` hits are true.
- `record_field_flow`: the findings it dropped in mlframe and pyutilz were false (attributes of our own classes, keys of others); its tests can fail in both directions. What it reports anew: R3-25.
- `pandas_frame_copy_default`: 280 dropped sites in the consumer copies; 271 have no Series behind a name, and the ones opened are Python lists.
- `new-gate` (`_scaffold`): every refusal comes before the first write (read; its test covers four files).
- Odd but valid files, every gate of the slice in both versions (`odd_run.py`): an empty file, BOM with CRLF, form feeds, sums of 700 texts or names, 350 chained calls, 700 `elif`, 18 nested blocks, a ring of names, a line of
  300 KB, unbalanced braces in a kernel text, a surrogate, `match`, `except*`: no crash except R3-24. Syntax that the interpreter does not know (`type A[T]` on 3.11) is refused by name (`UnparsedFilesError`).
- Speed on one large file per gate (4,000 names, kernels or calls): new about equal to old, except R3-15.
- 345 tests in the 21 changed test files of the slice, scanned for tests without a check, with checks in a possibly empty loop, or that compare a thing with itself: none.

## Not reached
- Not read, only scanned as above: `tests/test_cuda_barrier_divergence.py`, `test_cuda_clang_tidy.py`, `test_cuda_coalesced_reads.py`, `test_cuda_device_idioms.py`, `test_cuda_grid_caps.py`, `test_cuda_kernel_factories.py`,
  `test_cuda_kernel_pointer_types.py`, `test_cuda_launch_bounds_literal.py`, `test_cuda_tree_reduction_block.py`, `test_cuda_warp_intrinsics.py`, `test_gpu_timing_sync.py`, `test_ml_api_contracts.py`, `test_survivorship_scoring.py`.
- clang-tidy itself was not run (`cuda_clang_tidy.py` was read whole; only `resolve_placeholders` was run). `_scaffold.py` was read without its text templates and not run.
- The whole slice was not run over mlframe_20 and autopsia_05 to 08; autopsia as a whole only for `record_field_flow` (R3-4, R3-25). `record_field_flow` over the whole of mlframe did not finish within 165 seconds and was stopped by its time limit.
