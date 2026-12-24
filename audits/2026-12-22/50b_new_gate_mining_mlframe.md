# 50b New gates mined from the mlframe history: round 2026-12-22 (U), second wave

**Commit audited:** e9f58c5 (the frozen clone `audit_U2/repo`).

**Scope:** the defect classes of 954 fix commits of mlframe (origin/master, 2026-11-16 to 2026-12-21), as four readers sorted them. Which
classes does a gate or a code_audit scanner of this package cover, where does an existing gate stay silent on a real commit, and which class
deserves a new gate.

**Method:**
1. The four lists were merged into 143 classes (418 commits, 490 class-commit pairs): `audit_U2/J/classes.md`. A lead that a commit message or a
   diff did not support was corrected or dropped.
2. For a class with a gate, the files of the commit before the fix (`git show <hash>^:<path>`) were written to a scratch folder and the actual gate
   ran on them (`J/replay.py`, 262 commits, result in `J/table.txt`). "0 on changed lines" below means: no finding on a line that the fix changed. For findings in the
   same file but away from the changed lines, `J/far_gone.py` ran the gate on the files after the fix too and kept those that went away.
3. For a class with no gate, a prototype detector (`J/proto.py`, `J/proto2.py`, `J/proto3.py`, `J/raising.py`) ran over the changed files of the 954 commits, before and after the
   fix, then over the consumer copies in `chunks/` (15299 `.py` files) and the newest mlframe source in `chunks_mm/mlfmaster/src` (4180 files). The
   hits were read by hand; every number of true and false hits below is from that reading.
4. Every small demonstration is in `J/demos.py`, its output in `J/demos.out`, or in the script that the section names. Live runs of the newest mlframe are in `J/demo_retry/`,
   `J/demo_oof/` and `J/demo_raising/`.

**What was NOT covered:**
- Nothing was implemented in the repository; every detector is a prototype in `J/`. No GPU was used: GPU defects were judged from the source and from commit messages.
- The replay trees hold only the changed files of a commit, so a gate that compares files (duplicates, uncalled functions, imports) sees less there than in the repository. Only the gates of 50-U11, 50-U12, 50-U13,
  50-U15 and 50-U16 were run with the other files in reach.
- Gates that the replay could not run, because they need arguments of the consumer: `config_getattr_default_parity`, `private_imports`, `cross_package_private_names`, `gate_integrity`,
  `resource_release_paths.find_unprotected_releases`, `spec_bound_doubles`, `phantom_code_references`, `optional_imports_guarded` (needs a `pyproject.toml`). `patch_target_read_at_call` failed on 3 trees of the replay; for 50-U15 it ran on trees of its own.
- The classes that the lists name with one commit were not searched for a second commit in older history.
- The older mlframe copies in `chunks/` were measured for some prototypes only; the newest mlframe source was measured for all that a section quotes.
- The prototypes of 50-U17 ran on five repair commits and on the newest commit of each checkout (read with git), not on all 954 commits.
- The prototype `set_order_into_sequence` (class S01) was not measured.

## 50-U16 (P1) `stub_signature_parity` judges almost no stub when its root is the tests folder, and all six places that wire it, this package included, give it the tests folder

- **Evidence:** `src/py_ci_shared/stub_signature_parity.py:388` (`find_stub_signature_parity`) looks for the replaced `def` only in the scanned tree; `_findings_in` (359-386) skips a target
  that it does not find (`if resolved is None: continue`) and nothing counts the skips. With `root=tests` no production function is in the tree, so the stubs are skipped and the gate passes.
  One stub `lambda conn, request` for `submit(conn, request, *, dry_run=False)` (`J/stub_mini`): root = the tree gives the finding, root = `tests` gives `[]`.

  The callers, each on its own code (`J/stub_cons.py`; mlframe with the gate's own functions and the files read from git, `J/stub_tests_root.py`, `J/stub_lazy_full.py`):

  | caller | wired root | stub sites | targets found with that root | findings with the source in reach |
  |---|---|---|---|---|
  | mlframe `tests/test_meta/test_shared_gates_adopted_pass2.py:117` | `tests` | 3700 | 1 (a helper in `tests/test_meta`) | 228 |
  | pyutilz `tests/test_meta/test_shared_gates_adopted_hygiene.py:194` | `tests` | 816 | 0 | 85 |
  | social `dashboard/tests/test_shared_gates_hold.py:149` | `tests` | 1440 | 0 | 0 |
  | social `production_scrapers/tests/test_meta/test_shared_gates_hold.py:131` | `tests` | 1278 | 0 | 3 |
  | social `realtime_applications/tests/test_meta/test_shared_gates_hold.py:105` | `tests` | 444 | 0 | 8 |
  | this package, `pyproject.toml:434-435` (`root = "tests"`) | `tests` | 292 | 0 | 6 |

  A real commit was missed for this reason. bcadb7252 (2026-12-01 13:50) gave `operands=` to 65 decision functions of mlframe. One hour later 0e494193f repaired the tests by hand: "Tests that
  replace a decision function by a lambda now accept the operands keyword (81 lambdas)". The gate had been wired since 2026-10-08 (960f95367). The unmodified gate on the tree before the repair
  (`src/mlframe/feature_selection` and three of its test folders, `J/stub_real.py`):

  | | root = `tests` (as wired) | root = the tree |
  |---|---|---|
  | 0e494193f^ | 0 | 107, of them 67 that cannot accept `operands` |
  | 0e494193f | 0 | 41, of them 1 |

  The commit changed 67 lambdas in those folders; the gate names 66 of them. It also names one that the commit forgot, `tests/feature_selection/gpu/test_content_memo.py:81`, which was repaired six days
  later in 5e1dff09f. Four more commits repaired such a stub by hand, and the gate with the source reports each at the parent (`J/stub_history.py`): 1f010c3fc ("stale tests"; the lambda lacked the
  `max_depth` that the caller had passed since dd0d5f544, nine days earlier), 475c293f0 ("stale fixtures ... sizing kwarg"), 66625c4c5, 8a5f13987.
- **The live hits:** I read 26 with their callers (9 of mlframe, all 17 of the package and of social). In all 26 the stub cannot take the named parameter; one is deliberate (`tests/test_code_audit_crashed_scanner.py:39`
  plays an old pyutilz) and belongs into a baseline. In none of them does the path under test pass the parameter today. They are what the rule is for: stubs that break at the next change, or whose TypeError
  an `except` swallows. The missing argument is passed by keyword somewhere in the source for 137 of the 228 in mlframe and
  for 37 of the 85 in pyutilz (`J/stub_passed.py`).
- **Impact:** in every repository that uses it the gate is green whatever the stubs look like. Social is partly covered by the run-time plugin (`stub_signature_guard = true`, `monkeypatch.setattr` only);
  mlframe and pyutilz do not enable the plugin and have nothing.
- **Proposed fix:** (1) look a target up in the project beside the scanned folder when the tree does not hold it: import roots are the nearest folder above `root` with a `pyproject.toml`, `setup.py` or
  `.git`, and its `src/`; only modules that a stub names are read. Prototype `J/stub_fix.py`: with `root=tests` it finds the same places as the gate with the whole tree (compared place by
  place: mlframe 107 and 41, pyutilz 85, social 8), at the cost of the tests scan (9 s against 52 s on the mlframe tree). (2) Name the number of targets
  that were not found, and fail when the module of a target exists in the project but not in the scanned tree. A guard on "no target found" alone would not fire in mlframe, because of the one helper.
  (3) Set the package's own root to `.`. BEHAVIOUR CHANGE: mlframe 228, pyutilz 85, social 11, this package 6 findings appear; the gate already takes a
  `baseline_path`.
- **Same dependence elsewhere:** the scanner `stale_test_spy_arity` (`src/py_ci_shared/code_audit/spy_arity.py:46`, `_collect_prod_call_max`) collects the production calls below its root. mlframe and pyutilz run
  it on `tests` (`test_code_audit_tests_baseline.py:58` and `:136`): 0 of 15 spies of pyutilz have a known production call there, 5 with the whole tree; a small tree goes from one finding to
  none (`J/spy_mini`). It has no live finding today.
- **Alternative reading:** the docstring is right ("The whole tree is scanned so a test's target resolves to its `def`", usage with `"."`), so the callers use a wrong root. I still rate it P1: six of six callers made the same
  mistake, among them the package that owns the gate, and the gate tells nobody.
- **Disposition:** RESOLVED in a2d8904. The replaced function is looked up in the project around the tests.

## 50-U5 (P2) `cuda_fallback_logged` passes a device fallback that only a DEBUG or INFO line tells about

- **Evidence:** `src/py_ci_shared/cuda_fallback_logged.py:82-86`: `_is_log_call` accepts every call on `logger`, `logging`, ... and every callee whose
  name contains `log` or `warn`. The level is never looked at. The same module four times, only the handler differs (`J/demos.py`, part 1; the
  handler is line 10):

  ```python
  def entropy(p):
      try:
          q = cp.asarray(p)
          return float(-(q * cp.log(q)).sum())
      except Exception as e:
          <handler>
      q = np.asarray(p)
      return float(-(q * np.log(q)).sum())
  ```

  | handler | `find_cuda_fallback_logged` |
  |---|---|
  | `pass` | `[(10, 'cuda-fallback-not-logged')]` |
  | `logger.debug('GPU entropy failed, using the CPU: %s', e)` | `[]` |
  | `logger.warning('GPU entropy failed, using the CPU: %s', e)` | `[]` |

  mlframe repaired this shape by hand after the gate existed (62f3f61, status row of 2026-11-16). The gate on the files before each fix:

  | commit | what the fix changed | gate, on changed lines |
  |---|---|---|
  | 5ed10e4c4, 2026-11-17 | 103 quiet device handlers; 54 of them carry the same message at WARNING afterwards | 0; 92 of the 103 are seen by no gate at all, 11 by `ca.broad_except_swallow` |
  | 2e9cc3bfc, 2026-11-17 | "eleven device-fallback handlers logged at debug level and now warn" | 0 in `src` (`ca.broad_except_swallow` reports those handlers: they return a literal); its 11 findings on changed lines are `except Exception` + `pytest.skip` handlers in test files |
  | 808e4aaa8, 2026-11-17 | `shap_proxied_fs/_shap_proxy_interactions.py:194` | 0, no other gate |
  | 3cf2a5d41, 2026-11-22 | `metrics/_core_auc_brier.py:174`, "GPU argsort failed, falling back to the exact CPU path" | 0, no other gate |
  | 550ed7656, 2026-11-23 | `signal/dtw.py:617` and `:623`, DEBUG to WARNING with the comment "a broken GPU path must be visible (26-F29)" | 0, no other gate |

  "No other gate" was run too: `swallowed_exceptions`, `ca.broad_except_swallow` and `ca.non_neutral_except_fallback` give nothing on those lines.
- **Impact:** the docstring gives the reason for the gate: CUDA.md asks for a warning, and "a silent CPU fallback is how a 50x regression survived
  for weeks". The sister scanner says why DEBUG is not enough (`code_audit/non_neutral_except_fallback.py:18`: "logs at DEBUG (which production
  logging does not emit)"). A repository whose gate is green still finishes a broken device path on the CPU without a visible word.
- **Proposed fix:** a second rule for one narrow shape, prototype `J/proto2.py`, `cuda_quiet_fallthrough`: the `try` body returns the result of
  device work (a `*_gpu`, `*_cuda`, `*_device` function or a cupy array function, no probe, no release), the handler holds nothing but log lines
  below WARNING (`debug`, `info`, `log_throttle(..., logging.DEBUG, ...)`), and the code below the `try` runs instead. Measured on 2733 files that
  name a GPU: 30 hits.
  - 25 are in the older mlframe copies. 22 of those handlers log at WARNING in the newest source, raised by hand since; 1 is still quiet; 2 no
    longer exist (`J/fate.py`).
  - 5 are in current code, all read. True: `autopsia/reason/joint_summary.py:223` ("the CUDA path declined, falling back to the host kernel" at
    DEBUG, in a function whose docstring measures 160.2 ms on the host against 9.5 ms on the device) and mlframe `_fe_auto_escalation.py:243`.
    Weak: mlframe `_fe_resident_operands.py:686` and `_heavy_tail_prefill.py:70` fall back to a slower upload, not to the CPU. False: pyutilz
    `system/gpu_dispatch.py:159`, a UUID probe marked `# swallow-ok`.

  Also add `cupy` to `_GPU_CALLEE` (line 46): a call of `dtw_cupy(...)` is not GPU work today. For the repository that wants the full rule, add
  the opt-in `quiet_log_is_silent` that `swallowed_exceptions` has. Do not make the plain level check the default: it reports 177 more handlers on
  the newest mlframe (13 today), and of 24 that I sampled about 5 were real; the rest are probes, cleanups and benchmarks. BEHAVIOUR CHANGE: about
  3 new findings on mlframe, 1 on autopsia, 1 on pyutilz; the gate is a ratchet, so a baseline refresh takes them.
- **Limits of the fix:** the narrow rule finds 23 handlers of 5ed10e4c4 and those of 3cf2a5d41 and 808e4aaa8. In 550ed7656 the
  handler itself calls the host twin (`return dtw_cpu(...)`); a rule for that shape (`cuda_quiet_host_call`) had 4 live hits and 1 true one, so it
  is not proposed. A handler with `return None` is the documented decline of the mlframe twins and stays out.
- **Alternative reading:** line 9 of the docstring defines logging as any call on `logger`, so the code does what it says. Then the defect is that
  the definition is weaker than the reason two lines above it.
- **Disposition:** RESOLVED in 7fb1127. A DEBUG or INFO line is no notice of a fallback.

## 50-U6 (P2) `oof_buffer_zero_init` sees only a buffer whose name says oof or holdout; 88 repaired buffers of mlframe had other names

- **Evidence:** `src/py_ci_shared/oof_buffer_zero_init.py:50` and `:60`: `_OOF_NAME = re.compile(r"oof|out_of_fold|holdout|hold_out", re.IGNORECASE)`,
  then `if ctor in _BUFFER_CTORS and _OOF_NAME.search(name)`. One function, three names for the buffer (`J/demos.py`, part 2):

  ```python
  def feature(X, y, splitter, fit):
      out = np.zeros(len(X))
      for tr, va in splitter.split(X):
          out[va] = fit(X[tr], y[tr]).predict(X[va])
      return out
  ```

  With the name `oof`: `[(4, 'oof-buffer-zero-init')]`. With `out` or `y_mean_out`: `[]`.

  Two later commits of mlframe repaired exactly this defect by hand, and the gate reports nothing on either tree before the fix:

  | commit | repaired | names | gate |
  |---|---|---|---|
  | 1ce486257, 2026-11-20: "a row no validation fold covered (the first block of a TimeSeriesSplit, for one) read as a real 0.0 feature value" | 17 buffers in 15 files | `out` (14), `out_pos`, `out_neg`, `out_gap` | 0 on changed lines, 0 elsewhere |
  | f7bfd870c, 2026-12-01 | 71 buffers in 65 files of `feature_engineering/transformer/` | `out` (60), `matrix` (2), `y_mean_out`, `y_std_out`, `out_top1`, `out_lift`, ... | 0 on changed lines, 0 elsewhere |

  The newest mlframe still has three such buffers: `transformer/random_features.py:189` (`np.zeros`) and `transformer/boosting_leaf.py:137,138`
  (`np.empty`). Run on the real functions with `TimeSeriesSplit(3)` (`J/demo_oof/run_oof.py` and `run_rest.py`). Before call k the script frees
  a few arrays filled with k + 1, as any program that worked before would; the three calls get the same input and the same seed:

  ```
  compute_rff_features: first validated row 10; rows before it all exactly 0.0: True; NaN anywhere: False
  compute_boosting_leaf_features, 4 trees, first validated row 100:
     call 0: row 0 = [0.0, 0.0, 0.0, nan]; row 100 = [0.007, 0.116, 0.141, 0.095]
     call 1: row 0 = [0.0, 0.0, 2.0, 2.0]; row 100 = [0.007, 0.116, 0.141, 0.095]
     call 2: row 0 = [0.0, 0.0, 3.0, 3.0]; row 100 = [0.007, 0.116, 0.141, 0.095]
     the three calls agree on the validated rows: True, on the rows before: False
  ```

  The 2.0 and 3.0 are the contents of the freed arrays, returned as feature values.
- **Impact:** a feature of a row that no fold validated is a made-up number, not a missing value. With `np.empty` it is whatever the memory held, so
  two calls with the same input and seed differ. The gate exists for this case, and its docstring names the five commits that repaired it before.
- **Proposed fix:** take a buffer when its name matches or when the fold loop stores it at the validation index (`for tr, va in <x>.split(...)`:
  `buf[va] = ...`), which is the property the rule is about. All other conditions stay (no local full-partition `KFold`, no coverage check).
  Prototype `J/proto.py`, `fold_buffer_zero`: 15 of the 15 files of 1ce486257 and 60 of the 65 files of f7bfd870c, silent after both fixes. Hits on
  the newest mlframe: 6, all read, none false: the three buffers above and three in frozen benchmark copies
  (`feature_engineering/_benchmarks/_cpx36_baseline/`). Hits in autopsia, social, pyutilz, finance and llm_bench: 0. BEHAVIOUR CHANGE: mlframe gets
  6 findings.
- **Alternative reading:** the docstring gives the name as part 1 of the rule. But it blames the false positives of the naive scan on "locally built
  full-partition `KFold` objects", which is part 2; without the name condition I found no false hit.
- **Disposition:** RESOLVED in 9e8936a. Any buffer filled at the validation rows is judged.

## 50-U8 (P2) `njit_fastmath_nan` and `njit_unsupported_calls` judge no kernel of a module that imports a numba fallback

- **Evidence:** both gates ask what the decorator is with `ImportAliases.qualified_name` and want a name that starts with `numba.`:
  `src/py_ci_shared/njit_fastmath_nan.py:76-77`, `src/py_ci_shared/njit_unsupported_calls.py:58-59`. For a name that is imported twice,
  `qualified_name` gives the last import. `src/py_ci_shared/_core/aliases.py:13-14` says so and names the remedy: "`qualified_name` gives the last
  one; a gate that bans a target asks `ImportAliases.qualified_names`, which gives them all". Ten gates do that; these two do not. The same
  kernels under two import blocks (`J/demos.py`, part 3):

  | import block | `njit_fastmath_nan` | `njit_unsupported_calls` |
  |---|---|---|
  | `from numba import njit` | `[(6, 'njit-fastmath-nan')]` | `[(15, 'njit-unsupported-call')]` |
  | `try: from numba import njit` / `except ImportError: from pkg._numba_fallback import njit` | `[]` | `[]` |

  A real commit was missed for this reason. mlframe fd93d996b (2026-12-14, "Drop nnan fastmath from the class-balanced MI kernel"): "With full
  fastmath, LLVM on arm64 folds the x != x NaN test away and NaN rows land in a real bin". The kernel
  `_orthogonal_univariate_fe/_imbalance_mi.py:161`, `_class_balanced_mi_batch_njit`, had `@njit(cache=True, fastmath=True, ...)` and
  `prev != prev` in its own body, the exact shape of the rule; the module imports `njit` from numba in a `try` and from `mlframe._numba_fallback` in
  the `except ImportError`. The gate on the tree before the fix: nothing. The same gate with `qualified_names` (`J/proto2.py`, `fastmath_missed`)
  reports line 161 and is silent after the fix.
- **Impact:** a hole that follows the import block, not the kernel. The newest mlframe has 70 compiled kernels in 24 files that neither gate looks
  at (`J/hits/b_mlfmaster.tsv`, `njit_unseen`), among them `hermite_fe/_hermite_basis_eval.py` (12) and `filters/bases.py` (6). The defect class is the silent
  kind: a wrong bin on one platform only.
- **Proposed fix:** `any(name.startswith("numba.") and ... for name in aliases.qualified_names(dec))` in both functions, and a test with the
  `try`/`except ImportError` import. The other numba gates (`nested_numba_parallel_guard`, `njit_twin_untested`, `numba_seed_range`) compare the last
  part of the name and see such kernels. No new finding of `njit_fastmath_nan` on the newest mlframe, autopsia, social or pyutilz with the wider lookup.
- **Limit:** the other commit of this class, 660444b9d (a kernel under full fastmath calls a helper that tests NaN), stays out: the docstring excludes
  callees.
- **Disposition:** RESOLVED in b4f3f73. A fallback import no longer hides the kernels.

## 50-U10 (P2) New gate: the same call again with fewer arguments after `except TypeError`

- **Evidence:** the shape is `try: f(a, b)` / `except TypeError: f(a)`. The author means "f may not accept b". But a `TypeError` that is raised inside
  f looks the same, so a real defect in f turns into a second, silent run without the target, the weights or the keyword. No gate and no scanner says a
  word (`J/demos.py`, part 5: `swallowed_exceptions`, `ca.broad_except_swallow`, `ca.non_neutral_except_fallback`, `ca.signature_gated_kwarg_drop`,
  `ca.retry_loop` all give `[]`). The nearest one, `signature_gated_kwarg_drop`, covers the drop behind an `inspect.signature` test, not behind an exception.

  mlframe repaired it by hand eight times, five of them with the reason in the commit message:

  | commit | site before the fix | what the message says |
  |---|---|---|
  | df98ef891, 2026-11-20 | `pipeline/_pipeline_fit_state.py:281` | "Selector kwargs are filtered by signature instead of retrying on TypeError" |
  | a02ff2840, 2026-11-21 | `wrappers/_helpers_importance.py:456` | "so a TypeError inside it runs once and is not masked by a second run" |
  | 5416a3dbc, 2026-11-23 | `feature_handling/custom_handler.py:123` | "a genuine internal TypeError inside a supervised transformer refit it unsupervised and the wrong features were used" |
  | 5d6ca4deb, 2026-11-24 | `targets/_ttr_eval_set_scaling.py:166` | "decide predict kwargs by signature, not by TypeError" |
  | a54b7f770, 2026-11-24 | `boruta_shap/__init__.py:561` | "a real TypeError raised inside fit was hidden by the second call" |
  | d77bb4c02, 2026-12-02 | `training/quantile_wrapper.py:173` | (a batch commit) `_accepts_sample_weight` replaces the retry |

  Two more sites of the older copies are repaired in the newest source: `estimators/baselines.py:66` (comment there: "any other TypeError was silently
  re-run unweighted (audit 22-F22)") and `composite/gated_regression_mixture.py:180`.

  The newest mlframe still has it. `training/composite/ensemble/__init__.py:106-110` runs `pp_fit.fit(X_train, y_train)` and, after a `TypeError`,
  `pp_fit.fit(X_train)`. Run on the real `_transform_pair_via` with a transformer that keeps the column best correlated with y (`J/demo_retry/run_live.py`):

  ```
  offset=0: column kept for the OOF fold = 2 (the target is built from column 2)
  offset=None: column kept for the OOF fold = 0 (the target is built from column 2)
  the error that was swallowed: unsupported operand type(s) for +: 'float' and 'NoneType'
  ```

  Nothing is logged, at any level.
- **Impact:** a wrong model or score instead of an error, and the one message that would explain it is gone.
- **Proposed fix:** a code_audit scanner beside `signature_gated_kwarg_drop`, prototype `J/proto2.py`, `retry_refined`. Report when all of this holds:
  1. a handler that catches `TypeError` (alone or in a tuple) calls what the `try` body called, with a strict subset of its arguments and everything else
     equal, and the two results are used in the same way (both returned, both bare statements, or both assigned to one target);
  2. the callee is an object that the caller supplied: a method of the estimator protocol (`fit`, `predict`, `transform`, `score`, ...) or a name that is
     neither imported nor defined in the module;
  3. the handler contains no `raise` and does not branch on the caught error (both are the repairs mlframe chose: a signature check, or "re-raise
     unless the message names the keyword").

  Marker `# typeerror-retry-ok: <reason>`.

  Measured: of the 954 commits, exactly the six of the table are found, and each is silent after its fix. The older mlframe copies have 11 hits: eight
  were repaired by hand since, the other three are the live ones below. Live hits in the newest mlframe, autopsia, social, pyutilz, finance and
  llm_bench: 5, all read.
  - Silent and wrong, shown by a run: `ensemble/__init__.py:110` (above) and `training/reporting/_reporting_probabilistic_helpers.py:178` (a metric whose
    per-class branch fails gives `per-class table: None`, no log line; `J/demo_retry/run_light.py`).
  - Real but visible: `wrappers/rfecv/_fit_fold.py:166` scores the fold unweighted after any `TypeError` of the scorer and logs a WARNING with the error
    text. (5416a3dbc repaired a site that logged a WARNING too.)
  - Harmless: `production_scrapers/additional_jobs/bruteforce_cipher.py:245` and `production_scrapers/tests/test_meta/regen_baselines.py:88` in
    social, two small dispatch helpers of scripts (`fn(recno, uid)`, then `fn(recno)`): when fn does take the argument, the second call fails too and the
    error is seen. The docstring of the second one says that this is on purpose. They need a marker each.

  Condition 2 is what keeps the rule quiet. Without it (and with `except Exception`) the prototype has 37 hits on the same code, 19 of them version
  shims for a library function (`X.to_pandas(split_blocks=...)`, `to_numpy(allow_copy=...)`, `shutdown(cancel_futures=...)`), where the retry is right.
- **Limit:** d960b76ed (falls back to `estimator.score`, another callable) and da7111e92 (`except Exception` around another path) belong to the class but
  not to the shape; both stay unseen.
- **Disposition:** RESOLVED in 76958ea. A code audit scanner reports the retry; a repair by signature or re-raise stays silent.

## 50-U11 (P2) `ca.unread_declared_field` gives up on the whole tree at the first `asdict`, `vars` or `__dict__`: it can report nothing in any of the six consumers

- **Evidence:** `src/py_ci_shared/code_audit/unread_declared_field.py:107-108`: `if _reads_generically(*trees[py]): return findings`. One file that calls
  `asdict`, `astuple`, `fields` or `vars`, or that has an attribute `__dict__`, ends the scan of every class in the tree. Such files in the consumer
  copies (`J/unread_field2.py`):

  | repository | `.py` files | files that switch the scanner off | dataclass fields that are never judged |
  |---|---|---|---|
  | mlframe, newest `src` | 4180 | 107 | 1919 |
  | autopsia | 4194 | 103 | 3373 |
  | social | 2335 | 37 | 492 |
  | pyutilz | 664 | 39 | 269 |
  | llm_bench | 64 | 2 | 208 |
  | finance | 15 | 1 | 0 |

  `scan_unread_declared_fields(<newest mlframe>/src)` returns 0 findings in under a second: the first such file is `mlframe/_lightgbm_compat.py:45`,
  `cls.__dict__.get("feature_names_in_")`, which has nothing to do with a dataclass.

  The scanner also misses the defect it was written for. Its comment (lines 20-21) names it: "a caller sets `CeilingTarget(tolerance=0.001)` and the
  shortfall caveat still fires at a hard-coded 0.01 (mlframe audit 04-F16)". That is commit 27f9e1305 (2026-11-22). The real `CeilingTarget`
  (`data/datasets/spec.py:474`, `tolerance: float = Field(default=0.005, gt=0.0, le=0.5)`) is a pydantic model; the scanner judges only `@dataclass`,
  and its test writes the class as a dataclass. On `spec.py` and `generator.py` of 27f9e1305^ alone, where nothing reads `.tolerance` and no
  file reads generically, it does not report the field. In the whole tree there is a third reason: other classes have an attribute of
  that name (`_oracle_crosscheck.py:59`, `early_stopping.py:226`).
- **Impact:** the scanner is registered (`code_audit/registry.py:191`), runs in every code audit and is green for ever, with no word that it gave up. Below it the
  newest mlframe has four documented options of `CatFEConfig` that nothing reads (`filters/cat_fe_state.py:119, 140, 169, 198`): `gate_logic`,
  `discretization_audit`, `sample_weight_col` and `groups_col` ("When set, permutation tests respect group boundaries"). In the source each name occurs in its
  declaration and, for `sample_weight_col`, in two comments. A user who sets one gets the ungrouped, unweighted result and no message.
- **Proposed fix:** let a generic reader clear only the classes it can reach. Prototype `J/uf_refined.py` (run with `serial`):
  1. a class is cleared when its own body (or that of a base or a subclass) reads itself as a whole, or when a module that names the class contains a
     generic reader; a dump that is only serialised (`json.dumps(self.model_dump())`) uses no option and clears nothing;
  2. pydantic models are judged like dataclasses;
  3. a field that a constructor call or a `replace()` fills, by keyword or position, belongs to a record that callers read, and is not reported;
     classes in test files are not judged.

  Hits over all six consumers: 23, all read.
  - 10 options without any effect: `CatFEConfig` (the four above), `DCDState.warp_tiebreak_su_band` and `.suppress_legacy_postoc` (copied from the user's
    settings by the `setattr` loop at `_dynamic_cluster_discovery/__init__.py:297-307`, read nowhere), llm_bench `CostFilter.moderated_penalty` and
    `Benchmark.cost_filter`, autopsia `ScraperConfig.wiley_rate_limit_per_10min` (the pacing is a constant in `wiley_tdm.py`) and `BatchConfig.strong_effect`.
  - 11 dead fields that no code fills or reads: mlframe `ScreenState` (4), `CatFEState.search_mis`, `LeakScanResult.candidate_pairs` (the class is never
    built), llm_bench (3), autopsia (2).
  - 2 false: `DescriptiveCI.descriptive_only` (a mark for the human reader) and pyutilz `BackupTarget.why` (a written reason).

  On the two files of 27f9e1305 the prototype reports `CeilingTarget.tolerance` before the fix and not after it. In the whole tree it stays silent
  there because the test is by name; that limit is stated in the comment and I would keep it. BEHAVIOUR CHANGE: 13 findings in mlframe, 5 in llm_bench, 4
  in autopsia, 1 in pyutilz; the code-audit baseline takes them.
- **Alternative reading:** the comment and the docstring state the exception ("A tree that reads its dataclasses generically ... nothing is flagged
  there"), so the code does what it says and never gives a false hit. But an exception that covers every repository in use leaves no scanner. If it
  stays, the scanner should at least say "switched off by `<file>:<line>`".
- **Disposition:** RESOLVED in bbc8ec2. Reads are taken from the syntax tree; the word asdict no longer silences the tree.

## 50-U12 (P2) `import_time_global_side_effects(imported_by=...)` checks almost nothing when the root is a subpackage; mlframe calls it that way

- **Evidence:** `src/py_ci_shared/import_time_global_side_effects.py:265-286`, `_imported_files`: a module answers to the dotted path that starts at the root's own
  name and to each tail of it; an imported name is looked up by its heads only (`for end in range(1, len(pieces) + 1)`, lines 280-281). With the root
  `src/pkg/sub/_benchmarks` a module is called `_benchmarks.bench`, a test imports `pkg.sub._benchmarks.bench`, and no head of the second is the first.
  The gate then checks no module and passes. One module with `logging.disable(logging.WARNING)` on line 4, one test that imports it
  (`J/env_mini`):

  | root | findings with `imported_by="tests"` |
  |---|---|
  | `src/pkg` | `sub/_benchmarks/bench.py:4 calls logging.disable(...) at import time` |
  | `src/pkg/sub` | `[]` |
  | `src/pkg/sub/_benchmarks` | `[]` (without `imported_by`: the finding) |

  mlframe has called the gate with the root `src/mlframe/feature_selection/_benchmarks` since 5c59287d8 (2026-10-19;
  `tests/test_meta/test_shared_checks_wired.py:1146`). In the newest tree the tests import 125 modules of that folder by their full path; the gate reaches 7 of those,
  and 21 files in all, through tests that import by a bare name (`J/env_reach.py`).

  A real commit was missed for this reason: 254a41546 (2026-11-24) narrowed a bare `warnings.filterwarnings("ignore")` in 60 benchmark files, "hiding every
  warning including those that flag wrong results". On the tree before it, with the tests of that day (`J/env_254.py`):
  - root as wired in mlframe: 0 findings;
  - root `src/mlframe`: 7 findings, the seven of those files that a test imports (`fs_hybrid/round5_innovate_cooccur_clusterrep_bench.py:32`,
    `importance_shootout.py:19`, `round4_noise_floor_bench.py:36`, ...).
- **Impact:** the gate exists because one such import turned 78 tests red and took a day to find (its docstring). With this root it is green whatever most of the
  modules do, and nothing says that they were not checked: the floor (`check_floor`) counts the test files, not the modules that they reach.
- **Proposed fix:** (1) take the packages above the root into account: walk up while the parent folder has an `__init__.py` and let `pkg.sub._benchmarks.x`
  answer to `_benchmarks.x`. Prototype `J/env_fix.py`: minimal tree 0 -> 2 modules reached, 254a41546^ finds the seven, newest mlframe 21 -> 152 modules
  reached and no new finding of the present shapes. (2) Fail, or at least say so, when `imported_by` reaches no module of a root that lies inside a
  package. BEHAVIOUR CHANGE: a wrongly passing gate starts to check; no consumer copy turns red by it today.
- **Alternative reading:** the docstring (lines 41-44) says "matched by its dotted path from `root`'s own name", so a caller could know that the root must be the top
  package. But the wrong root gives no error, and the audit that introduced the gate measured mlframe with `src/mlframe` and the consumer then
  narrowed the root to the folder in question, which is the natural thing to do.
- **Disposition:** RESOLVED in 9e8936a. The packages above the root are part of each module name.

## 50-U13 (P2) A module that hides the GPU on import and is imported by a test falls between two gates; mlframe runs both and lost 80 GPU tests

- **Evidence:** two gates of this package know the case: one reads test files only, the other leaves it to the first.
  - `src/py_ci_shared/import_side_effects.py:13-17`: "A TEST module that writes `os.environ` at import time leaks the write into every later test ... (mlframe: a
    module-level `os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")` disabled the GPU for ~70 tests)". The scan reads `test_*.py` only (lines 155 and 166).
  - `src/py_ci_shared/import_time_global_side_effects.py:36`: "Not reported: ... environment edits". Its audit gives the reason: "`os.environ` edits (that is
    `import_side_effects`)" (`audits/2026-10-16/import_time_global_side_effects.md:30`). With `imported_by="tests"` this gate reads exactly the modules that a
    test imports.

  So a write in a helper or benchmark module that a test imports is seen by neither. One module with
  `os.environ.setdefault("CUDA_VISIBLE_DEVICES", "")`, one test that imports it (`J/env_mini`, root `src/pkg`): the first gives `(1, [])`, the second reports only the
  `logging.disable` line above it.

  mlframe paid for it three times. Both gates were run on the tree before each repair:

  | commit | what happened | the two gates |
  |---|---|---|
  | 31aa02775, 2026-12-06 | "two test modules import one at collection, so every GPU test of a whole-directory run saw `gpu_globally_disabled()` true and the device kernels answered None (80 failures that passed when run alone)" | both wired in mlframe, both silent; the tests of that day import 6 such modules |
  | 21004a260, 2026-12-04 | five benchmark modules; the new comment: "at import it hid the devices from every process that imported this package (kernel-tuning discovery)" | silent; 5 such writes in the files |
  | ed74d498b, 2026-11-23 | "importing it hid the GPUs from the whole process" | silent; 1 such write |

  21004a260 also added a test of its own for one package (`tests/test_meta/test_discovery_keeps_gpu_visible.py`: a subprocess that imports every module of
  `feature_selection.filters`; its docstring: "every GPU variant of the tests that ran afterwards was dropped from its sweep"). Two days later the modules of
  31aa02775, which lie in other packages, broke the run again.

  The repair of 31aa02775 puts the variable back once, when the collection ends (`tests/conftest.py:908`). The 6 modules are still imported in the newest tree: 4 at
  collection, 2 inside a test, after that moment (`tests/calibration/test_cluster01_bench_fixes.py:29`,
  `tests/feature_selection/test_cluster13_bench_fixes.py:62`). Run with the first of these two benchmark files, the real `gpu_globally_disabled`, the same hook in the
  `conftest.py`, and the import inside a test as mlframe has it (`J/env_demo`):

  ```
  FAILED test_b_needs_the_gpu.py::test_the_gpu_is_not_switched_off - assert not True
  1 failed, 1 passed          (test_b_needs_the_gpu.py alone: 1 passed)
  ```
- **Impact:** the victims are other tests, in another file, on another run order. A test that skips when it sees no device does not even fail: it
  is skipped, and the device path is not tested at all.
- **Proposed fix:** with `imported_by`, `import_time_global_side_effects` also reports a module-level write (assignment, `setdefault`, `update`, `pop`, `del`, `putenv`) of a
  variable that hides a device or switches the compiler off: `*_VISIBLE_DEVICES`, `*DISABLE_GPU`, `NUMBA_DISABLE_*`. The rule for the write exists,
  `import_side_effects.import_time_env_mutations`; it has to skip the `__main__` block first (50-U14). Prototype `J/env_fix.py`. Newest mlframe with the root
  `src/mlframe`: 6 hits in 6 modules, all read, all true (each module is imported by a test and hides the GPU). 31aa02775^: the same 6, among them the two that
  broke the run. With the root that mlframe uses today it sees 2 of the 6, and only together with 50-U12. In the other consumers no such module is
  imported by a test (autopsia has four in `bench/`, imported by none).
  Without `imported_by` the shape stays off: the newest mlframe has 37 modules with the line, and a script may hide the GPU from itself. For the same reason
  every other variable stays out by default: the tests of mlframe import 31 more writes, 18 of them `TQDM_DISABLE`, and three are deliberate settings of product
  modules (`training/__init__.py:93`, `training/lgb_shim.py:84-85`). BEHAVIOUR CHANGE: 2 findings in mlframe with the present root, 6 with `src/mlframe`.
- **Alternative reading:** both docstrings state their limits, so neither gate breaks its own contract. The defect is in the sum: the second gate names the first
  as the place where the case is handled, and the first never reads these modules.
- **Disposition:** RESOLVED in 1e32429. With imported_by, a write that hides a device is reported.

## 50-U15 (P2) A patch of a name that the module does not have, with the error switched off (`raising=False`, `create=True`), is seen by neither patch gate

- **Evidence:** after a module is split, a test still patches the old module. `monkeypatch.setattr(mod, "NAME", fake)` raises AttributeError and somebody repairs the
  test; with `raising=False` the call creates the attribute, nothing reads it, and the test runs against the real thing. Two gates cover the neighbours of this case:
  - `src/py_ci_shared/inert_patch_targets.py` describes it ("does not fail -- it CREATES one", "The cause is always a module carved into pieces"), but
    `_statement_sets` (337-361) reads only `mod.X = ...` and the builtin `setattr(...)`;
  - `src/py_ci_shared/patch_target_read_at_call.py` reads `monkeypatch.setattr` and `mock.patch`, but "a name the module does not bind at all, is not judged
    here" (lines 26-27).

  One facade module that lost its `time` import, one test per form (`J/raising_gates.py`):

  | the test writes | `inert_patch_targets` | `patch_target_read_at_call` |
  |---|---|---|
  | `facade.time = fake`, `setattr(facade, "time", fake)` | `('test_x.py', 7, 'pkg.facade.time')` | `[]` |
  | `monkeypatch.setattr(facade, "time", fake, raising=False)` | `[]` | `[]` |
  | `mock.patch.object(facade, "time", fake, create=True)` | `[]` | `[]` |
  | `mock.patch("pkg.facade.time", create=True)` | `[]` | `[]` |

  Real commits. Both gates were wired in mlframe at that time; run on the test before the fix they return `[]`:
  - 0bb3a527a (2026-12-14): "generate_target_aware_group_bins moved to _grouped_quantile_target_aware; the encoder spy (raising=False) was set on the re-exporting
    module", `tests/feature_selection/filters/test_grouped_quantile_target_uses_shared_encoder.py:36`;
  - 641dce101 (2026-12-15) removed the dead line `tests/feature_selection/gpu/test_gpu_resident_extval.py:91` (`ext_mod.fe_gpu_has_vram_cushion`).
- **Prototype** `J/raising.py`: a silenced patch of a first-party module name that the module does not bind (no import, def, assignment, `global`, star import, `globals()`,
  no attribute forwarding, no submodule), that no function of the module reads as a global (a function-local `import time` hides the module's name), and that is no string
  elsewhere in the test file. Over the 90 commits that touch a `raising=False` line it finds the two above and nothing else.

  Live hits, all 25 read, none of the 25 patches has an effect (mlframe 12 of 112 silenced patches of package modules, social 7 of 48, autopsia 5 of 16, pyutilz 1 of 57,
  llm_bench and finance 0):
  - 5 with a real loss, all mlframe: `tests/training/test_cache_lru_eviction.py:34` and `:35`; `tests/feature_selection/fe/gates/test_fe_synergy_verdict_is_fixed.py:24` (the name is
    imported inside the function, `_fe_synergy_exhaustive.py:361`, so a host without a GPU tests the CPU branch only); `tests/training/test_training_loose_b_fixes.py:383`
    (`_confidence_analysis.py:72`: on a GPU host the test trains on the GPU); `tests/reporting/test_shap_multioutput_catboost_is_skipped.py:15` (the builder imports the explainer from
    `mlframe.inference.tree_shap`, `shap_per_instance.py:174`, so the guard cannot fire);
  - 9 dead lines with no working patch beside them (e.g. mlframe `test_family_maxt_streamed.py:66`: the name never existed in `src`);
  - 10 leftovers beside a patch that works;
  - 1 deliberate sensor with a comment that says so (`test_permutation_coverage.py:383`): it needs the marker.

  The first two run on the real modules (`J/demo_raising/run_live.py`). The file says "LRU ordering is exact and the tests are deterministic"; `DiscoveryCache` moved to
  `cache_store.py` in June, and `cache_backend.py:243` imports `time` inside the function:

  ```
  module cache has an attribute `time` before the patch: False | module cache_backend: False
  DiscoveryCache, 5 writes: calls of the fake clock = 0
  LocalDiskBackend, 4 writes: calls of the fake clock = 0
  ```
- **Impact:** the test stays green and no longer tests what its name says, or depends on the host. `raising=False` is what authors write for names that exist on some
  hosts only, so the case returns with each module split.
- **Proposed fix:** a second rule in `patch_target_read_at_call` (it already has the target resolution, the baseline and the marker `audit-exempt: patch_target_read_at_call -- <reason>`), with
  the conditions of the prototype. The last two conditions matter: without them 5 false hits appeared (4 in social, whose package forwards `__setattr__`; 1 in pyutilz, where the name is
  looked up by a string). BEHAVIOUR CHANGE: 12 findings in mlframe, 7 in social, 5 in autopsia, 1 in pyutilz.
- **Not seen by it:** a name that another function of the module still reads (fae8e63a8), and a kernel bound at import time (the other sites of 0bb3a527a).
- **Alternative reading:** both docstrings state their limits, so this is a gap between two gates and not a bug in one. It is not NEW-49 (WON'T FIX): that row rejects a rule about names
  that the module HAS as a re-export, where a patch may be there so that something is not called. Here the name does not exist and the patch cannot act.
- **Disposition:** RESOLVED in 094592d. A second rule reports the silenced patch of a missing name.

## 50-U7 (P3) `hash_fed_by_array_copy` accepts the rewrite that its own docstring calls broken (`.data` without the `uint8` view)

- **Evidence:** `src/py_ci_shared/hash_fed_by_array_copy.py:8-14`: "`.data` on a `datetime64` or `timedelta64` array raises `ValueError: cannot include
  dtype 'M' in a buffer` ... it breaks at the call site rather than in review". The failure message says the same (lines 185-186). The gate knows the
  form and does not report it; `tests/test_hash_fed_by_array_copy.py:44` even pins it as clean (`("buffer_read", "h.update(np.ascontiguousarray(a).data)")` in
  `NOT_FLAGGED`). Run on each form, and each form run on a `datetime64[ns]` array (`J/demos.py`, part 6):

  | fed to `hashlib.blake2b(...)` | gate | on datetime64 |
  |---|---|---|
  | `a.tobytes()` | reported | digest |
  | `np.ascontiguousarray(a).data` | `[]` | `ValueError: cannot include dtype 'M' in a buffer` |
  | `np.ascontiguousarray(a)` | `[]` | the same digest as `tobytes()` |
  | `np.ascontiguousarray(a).view(np.uint8).data` | `[]` | the same digest as `tobytes()` |

  mlframe paid for the form three times, and the gate is silent on the tree before every repair:
  - 677fe85ad (2026-09-07): "A datetime column crashed data_signature"; 26 call sites, written on the advice this module gave then. Run on
    the changed files: the gate gives nothing before and after, the prototype 24 sites before and 1 after (`_fit_init.py:354`, the `memoryview` line that is `:431` today).
  - 887740c48 (2026-11-24): `filters/_mah.py:167`, `hashlib.blake2b(np.ascontiguousarray(x).data, ...)`, "any matrix of that dtype raised".
  - 8c1c41491 (2026-12-20): `_pairs_sufficiency_gpu.py:318` and `_mrmr_fingerprints.py:862`. The first of the two had been written two days
    before, in 879917089, to satisfy mypy: it changed `xxh3_64_intdigest(np.ascontiguousarray(y_std))`, which works, to `.data`, which does not.
- **Impact:** a reader who follows a finding of this gate with the short rewrite gets a green gate and code that stops on the first datetime column.
  mlframe wrote its own check for the shape (`tests/test_meta/test_array_buffer_is_the_one_way_to_feed_a_hash.py`, a regular expression over
  `np.ascontiguousarray(...).data`); the other consumers have none.
- **Proposed fix:** a second rule for `<array>.data` and `memoryview(<array>)` fed to a hash when nothing in the expression fixes the dtype (no `.view`, no
  `astype`, no `dtype=`), and the test case moved to the flagged list. Prototype `J/proto2.py`, `hash_raw_buffer`, over all 954 commits: it finds
  the sites of 887740c48 and 8c1c41491 (and 530762857, the same line on another branch) and nothing there after the fix. Live hits: 2, both in the
  newest mlframe; autopsia, social, pyutilz, finance, llm_bench: 0.
  - True: `wrappers/rfecv/_fit_init.py:431`, `memoryview(np.ascontiguousarray(_x_arr))`. Run: `_hash_X_content(50, <50 x 1 datetime64 matrix>)`
    raises `ValueError: cannot include dtype 'M' in a buffer`. mlframe's own regular expression does not see this spelling.
  - False: `wrappers/rfecv/_validate.py:136`, the array is the `uint64` result of `hash_array`. Needs a marker, or a list of functions with a fixed dtype.

  An array handed over directly must stay clean: hashlib never asks it for a format. My first prototype reported it, and four of its six live
  hits were false for that reason (shown by running `_full_y_content_hash`, `_full_x_content_hash` and `_full_target_content_hash` on dates).

  In the same function, add the xxhash names that `_HASH_CONSTRUCTORS` (lines 56-59) lacks: `xxh3_64_digest(a.tobytes())` is reported,
  `xxh3_64_intdigest(a.tobytes())` is not. No live call is hidden by that today. BEHAVIOUR CHANGE: 2 findings in mlframe.
- **Alternative reading:** the gate is named after the copy, and this form makes none. Then the rule belongs in a gate of its own; what cannot stay is a
  test that lists the form as clean beside a docstring that calls it broken.
- **Disposition:** RESOLVED in 9e8936a. A raw .data or memoryview of an array fed to a hash is reported, and the xxhash names are complete.

## 50-U9 (P3) `init-rewrites-param` of `ml_api_contracts` misses a parameter that is rebound before it is stored

- **Evidence:** `src/py_ci_shared/ml_api_contracts.py:112`: `if not (isinstance(value, ast.Name) and value.id == t.attr)`. The stored value is judged
  by its spelling, so `self.p = other` is a finding and `p = other; self.p = p` is not. One constructor in both spellings (`J/demos.py`, part 4):

  ```python
  class Ranker(BaseEstimator):
      def __init__(self, n_estimators=100, n_epochs=None):
          if n_epochs is not None:
              n_estimators = n_epochs
          self.n_estimators = n_estimators
          self.n_epochs = n_epochs
  ```

  `find_ml_api_contracts`: `[]`; `ca.constructor_param_overwritten`: `[]`. With `self.n_estimators = n_epochs if n_epochs is not None else n_estimators`
  in place of the first three lines of the body: `[(5, 'init-rewrites-param')]`.

  mlframe repaired this by hand in 9e094ad2d (2026-11-24): "`__init__` overwrote random_state with the deprecated seed, so get_params() no longer
  returned the caller's value and broke the sklearn parameter contract" (`transformer/_suite_adapter.py:97-98`, `random_state = seed`, then
  `self.random_state = random_state`). The gate reports nothing on the tree before the fix.

  The newest mlframe has the same two lines twice in `MLPRanker.__init__`: `training/neural/ranker.py:476-477` (`n_estimators = n_epochs`) and
  `:491-492` (`random_state = seed`). Run on the real class (`J/demo_oof/run_rest.py`):

  ```
  MLPRanker(n_epochs=5).get_params()['n_estimators'] = 5
  clone after set_params(n_estimators=50) raises RuntimeError: Cannot clone object ...Ranker(n_epochs=5, n_estimators=50), as the constructor
  either does not set or modifies parameter n_estimators
  ```
- **Impact:** a grid search over `n_estimators` on an estimator that was built with the alias stops with an error that names neither the alias nor the
  line. The rule exists for this contract and catches only the direct spelling.
- **Proposed fix:** also report `self.p = p` when the same `__init__` stores to the name `p` above that line. Prototype `J/proto.py`,
  `init_param_rebound`: finds `_suite_adapter.py:98` before 9e094ad2d, silent after it. Live hits: the two lines of `ranker.py`, both real; autopsia,
  social, pyutilz, finance and llm_bench: 0. BEHAVIOUR CHANGE: 2 findings in mlframe.
- **Alternative reading:** the docstring says "anything but the bare parameter p", and `self.p = p` is the bare name. But it gives the
  `get_params`/`clone` round trip as the reason, and that breaks in both spellings.
- **Disposition:** RESOLVED in 9e8936a. A parameter rebound above the store is reported.

## 50-U14 (P3) `import_side_effects` reports a write inside `if __name__ == "__main__":` as a write on import

- **Evidence:** `src/py_ci_shared/import_side_effects.py:84-106`, `_import_time_nodes` ("Every node evaluated at import time: module-level `if`/`try`/`with`/`for`
  bodies ..."), walks into every module-level `if`, the main guard included. No import runs that block. The file `J/env_main/tests/test_x.py`:

  ```python
  import os


  def test_x():
      assert True


  if __name__ == "__main__":
      os.environ["CUDA_VISIBLE_DEVICES"] = ""
      import pytest

      pytest.main([__file__])
  ```

  `find_import_time_env_mutations`: `(1, ["test_x.py::os.environ['CUDA_VISIBLE_DEVICES'] = ''"])`. `assert_no_new_import_time_env_mutations` fails with "1 module(s) write
  os.environ at IMPORT time, which leaks into every later test the same xdist worker runs".

  The sibling gate leaves the block out (`import_time_global_side_effects.py:81-82`, `_core/shared_helpers.py:202`, `is_main_guard`).
- **Impact:** the message is false and the advice ("use monkeypatch.setenv in the test or a fixture") does not apply. The write is already where mlframe moved such
  lines to in 21004a260 and ed74d498b. No test file of the consumer copies has the case today (8591 files read). `import_time_env_mutations` is
  public, so whoever reuses it gets the same false hits: with it, 2 of the 8 device-mask hits of my first count for 50-U13 were `__main__` blocks.
- **Proposed fix:** in `_import_time_nodes`, for a node with `is_main_guard(node)` go on with `node.orelse` only; a test for the block and one for its
  `else`. No green consumer turns red: a baseline entry for such a line would become stale, and no consumer copy has such a line.
- **Disposition:** RESOLVED in 9e8936a. The block under the main guard is not run by an import.

## 50-U17 (P3) New gate: a test that searches a folder for offenders passes, or skips itself, when the folder is gone

- **Evidence:** a test takes its folder from `Path(__file__).parents[N] / "a" / "b"`, walks it, collects offenders and asserts that there are none. `glob`, `rglob` and `os.walk`
  give nothing for a missing folder and raise nothing. After a move of the package, or with a wrong `N`, such a test is green and checks nothing.

  A gate that was dead for 142 days: mlframe `tests/test_meta/test_filters_numba_invariant.py` (2026-05-10) looks in `parents[2] / "feature_selection" / "filters"`. d7400dcf2
  (2026-05-15) moved the package below `src/`; ef3448d85 (2026-10-04) corrected the folder ("it used to look in a directory that does not exist"). The actual test on the actual
  package of that day (`J/demo_floor/`):

  ```
  SKIPPED [1] tests\test_meta\test_filters_numba_invariant.py:50: filters package not present yet
  ```

  With nothing changed but the folder it fails with eight lines, e.g. `fleuret.py imports @njit symbol(s) ['evaluate_gain'] from sibling evaluation.py (should live in
  _numba_utils.py)`. Six commits of 2026-10-13 (509751a83 to 631290393) repaired them.

  Commits that added a floor to such tests by hand: 2a733f0ba (2026-11-23: "If the root path was derived wrong, the scan found nothing and the test passed as clean"), cd168726d
  (2026-09-26, twelve gates: "a broken root path used to report clean"), bd8e212f4 (2026-09-08).
- **What exists:** this package asks it of its own gates (`README.md:622`, "An empty scan fails"). For the tests of a consumer there is only
  `src/py_ci_shared/gate_population_canary.py`, which judges a module that defines `_build_offending_set` (line 135). On the files before ef3448d85, 2a733f0ba and cd168726d
  `find_gates_without_population` gives `[]`, `vacuous_loop_assertions` gives nothing, and none of the 108 code_audit scanners speaks of the empty walk (`J/hits/scan_floor_gates.txt`).
  `ca.nondiscriminating_test` reports the dead gate for another reason ("no-assert": it raises AssertionError itself), and the work on that list is what brought it to light. mlframe
  has a gate of its own, `tests/test_meta/test_scanning_gates_fail_closed.py`: text patterns, one folder, 40 names excused. The dead gate was among the excused names from the day that
  gate was written (bd8e212f4).
- **Prototype**, two rules:
  1. `J/scan_floor2.py`: every judgement of the test passes when the walk finds nothing, and no other test of the module would notice (a floor on the same walk, an assertion or a read
     at or below the same folder). `pytest.skip` for a missing folder is no floor. Silent when the walk starts at the test's own folder or above it, and for lists and baselines whose
     entries must still exist (they fail loudly on an empty walk).
  2. `J/scan_empty.py`: the folder, worked out from the constants, does not exist among the tracked files.

  On the dead gate rule 1 speaks from the day it was written and rule 2 from the day of the move; both are silent after the repair (`J/scan_floor_first_day.py`). Rule 1 finds one of the
  two tests of 2a733f0ba before the fix and nothing after it (the other test failed loudly on an empty walk already), and one of the twelve of cd168726d (seven had another
  judgement that fails on an empty walk, one names the folder in a second test, which the prototype takes for a floor, three start at `mlframe.__file__`, which it does not follow;
  `J/scan_floor_recall.py`).

  Rule 2 on 30 older revisions of five repositories, 1243 walks with a known folder: the dead gate (at five revisions) and nothing else. Today: none of 389 walks.

  Rule 1 on the newest commits: 34 hits in 29 of the 557 test files that walk a folder: mlframe 11, autopsia 11, this package 6, social 3, llm_bench 2, pyutilz 1. All 34 read, and each one
  run in a tree that holds the test files and nothing else (`J/scan_floor_empty_tree.py`): 33 pass, 1 skips itself with the words of the dead gate (mlframe
  `tests/feature_selection/regression/test_mrmr_fe_pairs_and_categoricals.py:961`, "filters/ package not found at expected repo-root-relative path"). None is false by the rule. Examples:
  autopsia `tests/test_meta/test_reasoner_has_no_llm.py:32` (the boundary "LLM proposes, the structured layer disposes"), social
  `upwork/new_scraper/dashboard/tests/test_section_subtitle_usage.py:36`, and here `tests/test_core_git.py:135` and `:157`, `tests/test_source_segment.py:48`, `tests/test_try_star_gates.py:33`,
  `tests/test_gates_use_shared_traversal.py:102`, `tests/test_external_audit_citations_name_their_repo.py:19`.
- **Impact:** the folders of all 34 tests exist today (`J/scan_floor_roots.py`), so none is blind now. The loss comes with the next move of a folder, and nothing says so: in mlframe it lasted 142 days, the last 26 of them with a
  gate for this very case that excused the file by name.
- **Proposed fix:** a gate `scan_without_floor` beside `gate_population_canary` with both rules (rule 2 as an error, rule 1 with the usual marker and reason), and a small helper like mlframe's
  `assert_scanned_enough(count, what, minimum)` so that the repair is one line. The conditions of the prototype matter: its first version, without most of them, reported 61 tests in
  social instead of 3. BEHAVIOUR CHANGE for a consumer that turns it on: the numbers above.
- **Not seen by it:** a walk inside an imported helper or a fixture, a tool that reads the files in a child process (61ada7873), a folder below `package.__file__`, and
  `@pytest.mark.parametrize` over an empty `glob`, which pytest skips.
- **Alternative reading:** a missing folder breaks other tests too, first of all the import of the package. That is true for the package, not for a constant with a wrong `N` or a folder that moved
  inside the repository; the case above had both, a working import and a dead gate.
- **Disposition:** RESOLVED in f04fde2. A new gate with both rules and the helper assert_scanned_enough.

## Considered and not raised

The ids are those of `J/classes.md`, which also names the commits. "Covered" means that the gate was run on the files before the fix, unless the line says otherwise.

- E02, except BaseException / broad except around a background computation (566851c49): covered. `ca.bare_except` reports 566851c49 on the changed line.
- E03, exception used as a dtype test, WARNING on the routine case (5 commits): specific to mlframe. five commits, three sites (two of the commits are the same change on another branch); the sign is mlframe's own helper `_is_numeric_column`.
- E05, except clause that can never fire (4 commits): covered in part. `ca.unreachable_import_fallback` reports 8bcf52282 (3 findings). `except NameError` around names that are always bound: 93739ee10 and dffb9650b; the prototype `nameerror_guard` (`J/proto3.py`) finds both, has no live hit, and the code is dead but harmless. c409d5f8c is one guard written twice.
- E06, except clause narrower than the failures it must cover (3 commits): no common shape. a missing CUDA error class, a missing pickling error, a missing unpickling error; the prototype finds 7fe6dc751 only and nothing in current code.
- E07, warning inside a hot loop with no throttle (2 commits): covered. `ca.unthrottled_hot_loop_log` reports 28b0067e4 (9 findings); 99657dbd4 is a function that is called once per trace, its source has no loop.
- E08, check fails open: an exception or a NaN reads as success (2 commits): no common shape. a flag that stays "trusted" after an exception (8e6948718) and an `argmax` over NaN (4bfaefba7).
- E09, one try (or one import statement) covers several independent items (2 commits): no common shape. one `try` around a list of warm-up calls (2a13da8cd), one import statement for several libraries (3e40c7c50).
- E10, exception path discards state already computed (6d3856c4c): one commit only.
- E11, keyword the callee lacks, caught and turned into a decline (e1a3337e6): one commit only.
- E12, failed measurement recorded as 0 (97ff626ea): one commit only. a benchmark.
- V01, assert / bare AssertionError as runtime validation in library code (9 commits): covered. `value_bearing_asserts` reports 4 of the 9 commits; the other five are mostly `assert x is not None`, which the gate documents as type narrowing. A prototype for that form had 5 live hits, 4 of them false.
- V02, script reports a failure but exits 0 (4 commits): measured, not worth a gate. two of the commits share a shape (603153edb, and e6d1979f3 outside the class); the prototype `failure_exits_zero` has 7 live hits (6 per-arm handlers of mlframe benchmarks, 1 probe of autopsia), none a defect.
- V03, library code exits the interpreter or changes process state on import (3 commits): covered, but for one commit. `systemexit_in_library` reports 2143923c8 and 65d565583; ed74d498b is part of 50-U13.
- V04, config object silently ignores unknown keys (2 commits): no common shape. a pydantic model without `extra="forbid"` (44d7846e1), an estimator's own `set_params` (ecce8fd69).
- V05, validation placed after side effects (cb23efaa1): one commit only.
- V06, empty collection reached by index, min/max, argmin or integers() (9 commits): not visible in the source. nine commits, each with its own guard on its own quantity; an index or a `min()` does not show that the sequence can be empty.
- V07, division whose denominator can be zero (4 commits): not visible in the source. four formulas; a denominator does not show that it can be zero.
- V08, parallel sequences of different length, or subset by different selections (5 commits): no common shape. five commits, five meanings of "same length"; `zip` without `strict=` is ruff B905.
- V09, ordering comparison with an optional value and no None check (fda055bb5): one commit only. mypy reports the shape when the value is typed as optional.
- V10, compiled kernel called past the wrapper that checks its input (2 commits): not visible at the call. two commits: the length check lies in a wrapper that another caller goes round.
- V11, estimator accepts NaN or inf where its siblings refuse (4 commits): a decision, not a sign. which input an estimator has to refuse.
- K01, cache keyed by id(), a buffer address or a repr of an array (7 commits): outside the gate, no common shape. `id_keyed_cache_validates_identity` reads module-level dicts keyed by `id()`. None of the seven is one: two change tests, two caches held a weak reference or the array, one key is a `repr`, one is a buffer address on an instance, one commit adds a cache. A prototype for `repr` keys had one true live hit (mlframe `suite_artefact_cache.py:581`); the others were false.
- K02, cache key omits an input that changes the result (6 commits): not visible in the source. six commits, both cache-key gates silent; which input belongs in the key is knowledge about the function.
- K03, order-insensitive combination of per-row hashes (3 commits): one commit only. e996dd22a in the package; e9fc5e073 adds mlframe's own check for it, b3ca41c11 combines column codes. The prototype finds e996dd22a and nothing live.
- K05, hash of an object array takes PyObject pointers (2 commits): covered. `hash_fed_by_array_copy` reports 9cd0b5e68 (8 findings); ac6d327b2 collects the bytes in a list first.
- K06, string iterated as a sequence when a key is built (9377a2708): one commit only.
- K07, integer keys widened to float before hashing (86659586f): one commit only.
- K08, cache entry or signature tuple changed its layout, a reader or writer did not (3 commits): not visible in the source. the writer and the reader of a tuple lie in different modules; two of the three commits change tests.
- K09, algorithm version constant not bumped (2 commits): not visible in the source. whether a change needs a new version number is a decision; `content_hash_version_bump_gate` exists for repositories that declare it.
- K10, fingerprint over another subset than the one consumed (b8991e1c7): one commit only.
- K11, tuning cache: name, version, grid or key that does not match the call (3 commits): covered in part. `cuda_ktc_residency` reports 94fe544e4 (2 findings); f59628b39 and 1586ed484 are rules of mlframe's own tuner.
- K12, dict comprehension overwrites on a key collision (4 commits): no common shape. four commits refuse duplicate names, alphas, scenarios and columns; which keys can collide is not visible.
- K13, dict.get default hides a missing key (2 commits): no common shape. a score that is missing (fce6da0e8), a dtype name that is unknown (8775074fc); `.get(key, default)` is right far more often than wrong.
- K14, cached object keeps state that cannot be cleared (8a73692bd): one commit only.
- K15, eviction acts on a subset of what the byte count counts (8444429b4): one commit only.
- K16, lru_cache over arguments that may be unhashable (5562d23d7): one commit only.
- K17, ids normalised in one path and raw in the other (2 commits): no common shape. a join key (7a1e9cbd6), a missing group id (9a0d020da).
- T01, module-level cache or scratch changed without its lock (7 commits): covered. `check_then_act_outside_lock` and `module_cache_thread_safety` report 3e4d36e43, 40fe49118 and e74a56249. b68bd2932 is a harmless `pop` (documented), 9780ee98a and f9202e5f6 are scratch buffers, 0e68d713f belongs to T03. The prototype `unlocked_here_locked_elsewhere` found one commit, and mostly `clear()` calls in current code.
- T02, lazy shared cache filled without a lock, or check and store in two lock blocks (3 commits): covered in part. `check_then_act_outside_lock` reports c45612090; 21509c0be writes through a helper (documented limit), 1542fd11f costs repeated work only.
- T03, prange kernel entered from a thread pool without the guard (3 commits): covered. `nested_numba_parallel_guard` reports 7e85d38b4 (5 findings) and cf193bbc3 (1), none after the fix; the commit messages quote its findings.
- T04, plain Lock taken from a weakref or GC callback (b68bd2932): one commit only.
- T05, live thread, lock or future kept on an object that is pickled (4 commits): covered. `ca.unpicklable_resource_state` reports 3 of the 4 commits; the fourth, 2f8fa52dc, kept a set of object ids (not a resource) on an object that is pickled, the only commit of that shape.
- T06, background thread not joined (eb03e2fb5): one commit only.
- T07, thread-local read on a pool worker (bd4792438): one commit only.
- T08, installed flag set before the work that can fail (b70e04891): one commit only. `state_before_work` is silent; the hits of a wider prototype were deliberate one-time flags.
- T09, attribute missing from the __setstate__ defaults (2 commits): no common shape. the two commits touch the fitted attributes of one mlframe class.
- T10, lazy attribute not built before pickling; copy.copy runs __setstate__ (2 commits): no common shape. the same class of mlframe as T09.
- T11, restricted unpickler allowlist lacks a reconstructor (2 commits): one commit only. two commits with one text on two branches.
- T12, executor or pool created without shutdown (260294224): one commit only.
- T13, lock identity is a bare pid (c9854d01e): one commit only.
- T14, resource or write outside its try/finally (2 commits): no common shape. b70e04891 and da7ef449f repair one lock file each.
- N02, NaN passes a comparison, a sort or digitize (8 commits): no common shape. eight commits: comparison, sort, `digitize`, rank, each with its own repair; `nan_admitted_by_reject_guard` and `ordinal_rank_scatter` are silent.
- N03, nan-aware reduction on an all-NaN slice (2 commits): no common shape. a leak check with several outputs and a median gate.
- N05, failed member dropped before a worst case or a mean (4 commits): not visible in the source. which members a mean must keep is a decision; `survivorship_scoring` covers the sentinel form.
- N06, statistic counts rows before the finite mask (3 commits): not visible in the source. the count and the mask are both correct expressions; their order is the defect.
- N07, astype(str) before the NA fill; the text NaN taken for a missing value (2 commits): no common shape. a fill after `astype(str)` in a benchmark (a0a1e22a4), the string "NaN" as data (0697b9a6b).
- N08, NaN left to a library default (nunique, factorize) (3 commits): no common shape. three library defaults.
- N09, narrow integer accumulator, workspace or code dtype (5 commits): not visible in the source. the width that a sum needs depends on the row count.
- N10, continuous target cast to an integer, or a user column cast without a check (3 commits): outside the gate, no common shape. `truncating_discretisation` needs a test on the number of distinct values. 2b89ffe1c has no cast, 697059659 is a float cast of a categorical, 3ff6d936a an unconditional cast.
- N11, formula for two classes applied to another target (7 commits): not visible in the source. a formula for two classes looks like any other formula.
- N12, np.array over labels of mixed types turns them into strings (2 commits): one commit only. two commits with one text on two branches.
- N13, column or index labels that repeat (5 commits): not visible in the source. a label lookup does not show that labels can repeat.
- N14, numpy dtype predicate on a pandas extension dtype (412d8fa91): one commit only.
- N15, dtype or kind test that leaves out equivalent types (2 commits): no common shape. a dtype list and a list of kinds.
- N16, float() of a size-1 array; 0-d argument made 1-d; float32 kept by float() in numba (3 commits): no common shape. three different numpy and numba rules.
- N17, or/truthiness replaces a valid 0 or an empty value (3 commits): covered. `ca.default_via_or` reports cf193bbc3 and a3f3f22b7, `optional_truthiness` 1b9278557 (none after the fix).
- N18, whole array cast before the row subsample is taken (0d498d103): one commit only.
- N19, JSON and NaN: written as NaN, or read back as null (2 commits): no common shape. a benchmark that writes NaN (e6d202e0f), a scan that reads `null` back (8c6b8a425).
- N20, isclose with its default relative tolerance (2 commits): one commit only. the second commit is its test.
- N21, exact zero test on a float with rounding noise; tolerance below the dtype (3 commits): no common shape. two commits are one change on two branches; the third widens a tolerance.
- N22, overflow: reciprocal for divisor one, uint64 LCG interpreted, a/(hi-lo) of a subnormal width (4 commits): no common shape. three arithmetic limits in four commits (two are one change on two branches).
- N23, off-by-one bound (randint high, window walk) (2 commits): no common shape. an upper bound of a tuning range, a window walk.
- N24, ravel or broadcast of a 2-D target or probability (3 commits): not visible in the source. `ravel()` does not show that the target has two dimensions.
- N25, names recovered by splitting on a separator the names contain (3 commits): not visible in the source. whether a name can contain the separator is not known at the `split`.
- N26, timestamps differenced without unit detection (2 commits): no common shape. integer timestamps, monthly bins.
- N27, output written by position into named columns; assign(**columns) (2 commits): no common shape. a transform that changes the width, integer column labels.
- N28, library call with arguments in the wrong order or a method the flag forbids (2 commits): no common shape. an argument order of scipy, a method of scikit-learn.
- N29, host numpy call on a device array (7efc1e77b): one commit only.
- N30, tie order of argpartition taken as the output order (71da4b92d): one commit only.
- S01, seed or order from str hash, set iteration or a module-level generator (5 commits): covered in part. `ca.salted_hash_seed` reports b96a06d80 and 52afdba59. 1fd5005b4 changes tests, 00f443689 is a module-level generator, 190f0eef9 iterates a set of names into a design. For the last one a prototype exists (`set_order_into_sequence`, `J/proto3.py`); it was not measured.
- S02, seed None becomes OS entropy or pid^id (2 commits): no common shape. `default_rng(seed)` with None is documented as clean in `unseeded_rng_fallback`; the two commits are a missing base seed and a guard cell.
- S03, seed built by XOR or shift that collides (2fe7df829): one commit only.
- P02, parameter not passed on in one branch; keyword default chosen when the caller omits it (2 commits): no common shape. `optional_collaborator_wired` is silent on the repaired lines; a branch that forgets one argument (66625c4c5), a new keyword that 49 call sites have to pass (bcadb7252; the tests that it broke are 50-U16).
- P03, caller's frame, dict or list changed in place (7 commits): covered. `caller_frame_mutation` reports 28b9d8e05, 3d80530d1, 103a56e6a and 6ca87e26b (none after the fix); the other three change a name that was bound elsewhere (documented limit). A wider prototype had 8 live hits, none a defect.
- P05, field-by-field copy of a config drops fields (d206ed4b1): one commit only.
- P06, keyword passed both explicitly and through **kwargs (23328486c): one commit only.
- P07, default injected over a value the user set (2 commits): no common shape. two settings, each with its own rule for "the user set it".
- P08, fitted state set on one construction path but not on another; not reset at a refit (5 commits): not visible in the source. which attributes a refit has to reset is knowledge about the class.
- P09, caller drops a flag that is returned with the array; tuple read as an object (2 commits): no common shape. a dropped layout flag, a wrong level of a namespace.
- P10, predict applies fewer mappings than fit (2 commits): not visible in the source. fit and predict lie in different functions and the mapping is data.
- P11, module attribute of a third-party library replaced for every importer (4431a39d8): one commit only.
- P12, private name of another package or library imported (5 commits): covered. the territory of `private_imports` and `cross_package_private_names`; 809f08ea6 and 7d8a05838 quote their findings. Not run here: both need the list of packages.
- P13, optional dependency imported eagerly or without a guard (3 commits): outside the gate. all three imports were guarded or inside a function; the defect is the cost or the crash of the import itself.
- P14, import cycle (144cf88dc): covered. `import_cycles` and `ca.import_cycle` report 144cf88dc.
- P15, name bound twice at module level (4 commits): harmless. the second assignment was identical to the first.
- P16, name unbound, bound on one branch only, or rebound by a loop variable (4 commits): covered. `possibly_unbound_local` reports 1c0f7b878 at the line that reads the name and is silent after the fix; undefined names are ruff F821.
- P17, unreachable statement (2 commits): covered by other tools. vulture and mypy report unreachable code.
- P18, function implemented, never called in production; public stub with a pass body (5 commits): covered in part. `uncalled_functions` and `ca.dead_public_callable` report 2cbc51f90 and a2e9da418 on the changed lines. Their findings in the files of dc59ff324 and d76d6334f are still there after the fix (the replay tree holds only the changed files, so callers elsewhere are not seen); silent on 507935a3a.
- P19, copies of one rule that diverge, in the package or in a test or bench (13 commits): covered in part. the three duplicate gates report 3b54b348c and 0b21de7c1. They are silent on the other 11, run on trees that hold only the changed files (the second copy may lie in another file); not checked on whole trees.
- P20, deprecated alias returns its value without a warning (1ccaba133): covered. one commit; `deprecated_docstring_without_warn` reports it (hpo.py:205, nothing after the fix).
- P21, logger named after another module; message with unformatted braces; hard-coded count (3 commits): no common shape. three texts of log lines and reports.
- P22, __all__ exports third-party names (198c7cf06): one commit only.
- P23, function annotated bool/int/str returns an Any value (2 commits): covered by other tools. mypy (`warn_return_any`); both commits repair its findings.
- P24, Path / encoding: open() without encoding (b96a06d80): one commit only. rejected before as 50-S7.
- P25, non-ASCII text in print or log (2 commits): covered. `ca.console_unicode` reports both commits.
- D01, docstring or comment states another default or behaviour than the code (17 commits): prose. 17 commits. The prototype `docstring_default` finds one of them and has 6 live hits, at least 2 false.
- D02, docstring promises a warning the body never emits (6a201d0e1): one commit only.
- D03, comment names a symbol that no longer exists (fdab17b93): one commit only.
- D04, path, line anchor or generated document out of date (4 commits): covered in part. `ca.stale_source_citation` reports 8f326c515 (7 findings, none after); its findings in the files of 8f22edfc5 and 09d49ede6 are still there after the fix; d9f91b999 refreshes line numbers in a Markdown file.
- D05, tracker or allowlist names something that does not exist (5 commits): covered. the territory of `audit_disposition_parity` and `disposition_test_references`; the entries lie in Markdown.
- D06, review marker on a line the gate does not read (8c1c41491): one commit only.
- Q03, assertion that holds for almost any result (8 commits): covered in part. `ca.nondiscriminating_test` and `ca.tautological_is_not_none_only_test` report 6 of the 8 commits (6dce0f46c and 17733b2b0 on the changed lines; the findings of dd978593f, 5460fb8fb, 7c5858266 and 30caee198 are gone after the fix); c36a49eff and 883031e3f are weak bounds, which only a mutation shows.
- Q04, broad except inside a test hides the failure (8 commits): covered. the four gates of the class report all 8 commits (7c5858266: 2 findings before the fix, none after).
- Q05, skip decided after the code under test ran (4 commits): covered. `nondiscriminating_shapes` (skip that is decided late) reports d505f6b44 (1 finding) and 0f0222937 (10), none after the fix.
- Q06, test pinned to the source text of production code (13 commits): covered. `ca.source_text_assertion` reports 11 of the 13 commits.
- Q07, test imports or patches a name that moved or went (5 commits): covered. `unresolved_imports` reports 2b05e2a28; 2fe7df829 quotes it. The other three hold no unresolved import: d9f91b999 repairs tests for a host without cupy, 6feaf49c8 patched a function that the code no longer calls (the tests failed loudly), 0bb3a527a is 50-U15.
- Q08, test asserts on the wall clock or sleeps (4 commits): covered. 3 of the 4 commits are reported by the wall-clock gates.
- Q11, test reads the peak of tracemalloc, which counts every thread of the process (2 commits): one commit only. two commits with one text on two branches.
- Q12, test imports an optional package without a skip (2 commits): not visible in the test. the test does not import the package itself; a module of the product does, inside a function.
- Q13, test depends on the machine: an environment flag, an optional library, a platform (2 commits): not visible in the source. the machine is the condition.
- Q14, stale expectation after a change of a default, an exception or a layout (5 commits): not visible in the source. a stale number looks like a correct one.
- Q15, bit-exact comparison of two float implementations; dict equality with NaN (3 commits): not visible in the source. whether two implementations agree to the last bit is arithmetic.
- Q16, test or reference pinned to one seed or built from other data (5 commits): covered in part. `cuda_parity_test_shape` reports 6911aa094 (25 findings); the choice of a seed or of reference data has no sign.
- Q17, evaluation on rows used to fit or select; causal feature reads the future (5 commits): not visible in the source. which rows were used before is data flow through several functions.
- G01, precision keyword or double literal in a templated kernel (3 commits): covered in part. `cuda_kernel_fp_types` and `cuda_kernel_pointer_types` report 21004a260. Their two findings in the files of 58ac3eb31 are still there after its fix, so they are not the repaired defect; bb9f86596 is a speed commit (tied columns with many levels are counted on the device), it repairs no wrong type.
- G02, literal block size, unsynchronised timer, sort around the guard (4 commits): covered in part. `cuda_launch_geometry` reports bcca1e22f, `gpu_timing_sync` dd978593f. The two findings of `cuda_device_idioms` in the file of 40b746034 are still there after its fix; 2dbac9c4f replaces `cp.sort` by a helper of mlframe that guards the memory, a rule of that project only.
- I01, pins of one tool disagree, or the pin lacks a module the repository imports (3 commits): covered. the territory of `ci_pin_version_skew` and `pinned_tool_versions`.
- I02, exclusion hides a directory from every gate (3 commits): no common shape. three settings of three tools.
- I03, shallow checkout for a gate that reads the history (c74dae044): one commit only.
- I04, pytest filterwarnings names a class of an optional package, or ignores everything (2 commits): one commit only. the blanket filter of d65d1a5e3 is covered by `import_time_global_side_effects`.
- I05, registry scan loses its entries when a wrapper goes (360c985d1): one commit only.
- L01, size guard, budget, gate or branch with the wrong meaning (14 commits): not visible in the source. 14 commits: a wrong comparison, budget or branch looks like a right one.

Ideas beside the classes:

- `assert all(... for x in xs)` with nothing that says `xs` is not empty: six commits added such a floor (d16dcdf15, 90756853b with b533b23f1, 6dce0f46c, 8c1c41491, 1f010c3fc; `J/all_floor_history.py`). Covered: `ca.vacuous_empty_pattern_match` reports 6 of the 10 lines, and those that it leaves alone have a floor nearby (`J/all_floor_who.py`).
- The reexport scanner `ca.patch_target_is_a_reexport` has the same dependence on its root as 50-U16 in mlframe and pyutilz (one run over the source, one over the tests). It finds nothing with the whole tree of pyutilz or with a third of mlframe, so there is no loss to show.
