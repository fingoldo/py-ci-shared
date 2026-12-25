# 58 preventive_meta_tests: round 2026-12-22 (U)

**Commit audited:** 9c77ed4 (v1.23.27). All prototypes ran on a `git archive` of that commit, not on the working tree.

**Scope:** all reports of this round with the skeptics' verdicts. Refuted findings are ignored (40-U3, 40-U18, 42-U7, 42-U13, 47-U6, 49-U5, 53-U4).
The rest, the "missed" ones included, is grouped by root cause. For each cause that a test can hold there is a check. Each check catches at least
two findings of this round or one P1, and each one fails on 9c77ed4.

**Method:** every check exists as a prototype and was run; the output below is real, long lists are shortened and marked. The prototypes are in
`D:/Temp/AppData/Local/Temp/claude/s/082196310064/scratchpad/audit_U/58/proto/`. That folder is temporary: copy what you want to keep. Python
3.11.5 on Windows 10, one process at a time. "Catches" lists findings by the severity after the verdict. A finding without a "Catches" line is a new
defect that a prototype found; nobody has checked those a second time.

One slip against the brief: my first four short pytest runs started xdist workers, because `tests/conftest.py` picks a worker count when `-n` is
absent. I repeated all four with `-n 0`; the results were the same. For 58-U26 and 58-U28 I ran single test files of `tests/code_audit/`
(48 and 26 files) a few files per process, never the directory.

**Not covered:** see the end of the report.

## Root causes and what holds them

32 checks and 14 new defects. The checks hold 128 of the 206 findings that were not refuted: all 4 P1, 35 of 36 P2 and 89 of 166 P3. A defect that two
reports describe counts twice.

| Root cause | Findings (P1/P2/P3) | Held | By |
|---|---|---|---|
| A rule knows one spelling of the code | 28 (0/4/24) | 19 | 58-U6 9, 58-U25 4, 58-U26 3, 58-U14 2, 58-U16 1 |
| One fact is written in several places | 25 (0/5/20) | 22 | 58-U9 5, 58-U12 5, 58-U11 4, 58-U19, 58-U37, 58-U43, 58-U38 2 each |
| A gate describes another program from memory | 20 (0/4/16) | 20 | 58-U23 13, 58-U15 5, 58-U10 2 |
| A test has one shape of its input | 19 (0/0/19) | 7 | 58-U23 4, 58-U9 2, 58-U15 1 |
| Prose says something else than the code | 19 (0/0/19) | 5 | 58-U40 2, 58-U42 2, 58-U18 1 |
| Two sessions overlap, or a run ends early | 18 (0/7/11) | 12 | 58-U5 4, 58-U30 3, 58-U21 2, 58-U22, 58-U3, 58-U10 1 each |
| Each gate reads its opt-out marker in its own way | 11 (0/1/10) | 10 | 58-U8 5, 58-U28 4, 58-U38 1 |
| The scope of one rule is too wide or too narrow | 10 (0/1/9) | 0 | |
| A cached answer depends on something that the key does not hold | 8 (0/6/2) | 7 | 58-U4 6, 58-U44 1 |
| A command line accepts or ignores what it does not know | 7 (1/1/5) | 5 | 58-U1 2, 58-U22, 58-U39, 58-U9 1 each |
| The release path skips the repo's own checks | 6 (1/4/1) | 5 | 58-U3 5 |
| A reader drops what it cannot read | 6 (0/1/5) | 3 | 58-U13 3 |
| Errors of the audit itself | 4 (0/1/3) | 2 | 58-U20 2 |
| A POSIX idiom does damage on Windows | 3 (2/0/1) | 3 | 58-U2 3 |
| Names that nothing uses | 3 (0/0/3) | 3 | 58-U44 3 |
| Single causes | 19 (0/1/18) | 5 | 58-U9 2, 58-U18, 58-U39, 58-U38 1 each |

What to do first:

1. 58-U1, 58-U2, 58-U3: the P1. The first two stop a tool from changing or killing something on the user's machine.
2. One parametrized addition to the canary harness: 58-U6, 58-U25, 58-U8, 58-U13, 58-U14, 58-U16. It holds 24 findings,
   and every new gate gets it for free, because each gate already has a canary.
3. 58-U4: six P2 with one cause.
4. The real program as the judge: 58-U15, 58-U10, 58-U23. They hold 26 findings.
5. The tools that act on a repository: 58-U5, 58-U21, 58-U22, 58-U9, 58-U11, 58-U18, 58-U19, 58-U12, 58-U20.
6. Gates that exist and are not enabled here: 58-U38, 58-U40. Then the rest of the P3.

58-U2 is the only new shared gate. The other checks widen a gate, a tool or a test file that exists, or add a test beside it. The table "What
to widen" near the end names the place for each one.

## 58-U1 (P1) New rule for `entry_points_resolvable`: a command that checks its `argv` parameter but is started without one
- **Catches:** 56-U4 (P1), 56-U5 (P2). Same class, not reported by this rule: 57-U18, 44-U28 (bad input through the real command line).
- **Evidence:** the rule looks at every function that a module's `if __name__ == "__main__"` block, or a `[project.scripts]` target, calls with no
  argument. It reports one that has a parameter with the default `None`, uses it, and neither reads `sys.argv` nor passes the parameter to
  `parse_args` or to a function that does. Output on 9c77ed4 (`proto/argv_entry.py tree`, 1.9 s):
  ```
  == tree: 51 entry point(s), 2 finding(s)
    src/py_ci_shared/install_safe_hook.py:142: [entry-ignores-argv] main() uses its argv= parameter, but it is started as main() and never reads sys.argv
    src/py_ci_shared/setup_env.py:163: [entry-ignores-argv] main() uses its argv= parameter, but it is started as main() and never reads sys.argv
  ```
  The other 49 entry points are quiet. Consumers, read only: pyutilz 15 entry points, llm_bench 1, social 163, finance 0, no finding in any of
  them. mlframe was not scanned.
- **Impact:** `install_safe_hook.py:144` is `check = argv == ["--check"]`, and line 163 is `raise SystemExit(main())`. So `--check` from a shell
  patches the hooks. The tests pass the list themselves (`tests/test_install_safe_hook_check.py:52`: `mod.main(["--check"]) == 1`), so they
  never take the path a user takes. The same blind spot hid `setup_env`.
- **Proposed fix:** add the rule to `entry_points_resolvable` (it already walks `[project.scripts]`) and let it also read the `__main__` blocks.
  Add one table test in this repo that starts every `python -m py_ci_shared.<tool>` with an unknown flag, in a throwaway repository and with a
  temporary home, and expects exit 2. Do not run that test before the two entry points are fixed: today both commands act on the real machine
  whatever flag they get. BEHAVIOUR CHANGE only for a consumer that has such an entry point; none was found in the four scanned.
- **Disposition:** RESOLVED in aa69410. The proposed check or fix is in place.

## 58-U2 (P1) New gate `signal_zero_probe`: `os.kill(pid, 0)` used as a liveness test
- **Catches:** 45-U3 = 57-U11 (P1), 45-U2 (P3).
- **Evidence:** the rule reports `os.kill(x, 0)` with a literal 0, also through `from os import kill` or `import os as o`, unless a test of
  `sys.platform`, `os.name` or `platform.system()` keeps Windows away from the call. A name bound to 0 is not seen. Output of
  `proto/signal_zero.py` (1.7 s, 9c77ed4 is `tree`):
  ```
  == cases/kill_pyutilz: 0 finding(s)
  == tree: 2 finding(s)
    packages/host_gate_lock/host_gate_lock.py:129: [signal-zero-probe] os.kill(pid, 0) is a console control event on Windows, not a liveness test
    src/py_ci_shared/host_gate_lock.py:129: [signal-zero-probe] os.kill(pid, 0) is a console control event on Windows, not a liveness test
  ```
  In a sample file with ten functions it reported the five bad ones and none of the five correct ones. `kill_pyutilz` is a copy of the guarded
  probe in pyutilz, and the rule is quiet on it. `git grep` found no such call in llm_bench, finance or social. mlframe has one `killpg`, which
  is another function.
- **Impact:** on Windows signal 0 is `CTRL_C_EVENT`, so the probe can stop the process it asks about (45-U3 reproduced it). No test in the repo
  names `_probe_os`: the lock's tests inject `alive` or install a fake psutil. A static rule does not need the missing test.
- **Proposed fix:** a small shared gate with a canary, and `_probe_os` rewritten with `OpenProcess` on Windows. The two copies of the module are
  equal byte for byte, so both change. BEHAVIOUR CHANGE for a consumer that has the unguarded call; none was found.
- **Disposition:** RESOLVED in aa69410. The proposed check or fix is in place.

## 58-U3 (P1) `release_guard.py prepare` should refuse a tree that the repo's own fast hooks reject, and a clone without hooks
- **Catches:** 56-U1 (P1) = 46-U1 = 43-U4, 46-U10 (P2), 56-U2 (P2), and with the stage comparison 57-U20 (P2).
- **Evidence:** two questions at the moment a release is prepared. Does each fast blocking hook pass on the tree that gets the tag? Is there an
  installed hook file for every stage that `.pre-commit-config.yaml` uses? Output on 9c77ed4 (`proto/prepare_preflight.py`, 2.8 s, exit 1):
  ```
  ::error::hook ruff-blocking fails on the tree to be tagged (exit 1):
      src\py_ci_shared\cuda_hw_tuned_literals.py:37:1: UP035 [*] Import from `collections.abc` instead: `Iterator`
      Found 1 error.
  ::error::stage pre-commit: no hook installed at .../py-ci-shared/.git/hooks/pre-commit, so its checks never ran here
  ::error::stage pre-push: no hook installed at .../py-ci-shared/.git/hooks/pre-push, so its checks never ran here
  ```
  Control: the same tree with the import fixed, run as CI (where no hook is expected), prints `preflight clean` and exits 0. The stages of the
  configuration against the ones that `install_safe_hook.py:44` knows (`proto/stage_names.py`, exit 1, shortened):
  ```
  stages used: {'pre-commit': 12, 'pre-push': 6}
  _HOOK_NAMES (install_safe_hook.py:44): ('pre-commit', 'pre-merge-commit')
  [stage-not-looked-after] pre-push: 6 hook(s) run there (mypy-blocking, ...), install_safe_hook does not know the stage
  ```
  `prepare` has no such step today. `release_local.py` has one, but the tag was made without it (56-U1).
- **Impact:** v1.23.27 was tagged on a commit that the repo's own blocking ruff hook rejects. Nothing was published, but the version is spent.
  The test suite cannot hold this: self-ci did run ruff and was red, but only after the tag had been pushed.
- **Proposed fix:** a `preflight` step in `prepare` (not in `prepare --check` under CI, where the workflow runs the same tools). The script is
  stdlib only, so it should start `python -m pre_commit run ruff-blocking --all-files` and not parse YAML itself as the prototype does. Leave
  mypy to `release_local.py`: one module alone took 94 s with a cold cache. For the hook files, repair `install_safe_hook --check` (58-U1), let it
  read the stages from the configuration, and call it here. No effect on consumers.
- **Disposition:** RESOLVED in 1697196. The proposed check or fix is in place.

## 58-U4 (P2) New test: a cached gate reads nothing that the cache key does not hold
- **Catches:** 42-U10, 42-U11, 42-U18, 42-U19, 40-U19, 46-U3 (all P2).
- **Evidence:** the test has two halves. The static half follows the calls of every `find_*` and `assert_*` function inside the package and lists
  what they read besides files: the clock, git history or refs, the git index, `PATH`, the version of this package. The dynamic half changes each
  of these in a scratch repository and asks whether `gate_cache.key_for` moves. Output on 9c77ed4 (`proto/declared_inputs.py`, 26 s, exit 1, shortened):
  ```
  key moves with: {'index': False, 'history': False, 'clock': False, 'path': False, 'version': True, '(control) file content': True,
                   'code-audit cache: interpreter': False, '(control) code-audit cache: new file': True}
  [unkeyed-input] external_fact_tables reads the clock, which the gate cache key does not hold
  [unkeyed-input] append_only_log_shrink reads the history, which the gate cache key does not hold
  [unkeyed-input] schema_snapshot_parity reads the path, which the gate cache key does not hold
  [shallow-clone] append_only_log_shrink passes on a --depth 1 clone of a repository it fails on
  [drift-input] ci_pin_version_skew is counted by corpus_drift and reads the version
  [unkeyed-input] the code-audit scan cache does not hold the interpreter version
  ```
  In total 2 gates read the clock, 8 the history, 11 the index directly, 2 `PATH`. The round's findings name some of them. New in this list:
  `closed_audit_rounds`, `git_dependency_pins`, `sibling_floor_skew` (history), `guard_population` and `schema_snapshot_parity` (`PATH`).
  `key_for` is at `_core/gate_cache.py:147`; the scan cache is at `code_audit/_scan_cache.py:151`.
- **Impact:** a cached PASS survives a change that would turn the gate red. Each such gate was found by hand; the next one will be too.
- **Proposed fix:** a test in this repo. Per input, either the key moves with it (check `key_for` with the existing `assert_key_sensitive`), or
  every gate that reads the input is on a "never cached" list that the runner obeys. The test compares that list with the static half, so a new
  gate that calls `git log` or `date.today()` fails until it is listed. Add the shallow clone case for every history gate, and the
  "reads its own version" case next to `NON_CORPUS` in `corpus_drift.py`. No BEHAVIOUR CHANGE by the test itself; keying more inputs means more
  cache misses.
- **Limits:** the static half sees calls by name. The 11 index gates are the ones that call git themselves; every gate that lists files with
  `iter_files` also depends on the index, because a tracked file under `build/` is kept. The real fix is to key the index and the refs once.
- **Disposition:** RESOLVED in 60a75e9. git, the clock and the interpreter were already part of the keys; programs looked up on PATH are now noted through _core.inputs.find_program, held by a one-door test, and the history gates have cases on a depth-1 clone.

## 58-U5 (P2) New tests for `safe_precommit`: no line of the worktree disappears, and a real commit does what the tool says
- **Catches:** 57-U10, 57-U19, 57-U21, 57-U22 (all P2).
- **Evidence, test 1:** the invariant: every line that was in the worktree at any moment of the run is afterwards in the worktree, in a file the
  banner names, or in `.git/safe-precommit-unrestored/`. The test drives the real context manager in a scratch repository and lets one event
  happen between the stash and the restore. Output on 9c77ed4 (`proto/no_loss.py`, 22 s, exit 1; only the lines of the patched version):
  ```
  patched  nothing: nothing lost
  patched  a hook fixes my file, another session saves a clean one: LOST ['OTHER-SESSION-CLEAN-FILE'], banner not printed
  patched  another session saves my file: LOST ['OTHER-SESSION-SAME-FILE'], banner not printed
  patched  another program holds a modified file open: LOST ['MY-UNSTAGED-EDIT'], banner not printed, raises CalledProcessError
  patched  the run is killed during a hook: LOST ['MY-UNSTAGED-EDIT'] from the worktree, and .git/safe-precommit-unrestored/ has no copy
  ```
  Upstream pre-commit loses the same lines in the same four events, so today the wrapper adds nothing in them.
- **Evidence, test 2:** a real `git commit` in a scratch repository, with a hook that plays the other session. Two rules: when the tool prints
  "Proceeding with the commit", the commit exists; every file in the new commit was given to a hook. Output on 9c77ed4
  (`proto/commit_stories.py`, 76 s on a busy machine, exit 1, shortened):
  ```
  ok   safe_precommit nobody else is there: commit with mine.txt, all checked
  FAIL safe_precommit another session commits the file with my unstaged edit: it says `Proceeding with the commit`, and there is no
       commit: exit 128, fatal: cannot lock ref 'HEAD'
  FAIL safe_precommit another session stages the file with my unstaged edit: the commit holds theirs.txt, which no hook was given
  2 of 3 stories fail with the wrapper
  ```
  Plain pre-commit passes all three: in the last two it refuses the commit with exit 1.
- **Impact:** the module exists to keep the unstaged work of concurrent sessions and to let the commit through. Its 6 tests each check one known
  story, and none runs git around the module. In the last two events of test 1 the text still exists in pre-commit's own patch file, but
  nothing tells the user.
- **Proposed fix:** both tables as parametrized tests in `tests/test_safe_precommit.py`, with "nothing" as the control. The fixes that make them
  green are in the four findings: save the copy before the first checkout, compare content before the rollback checkout at
  `safe_precommit.py:148`, and record HEAD and the index at the start. BEHAVIOUR CHANGE only from 57-U19: a commit that would take an unchecked
  file is refused, as plain pre-commit refuses it.
- **Disposition:** RESOLVED in 22797d1. The proposed check or fix is in place.

## 58-U6 (P2) Widen the canary harness: the same code in another everyday spelling gets the same verdict
- **Catches:** 40-U12, 40-U24 (P2), 40-U2, 40-U17, 40-U27, 49-U8 = 54-U8, 53-U2, 53-U6 (P3), and the new defects 58-U7, 58-U34,
  58-U35 and 58-U36.
- **Evidence:** `tests/test_gate_teeth.py` already runs every gate on a violation and on a clean control. The new test rewrites the Python files
  of each canary and runs the same gate again: a violation must keep its number of findings, a clean control must stay clean. Output of
  `proto/same_meaning.py` on 9c77ed4 (90 s in all; a canary that a rewrite does not change is skipped), number of gates per rewrite:

  | Rewrite | canaries tried | violation no longer reported | clean control now reported |
  |---|---|---|---|
  | `x = v` to `x: object = v` | 91 | 8 | 3 |
  | `import m` to `import m as _m` | 95 | 12 | 1 |
  | `import m; m.f()` to `from m import f; f()` | 65 | 5 | 2 |
  | `from m import f` to `from m import f as _f` | 95 | 21 | 3 |
  | import moved into the function | 64 | 4 | 0 |
  | `f(x, seed=42)` to `seed = 42; f(x, seed=seed)` | 13 | 4 | 2 |
  | `f(64, x)` to `cap = 64; f(cap, x)` | 36 | 12 | 1 |
  | `f(0)` to `f(device=0)`, and `f(x, axis=0)` to `f(x, 0)` (known signatures only) | 17 | 5 | 1 |
  | `C(x).m()` to `obj = C(x); obj.m()` | 13 | 3 | 0 |
  | `i = v; use(i)` to `use(v)` | 20 | 4 | 2 |

  Examples, one per finding:
  ```
  thread_lifecycle: [annotate] clean control now reported: seed.py:7       <- 40-U24
  predictable_tmp_path: [from-as] violation: seed.py 1 -> 0                <- 40-U17
  global_write_via_reexport_alias: [local] violation: pkg/user.py 1 -> 0   <- 40-U27
  hardcoded_seed_in_library: [extract] violation: seed.py 3 -> 2           <- 40-U12
  cuda_grid_caps: [extract-pos] violation: seed.py 3 -> 1                  <- 53-U2
  cuda_device_idioms: [by-name] violation: seed.py 6 -> 4                  <- 49-U8 = 54-U8
  unpruned_tree_walk: [receiver] violation: seed.py 1 -> 0                 <- 40-U2
  numba_cuda_kernels: [inline] violation: seed.py 5 -> 3                   <- 53-U6
  ```
- **Impact:** a rule that knows one spelling is the largest root cause of the round (28 findings, see the table at the top). Each gate has its own
  canary with one spelling, so no test asks the question.
- **Proposed fix:** a second parametrized test in `tests/test_gate_teeth.py` with these ten rewrites. Start with a frozen list of (gate, rewrite)
  pairs that fail today, which may only shrink, as `_DEFAULT_TOKEN_ONLY_CEILING` does in the same file. Fix the gates at one point:
  `ImportAliases.qualified_name` for names, and one `_core` helper that yields (target, value) for `Assign` and `AnnAssign`. BEHAVIOUR CHANGE each
  time a gate learns a spelling.
- **Limits:** a pair on the list is not always a defect. These stay there with their reason:
  - the docstring asks for the literal: thread_lifecycle and unsafe_deserialization in row 6 (clean controls), and six of the 12 gates in row 7
    (cuda_device_idioms, cuda_hw_tuned_literals, cuda_tree_reduction_block, fail_message_quality, no_xfail_to_defer, psycopg2_param_arity);
  - in the last row only numba_cuda_kernels is a defect. The docstrings of cuda_tree_reduction_block, loop_invariant_cast and
    survivorship_scoring name the form, ml_api_contracts judges by the name that the rewrite removes, and unexecuted_function_bodies compares
    with a line number;
  - one clean control in row 1 is an artefact: `x: object` hides from `check_then_act_outside_lock` that the object is a lock.

  Two more rewrites are possible, only as a report: tuple assignment (`x, _pad = v, None`, 34 gates, 40-U9), which hardly anybody writes, and an
  f-string written with `%`, which loses the finding in both canaries that have one (atomic_write_staging, save_failure_markers). The
  `code_audit` scanners have no canary, so this test does not reach them; 58-U26 does.
- **Disposition:** RESOLVED in e7011d2. The proposed check or fix is in place.

## 58-U7 (P2) New defect: eight gates do not see an assignment with a type annotation, and a ninth reports correct code because of it
- **Evidence:** the same few lines twice, plain and with the annotation a person would write (`proto/annotated_forms.py`, number of findings):
  ```
  oof_buffer_zero_init           plain 1  annotated `: np.ndarray` 0  MISSED
  ordinal_rank_scatter           plain 1  annotated `: np.ndarray` 0  MISSED
  cuda_grid_caps                 plain 1  annotated `: int` 0  MISSED
  cuda_launch_geometry           plain 1  annotated `: int` 0  MISSED
  hash_key_determinism           plain 1  annotated `: str` 0  MISSED
  loop_invariant_cast            plain 1  annotated `: np.ndarray` 0  MISSED
  ml_api_contracts               plain 1  annotated `: int` 0  MISSED
  cuda_tree_reduction_block      plain 1  annotated `: int` 0  MISSED
  emitted_vocabulary_literals    plain 0  annotated `: str` 1  FALSE POSITIVE
  thread_lifecycle               plain 0  annotated `: threading.Thread` 1  FALSE POSITIVE
  ```
  Example: `oof = np.zeros(len(y))` is reported, `oof: np.ndarray = np.zeros(len(y))` is not. The cause is a test for `ast.Assign` alone:
  `oof_buffer_zero_init.py:56`, `ordinal_rank_scatter.py:64`, `cuda_grid_caps.py:110`, `cuda_launch_geometry.py:171`,
  `hash_key_determinism.py:147`, `loop_invariant_cast.py:220`, `ml_api_contracts.py:68`, `cuda_tree_reduction_block.py:111`,
  `emitted_vocabulary_literals.py:184`, `thread_lifecycle.py:89` (the last one is 40-U24). No docstring of these ten modules excludes the form.
  In the package 52 modules name `ast.Assign` and never `AnnAssign`; I ran only the ten above.
- **Impact:** in a consumer with strict typing eight gates go blind without a sign. The form is common: `src/` of pyutilz has 172 such lines in 68
  files (a plain name outside a class body, the value is a call or a constant), llm_bench has 23 in 10 (`proto/annotated_count.py`). The two false
  positives make a correct file red.
- **Proposed fix:** one `_core` helper that yields (target, value) for both node types, used by these ten gates; then look at the other modules
  of the 52. 58-U6 holds it afterwards. BEHAVIOUR CHANGE: a consumer can get new findings from the eight gates.
- **Disposition:** RESOLVED in fb6f17f. The proposed check or fix is in place.

## 58-U8 (P2) New test over all gates with an opt-out marker: one grammar, tested once
- **Catches:** 49-U6 (P2), 49-U7, 49-U2, 41-U4, 40-U8 (P3).
- **Evidence:** most docstrings give the same rule: `# x-ok: <reason>` on the reported line or the line above it, and a marker without a reason does
  not count. The test takes each gate's violation canary and puts a correct marker on the reported line. The finding must go away, which proves
  that the gate accepts the marker there. Then it tries four wrong uses, each with a control that has a neutral word in place of the marker, and
  looks whether the message names the marker. Output on 9c77ed4 (`proto/marker_contract.py`, 14.9 s, exit 1):
  ```
  89 gates with a marker, 74 proven to accept it; gates per broken rule: {'bare': 32, 'unnamed': 31, 'string': 37, 'negated': 25, 'previous': 15}
  ```

  | Broken rule | Gates |
  |---|---|
  | `previous`: a marker that trails another statement, on the line above, is accepted | 15 |
  | `negated`: `# TODO: this is not x-ok, fix it` is accepted | 25 |
  | `bare`: a marker with no reason is accepted, although the gate's own text asks for one | 32 |
  | `string`: the marker inside a string literal on the reported line is accepted | 37 |
  | `unnamed`: the finding's message does not name the marker | 31 |

  The 15 of `previous`: connection_liveness_kwargs, cuda_parity_test_shape, deprecated_docstring_without_warn, drifted_duplicate_literals,
  global_write_via_reexport_alias, optional_collaborator_wired, required_call_kwargs, route_literal_after_catchall, sql_where_mixed_and_or,
  state_before_work, systemexit_in_library, thread_lifecycle, truncating_discretisation, unpruned_tree_walk, unseeded_rng_fallback.
- **Impact:** an accepted exception on one statement hides a real finding on the next one, and nobody sees it. The loop
  `for k in (line, line - 1)` was copied into each gate (`thread_lifecycle.py:106-110`, `unpruned_tree_walk.py:75-79`), and
  `_gate_report.py:122` tests `marker in comment`, which is a substring.
- **Proposed fix:** one helper in `_gate_report` that answers absent, empty or a reason: the marker is a whole word followed by a colon, in a real
  comment, on the line itself or on a line above that holds only a comment. The gates call it, and the test above holds the five rules for all of
  them. `unnamed` is a message change and can come later. BEHAVIOUR CHANGE: a consumer's marker that worked by accident stops working, so
  report such markers for one release first.
- **Other files:** 15 of the 89 gates could not be judged this way, because their marker belongs elsewhere or their canary reports no Python line.
  Two of them read a workflow file, and nine read the text of a kernel; I applied the same rules there. `ci_default_branch_never_cancelled` and
  the nine kernel gates keep `bare` and `negated`. `workflow_installs_pinned` breaks three rules (`proto/marker_yaml.py`, exit 1):
  ```
  FAIL workflow_installs_pinned: [negated] seed.yml:3 accepted
  FAIL workflow_installs_pinned: [negated] seed.yml:5 accepted
  FAIL workflow_installs_pinned: [string] seed.yml:5 accepted        <- 40-U8
  FAIL workflow_installs_pinned: [previous] seed.yml:5 accepted
  ```
  Not judged: connect_error_echo, cuda_wide_load_alignment, ddl_lock_safety, save_failure_markers. The marker of the `code_audit` scanners has its
  own check, 58-U28.
- **Disposition:** RESOLVED in b88fbc5. The proposed check or fix is in place.

## 58-U9 (P2) Widen `tests/test_bump_pin.py`: every pin that the reader finds, the writer moves, and back again
- **Catches:** 47-U7 = 57-U4 (P2), 57-U13 = 44-U29, 47-U8, 44-U28, 44-U17 = 51-U5, 44-U14, 44-U15 (P3).
- **Evidence:** the repo has a reader of pins (`_adoption_pins.find_pins`, line 283) and a writer (`bump_pin`), with two separate lists of files and
  forms. The test puts one pin of every form that the reader knows into a scratch repository, runs the real `bump_pin vX --write`, and reads
  again. Output on 9c77ed4 (`proto/pin_parity.py`, 5.8 s, exit 1, shortened):
  ```
  the reader sees 11 pins in 9 of 9 files; not read: []
  [left-behind] .github/workflows/checkout.yml:6 (workflow) still v1.0.0 after `bump_pin v1.0.1 --write`
  [left-behind] .pre-commit-config.yaml:2 (pre-commit) still v1.0.0 after `bump_pin v1.0.1 --write`
  [left-behind] pyproject.toml:9 (pyproject) still v1.0.0 after `bump_pin v1.0.1 --write`
  [not-reversible] requirements.txt: v1.0.0 -> sha -> v1.0.0 leaves `...fingoldo/py-ci-shared@v1.0.0 # 0123456789abcdef0123456789abcdef01234567`
  [false-all-clear] exit 0, `bump_pin: no py-ci-shared pin differs from v1.0.1` with stderr `bump_pin: requirements.txt is not UTF-8, skipped`
  [bad-ref-accepted] ref 'v1.0.1\n' gives exit 0 and writes 'py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared@v1.0.1\n # v1.0.1\n\n'
  ```
  Left behind in total: 6 pins (also `constraints.txt`, `dev-requirements.txt`, `requirements-dev.in`). Not reversible: 7 files. With `--mutants` the
  test also notices the two changes of 44-U14 and 44-U15, which the 13 tests of today let pass.
- **Impact:** after a bump that reports success the consumer runs two versions, and `adoption_matrix` reports `pins-disagree` for it.
- **Proposed fix:** the test first. Then let `bump_pin` ask `find_pins` for file and line and edit only those lines, so there is one list. No
  BEHAVIOUR CHANGE for a green consumer.
- **Disposition:** RESOLVED in 7c3f611. The proposed check or fix is in place.

## 58-U10 (P2) Widen `tests/test_wrap_prepush_hooks.py`: the YAML parser is the oracle for the line editor
- **Catches:** 57-U3, 57-U12 (P2), 57-U7 (P3).
- **Evidence:** `wrap_prepush_hooks` reads the config with regular expressions (`_ENTRY` and `_STAGES`, lines 45-46). The test writes the same heavy
  pre-push hook in several valid YAML forms, loads each with PyYAML, and compares. Rules: a hook that the parser sees must be found; after
  `--write` every hook has the same command behind the lock; nothing else in the file changes. Output on 9c77ed4 (`proto/yaml_parity.py`, 0.7 s, exit 1):
  ```
  [not-seen] block list: the parser reads a pre-push mypy hook, find_unwrapped returns []
  [not-seen] flow list over two lines: the parser reads a pre-push mypy hook, find_unwrapped returns []
  [not-seen] quoted item: the parser reads a pre-push mypy hook, find_unwrapped returns []
  [not-seen] the old stage name `push`: the parser reads a pre-push mypy hook, find_unwrapped returns []
  [not-seen] id is not the first key: the parser reads a pre-push mypy hook, find_unwrapped returns []
  [not-seen] default_stages, none on the hook: the parser reads a pre-push mypy hook, find_unwrapped returns []
  [command-changed] entry over two plain lines: `python -m mypy --strict src tests` became `python -m mypy`
  [bytes-changed] CRLF file: 12 CRLF lines before --write, 0 after, one entry edited
  ```
  "id is not the first key" is not in 57-U3; the other forms are.
- **Impact:** the gate says that no heavy hook runs without the lock, and one does. In the `command-changed` case the tool makes a gate weaker.
- **Proposed fix:** the test first. Then find hooks with PyYAML (already used by other gates) and keep the regular expression only to locate the
  line to edit; refuse to edit a form it does not know. BEHAVIOUR CHANGE: a consumer that calls `find_unwrapped` in a test can turn red, rightly.
- **Disposition:** RESOLVED in 7a19cab. The proposed check or fix is in place.

## 58-U11 (P2) New test: every tool gives the same answer to "which releases are published?"
- **Catches:** 47-U1 (P2), 46-U6, 51-U4, 51-U6 (P3).
- **Evidence:** the test builds one world and asks each tool. The world has the tags v1.0.0, v1.0.1 and v1.0.2. GitHub lists the first two as
  releases, v1.0.2 is a draft or is not listed, and `v1` names v1.0.1. Output on 9c77ed4 (`proto/published.py`, exit 1):
  ```
  ok   release_guard prepare, v1.0.2 has no release: v1.0.1
  FAIL release_guard prepare, v1.0.2 is a draft: v1.0.2 (expected v1.0.1)
  FAIL release_guard prepare, no release at all: v1.0.2 (expected None)
  FAIL release_guard rollback to the draft v1.0.2: accepted (expected refused)
  FAIL adoption_matrix, a consumer pinned to v1.0.0: 2 behind v1.0.2 (expected 1 behind v1.0.1)
  ```
  `release_guard.py:228-238` never looks at the `draft` field. `release_guard.py:249` is `return highest(names) or highest(tags) or "v0.0.0"`, in a
  function whose docstring says "No fallback to local tags". `adoption_matrix.py:140-147` counts git tags. This world is real today: v1.23.27
  has a tag and no release.
- **Impact:** a consumer is told that it is behind a version nobody can use, and a rollback can go to a version that was never published.
- **Proposed fix:** one function that answers the question (listed, not a draft, not a pre-release), used by `release_guard`, `adoption_matrix` and
  `bump_pin`; without network, the tag that `v1` names is the best local answer. The test above holds them together. BEHAVIOUR CHANGE:
  `releases behind` becomes smaller for a consumer on an old pin.
- **Alternative reading:** for "no release at all" the right answer can also be `v0.0.0`. It cannot be a tag that has no release.
- **Disposition:** RESOLVED in c357b67. The proposed check or fix is in place.

## 58-U12 (P2) Widen `tracker_summary_parity` and `round_filing_problems`: the reports, the tracker and the folders tell one story
- **Catches:** 52-U14 (P2), 52-U9, 52-U15, 52-U11, 52-U13 (P3).
- **Evidence, states:** the existing reader takes a state only from a line that starts with `Disposition:` (`_heading_claims`,
  `tracker_summary_parity.py:308`). The widened reader also takes it from the middle or the end of a line, and asks for a tracker row for each
  finding of a closed round. Output on the audits of 9c77ed4 (`proto/round_books.py`, 4.8 s, exit 1):
  ```
  existing gate disposition_state_problems: 0 problem(s)
  widened reading: {'no-row': 37, 'state-differs': 11, 'no-state': 17}
    [state-differs] 2026-11-07/47_consumer_adoption.md: 47-F1 says PARTLY RESOLVED, the tracker says ['RESOLVED']
    [state-differs] 2026-11-10/47_consumer_adoption.md: 47-R6 says OPEN, the tracker says ['RESOLVED']
  ```
  The 11 differences are 47-F1, 47-R6 to 47-R12 and 47-S13 to 47-S15. Of the 37 findings without a row 36 are in file 37 of round 2026-11-04 and
  one is 50-S10. In 17 findings the text gives no state at all, for example 41-R1, 44-S1 and 46-T2.
- **Evidence, places:** the rules of `audits/README.md` about folders, and the branches that the tracker names (`proto/round_layout.py`, 5 s, exit 1,
  shortened):
  ```
  [loose-report] 2026-11-05_meta_test_utils_move.md is not in a round folder
  [loose-report] 2026-12-12_repo_symbols_cost.md is not in a round folder
  (unfinished-round) 2026-11-07: 121 findings, 1 without a closing word: 44-F1
  (unfinished-round) 2026-11-16: 151 findings, 63 without a closing word: 40-T1 40-T10 40-T14 40-T17 40-T2 40-T3 41-T2 41-T3 ...
  [gone-branch] TRACKER.md 48-T1: branch worktree-agent-ae53f937c2ecac6f4 does not exist
  [gone-branch] TRACKER.md 50-T5: branch worktree-agent-af3f114ee9f596024 does not exist
  ```
  The two middle lines answer 52-U10: by the package's own `DEFAULT_CLOSING` no round since 2026-11-04 is finished, so none has to move yet. Many rows
  of 2026-11-16 open with words such as `FIXED` or `BUILT`, which that list does not hold. The shipped gate `round_filing_problems` has the rule
  "a finished round must move", but it wants a tracker inside each round folder, and this repo keeps one tracker for all.
- **Impact:** the repo's own state test is green over 11 contradictions, so a reader of a report believes that a fixed finding is open.
- **Proposed fix:** widen `_heading_claims` and let `round_filing_problems` read one tracker for all rounds (no new gate). Correct the 11 lines, and
  either add `FIXED` and `BUILT` to the closing words or rewrite those rows. Report "no row" and "no state" from this round on, with the old ones
  frozen; file 37 of 2026-11-04 keeps its own status table (52-U9), so exempt it by name. BEHAVIOUR CHANGE for a consumer that uses the gates on
  its own audits: run them there first.
- **Alternative reading:** an old report can be a record of the day it was written, and then only the tracker counts. In that case the gate should
  not read reports at all; today it reads half of them.
- **Disposition:** RESOLVED in bb717bf. round_filing_problems takes one tracker for all rounds and reports a finding of a listed round that has no row; FIXED, BUILT and the like close a row; mid-line dispositions were already read. Missing rows and disposition lines were written instead of freezing them, and the finished rounds moved under audits/implemented/.

## 58-U13 (P2) Widen the canary harness: a file that the gate cannot read never turns its violation into a pass
- **Catches:** 42-U1 (P2), 42-U2, 42-U17 (P3).
- **Evidence:** the harness has a `bom` and an `unparsable` variant. The prototype adds three. It takes each file that the violation names, makes only
  that file unreadable, and asks that the gate still names it (or its folder) or fails. A clean file with a similar name stands beside it, so the
  floor for an empty corpus cannot hide the case. Output of `proto/unreadable.py` on 9c77ed4 (23 s in three slices), number of silent gates:

  | Variant | Silent | Which |
  |---|---|---|
  | the folder cannot be listed (`PermissionError`) | 142 of 178 | nearly every gate that walks a tree |
  | the file is UTF-16 with a BOM | 5 of 195 | comment_repo_paths, git_child_env, guard_without_fixture, skip_as_pass, wallclock_test_waits |
  | the file holds a NUL byte | 6 of 195 | the same five, and uv_lock_parity (58-U45) |

  git_child_env, guard_without_fixture and wallclock_test_waits are the three gates that 42-U2 names. `skip_as_pass` and `comment_repo_paths` are
  new members of the same group. The example of 42-U17 gives the same result here: `run.ps1` with a user path is reported as UTF-8 and not
  reported as UTF-16.
- **Impact:** a gate says "clean" about code that it did not see. The first row has one cause, `os.walk` without `onerror` in
  `_core/corpus.py:170`, and one fix.
- **Proposed fix:** add the three variants to `_cases()` in `tests/test_gate_teeth.py`, and a `.ps1` file to the canary of
  `machine_specific_paths`. In `_core`: raise for a folder that exists and cannot be listed; decode a file that starts with a UTF-16 mark; report a
  Python file with a NUL byte as unreadable. BEHAVIOUR CHANGE: a consumer with a locked folder inside its tree turns red, so name the folder.
- **Limits:** the locked folder is simulated by a patched `os.scandir`; 42-U1 has the run with real access rights. 13 canaries name no file.
- **Disposition:** RESOLVED in 894b549. Variants utf16, nul and unlistable folder, a `.ps1` in the canary; three gates fixed.

## 58-U14 (P2) Widen the canary harness: the same shell command in another everyday spelling gets the same verdict
- **Catches:** 40-U25 (P2), 40-U32 (P3), and the new defect 58-U46.
- **Evidence:** 17 gates have a workflow file in their canary. The test rewrites the commands in it and runs the gate again. Rewrites: a `-q` option,
  a global option (`git -c x=y clone`), the last word in double quotes, a continuation line, and `run: CMD` as a block. Output on 9c77ed4
  (`proto/same_shell.py`, 17 s, exit 1, shortened):
  ```
  ci_workflow_paths: [quote] violation: 5 -> 4 finding(s)
  workflow_installs_pinned: [git-c] violation: 2 -> 1 finding(s)
  workflow_installs_pinned: [flag] clean: now reported: seed.yml:3: [workflow-installs-pinned] `git clone` with no `checkout` of a 40-hex SHA ...
  workflow_installs_pinned: [quote] clean: now reported: seed.yml:3: [workflow-installs-pinned] `git clone` with no `checkout` of a 40-hex SHA ...
  workflow_installs_pinned: [wrap] clean: now reported: seed.yml:3: [workflow-installs-pinned] `git clone` with no `checkout` of a 40-hex SHA ...
  17 gates; rewrites tried: {'block': 18, 'flag': 14, 'quote': 16, 'wrap': 3, 'git-c': 2}
  ```
  `[git-c]` is 40-U32, `[flag]` and `[quote]` on the clean control are 40-U25. `[wrap]` is the same rule and in no report: a pinned `checkout` that
  is split over two lines is reported as not pinned.
- **Impact:** the author of a correct workflow has to rewrite a correct command to please a regular expression.
- **Proposed fix:** the test in `tests/test_gate_teeth.py`. In the gates: join continuation lines and split each command with `shlex` once, in one
  `_core` helper, and compare words. BEHAVIOUR CHANGE: `git -c ... clone` becomes a finding; the false reports go away.
- **Limits:** lines with a trailing comment are left alone. `ci_install_covers_conftest` is not in the run, because it takes 24 s.
- **Disposition:** RESOLVED in 8251423. `tests/test_gate_teeth_shell_spellings.py`; the earlier disagreements were fixed before, one more was found and fixed.

## 58-U15 (P2) Widen `tests/test_route_literal_after_catchall.py`: the real FastAPI router is the oracle
- **Catches:** 40-U4, 44-U22 (P2), 40-U28 = 44-U5, 40-U29, 44-U4 (P3).
- **Evidence:** the test writes a module with two routes, executes it with a real `APIRouter`, and asks the router whether any sample request
  reaches the second route. The gate should report the module exactly when none does. It tries 72 ordered pairs of path templates, one dead and
  one live pair in each way that FastAPI offers to register a route, and two pairs whose routes belong to two routers. Output on 9c77ed4
  (`proto/route_oracle.py`, 1.8 s, exit 1, shortened):
  ```
  [false-alarm] templates: /files/{name} then /files/{path:path}: reported, but the router sends /files/a/b to the later route
  [missed] templates: /files/{name:str} then /files/search: no request reaches the later route
  [missed] @router.get(path="PATH"): /words/{sense_id} then /words/search: no request reaches the later route
  [missed] @router.api_route("PATH", methods=["GET"]): /words/{sense_id} then /words/search: no request reaches the later route
  [missed] router.add_api_route("PATH", f, methods=["GET"]): /words/{sense_id} then /words/search: no request reaches the later route
  [missed] router.add_route("PATH", f): /words/{sense_id} then /words/search: no request reaches the later route
  [missed] a constant: PATH_A = "PATH"; @router.get(PATH_A): /words/{sense_id} then /words/search: no request reaches the later route
  [false-alarm] two factories, each with its own `router`: /words/{sense_id} then /words/search: reported, but the router sends /words/search ...
  86 modules, 12 disagreements, 6 more that the docstring excludes
  ```
  With `--mutants` the table also notices the change that 44-U4 describes (routes of two routers are compared), which the gate's own tests let pass.
- **Impact:** a rule about another library was written from memory. A dead route passes, and a live one is reported.
- **Proposed fix:** the test, with `importorskip("fastapi")` and FastAPI in the `[dev]` extra so that CI does not skip it. Then fix
  `_shadows`, `_PARAM` and the reading of the registration, with the fix notes of 44-U5 and 44-U22 together. BEHAVIOUR CHANGE: a consumer can get
  findings for `api_route`, `path=` and `{name:str}`.
- **Disposition:** RESOLVED in 8e5fab1. The proposed check or fix is in place.

## 58-U16 (P2) Widen the canary harness: the same kernel in another everyday C spelling gets the same verdict
- **Catches:** 53-U3 (P2) and the new defect 58-U17 (P2). It holds only one finding of the earlier reports; I keep it because it found the second.
- **Evidence:** the test rewrites the kernel text in the canaries of the 25 CUDA gates and runs the gate again. Rewrites: `threadIdx.x` copied into a
  local variable first, `/ 32` as `>> 5`, a `u` suffix, `const int`, a space before `(`. Output on 9c77ed4 (`proto/same_kernel.py`, 3 s, exit 1):
  ```
  cuda_coalesced_reads: [local] violation: 7 -> 4 finding(s)
  cuda_launch_bounds_literal: [paren] violation: 2 -> 0 finding(s)
  cuda_warp_intrinsics: [local] clean: 0 -> 1: now reported: documented.py:6: [cuda-full-mask-in-divergent-branch] `__shfl_down_sync` with the ...
  25 gates; rewrites tried: {'local': 21, 'paren': 15, 'const': 6, 'suffix': 2, 'shift': 1}
  ```
  The third line is 53-U3. It needs one more sample in the clean canary: the form that the docstring of `cuda_warp_intrinsics` (line 20) promises
  to leave alone. The prototype adds it.
- **Impact:** kernels copy the thread index first as a habit: 330 lines `int x = threadIdx.x;` in 130 of the 303 files under `src/` of mlframe
  that use `threadIdx.x` (origin/master, bbf3a7f7a).
- **Proposed fix:** the test, with the `local`, `shift` and `suffix` rewrites as blocking and `paren` as a report. Give each clean canary every form
  that its docstring calls "not reported"; that is a good rule for all gates. BEHAVIOUR CHANGE: see 58-U17.
- **Disposition:** RESOLVED in e7011d2. The proposed check or fix is in place.

## 58-U17 (P2) New defect: `cuda_coalesced_reads` does not see a row index that is built from a copy of `threadIdx.x`
- **Evidence:** the same kernel body twice (rules that `find_cuda_coalesced_reads` returns):
  ```
  plain row, direct        ['cuda-strided-row-read']     int i = blockIdx.x * blockDim.x + threadIdx.x;  out[i] = X[i * F];
  plain row, tid copy      []                            int tid = threadIdx.x;  int i = blockIdx.x * blockDim.x + tid;  out[i] = X[i * F];
  ```
  The pointer row and the gather row behave the same way. The cause: `_global_ids` (`cuda_coalesced_reads.py:151-157`) accepts a name only when its
  own expression holds the text `threadIdx.x`. A kernel whose loop starts from the copy is still seen, because that path uses the derived names.
  The module docstring promises "the variables that depend on `threadIdx.x`".
  On the 130 mlframe files with such a copy the gate gives 0 findings as written, and 1 when the copy is written back into its uses:
  `row_attention_stage4_fused` in `src/mlframe/feature_engineering/transformer/_kernels_cupy.py`. It has `int t = threadIdx.x;`,
  `int nid = topk_ids[qK + t];` and reads `k_proj[(long long)nid * head_dim + d]`, a gather row as the docstring describes it.
- **Impact:** a hard rule passes the kernels it was written for when they use the usual idiom.
- **Proposed fix:** let `_global_ids` accept a name whose expression holds a copy of `threadIdx.x`, with the same exclusion of `/`, `%` and `>>`.
  BEHAVIOUR CHANGE: mlframe gets at least this one finding; the kernel then needs a column-major copy or a `coalescing-ok` reason.
- **Disposition:** RESOLVED in fa03e7c. The proposed check or fix is in place.

## 58-U18 (P2) New test: the ordinary life of a baseline ends green, and its readers agree
- **Catches:** 42-U16 (P2), 42-U6 (P3).
- **Evidence:** the story, for each file shape that the loader documents: two accepted findings, the gate is green; one is fixed; the user runs the
  refresh that the message names; nothing else changed, so the gate must be green. Then each of the three readers gets a file with blank notes.
  Output on 9c77ed4 (`proto/baseline_life.py`, 2.6 s, exit 1, shortened):
  ```
  FAIL a list of keys: green, fix b, refresh as told, then: 1 baseline entry still marked 'NEEDS-JUSTIFICATION'; replace the marker ...
  FAIL key: count: green, fix b, refresh as told, then: 1 baseline entry still marked 'NEEDS-JUSTIFICATION'; replace the marker ...
  FAIL entries with a blank note: green, fix b, refresh as told, then: 1 baseline entry still marked 'NEEDS-JUSTIFICATION'; replace the marker ...
  ok   entries with a reason: green, fix b, refresh as told, then: g: clean (1 accepted)
  FAIL a blank note is accepted: {'_core.Baseline': True, 'baseline_ratchet.Baseline': False, 'findings_ratchet': True}
  ```
- **Impact:** a consumer that fixes a violation is punished for it: the gate turns red on all the others. Each step has its own test today; the
  story has none.
- **Proposed fix:** the test, for `_core.Baseline` and `baseline_ratchet.Baseline`. In `Baseline.regenerate` give the marker only to keys that the old
  file does not hold. No BEHAVIOUR CHANGE for a green consumer.
- **Alternative reading:** the last line may be a decision and not a defect: 42-T1 says that blank notes in `_core` stay green. Then the test
  should hold only the docstring of `findings_ratchet`, which says that an entry with no note raises.
- **Disposition:** RESOLVED in 7ce9aa4. The proposed check or fix is in place.

## 58-U19 (P2) Widen `tests/test_tool_pin_docs.py`: a version that the update bot moves is written in one place, and a pinned tool never runs unpinned
- **Catches:** 46-U4 (P2), 46-U11 (P3).
- **Evidence:** the test reads `.github/dependabot.yml`. A package that is pinned in a directory of the pip channel and also in another file must be
  under `ignore:`, because the bot moves only one of them. And `uvx TOOL` without a version is an error for a tool that has a pin. Output on
  9c77ed4 (`proto/one_pin.py`, 2.3 s, exit 1):
  ```
  [bot-cannot-merge] black: the bot moves .github/constraints/dev.txt, but src/py_ci_shared/tool_versions.py:35 pin(s) it too
  [bot-cannot-merge] mypy: the bot moves .github/constraints/dev.txt, but .github/scripts/release_local.py:44, .github/workflows/self-ci.yml:155, src/py_ci_shared/tool_versions.py:38 pin(s) it too
  [bot-cannot-merge] ruff: the bot moves .github/constraints/dev.txt, but pyproject.toml:48, src/py_ci_shared/tool_versions.py:31 pin(s) it too
  [unpinned-run] .github/scripts/release_local.py:183: `uvx black` without a version, although black is pinned
  ```
- **Impact:** the bot opens a pull request that can never be merged, and the constraints stay old. A local release smoke test runs another black
  than CI.
- **Proposed fix:** the test; `ignore:` entries for black, mypy and ruff; the version in `release_local.py:183`. Moving the three tools stays a
  manual change, as `dev.txt` says already. No effect on consumers.
- **Disposition:** RESOLVED in 7253dc9. The proposed check or fix is in place.

## 58-U20 (P2) New helper and test: a tool or an audit step that reads sibling clones says how old they are
- **Catches:** 50-U2 (P2), 47-U9 (P3).
- **Evidence:** two parts. The helper compares `HEAD` with `origin/HEAD` in a clone, with local refs only and without a fetch. Today, for the five
  siblings that this round read (`proto/stale_clones.py`):
  ```
  pyutilz: current
  [stale-clone] mlframe: HEAD is detached, 6518 commits behind origin/master (2026-11-01 against 2026-12-21)
  [stale-clone] llm_bench: 9 commits behind origin/main (2026-07-03 against 2026-08-11), origin/main was last updated 133 days ago
  [stale-clone] finance: origin/master was last updated 432 days ago
  social: current
  ```
  The test runs `adoption_matrix` on a scratch clone that is 3 commits behind its upstream and asks for a word about it. On 9c77ed4 (exit 1):
  ```
  [not-told] adoption_matrix reads a clone that is behind its upstream and does not say so
  ```
- **Impact:** in this round one report said that mlframe had no fix commits when there were hundreds, and another built a false finding on an old
  clone.
- **Proposed fix:** the helper next to `_consumers`, one line per old clone from `adoption_matrix` and the import census. Print it, do not fail:
  a branch in work is behind for good reasons. Put the same command into the audit brief as a first step and let miners read `origin/HEAD`.
- **Disposition:** RESOLVED in c357b67. The proposed check or fix is in place.

## 58-U21 (P2) New test for `host_gate_lock`: nothing that was started under the lock outlives it
- **Catches:** 57-U1 (P2), 57-U8 (P3, until now "read, not run").
- **Evidence:** the ticket holds only the pid of the wrapper (`host_gate_lock.py:182`), and the child is started without being recorded
  (`host_gate_lock.py:464`). The test runs the real command line with a child that starts a helper of its own, ends the wrapper in one of
  three ways, and lets a second gate ask for the lock. It may get it only when the child and the helper are gone. Output on 9c77ed4
  (`proto/lock_outlives.py`, 36 s, exit 1):
  ```
  [outlives-the-lock] the wrapper is killed: the second gate has the lock, still running: the child, its helper
  [ok] Ctrl-C, psutil installed: the second gate has the lock, still running: nothing
  [outlives-the-lock] Ctrl-C, no psutil: the second gate has the lock, still running: its helper
  3 ways to end, 2 break the invariant
  ```
- **Impact:** two heavy gates run at once. That is the memory exhaustion that the lock exists to prevent. The tests of the lock end the
  holder's ticket, never a holder that has a child.
- **Proposed fix:** this test in `tests/test_host_gate_lock.py`; the naps can be shorter than the 14 s of the prototype. In the lock: write the
  child's pid and create time into the ticket, and judge a live child by its pid alone once the wrapper is dead, because nobody beats then.
  Without psutil, run `taskkill /T /F` before the direct child is killed. Both copies of the lock change together. BEHAVIOUR CHANGE: after a
  killed wrapper the next gate waits for the orphan, and can end with exit 75 where it used to run.
- **Limits:** Ctrl-C is a `KeyboardInterrupt` raised from the wrapper's own wait, and psutil is hidden, not uninstalled. POSIX was not run.
- **Disposition:** RESOLVED in 649e9d9. The proposed check or fix is in place.

## 58-U22 (P2) Widen `tests/test_sync_and_push.py`: what a hook prints does not change what the tool does
- **Catches:** 57-U6 (P2), 57-U16 (P3).
- **Evidence:** the tool looks for four words in the whole output of `git push`, which contains the output of the pre-push hook
  (`sync_and_push.py:48`, used in `_after_failed_push`). The test lets the hook fail with one ordinary finding per word and asks for the same
  three things each time: exit 4, one run of the hook, the finding on the screen. Output on 9c77ed4 (`proto/push_stories.py`, exit 1):
  ```
  ok   the hook fails and prints an ordinary finding: exit 4, the hook ran 1 time(s), the finding is printed
  FAIL the hook fails and prints the word `rejected`: exit 1, the hook ran 3 time(s), the finding is NOT printed
  FAIL the hook fails and prints the words `cannot lock`: exit 1, the hook ran 3 time(s), the finding is NOT printed
  FAIL the hook fails and prints the words `fetch first`: exit 1, the hook ran 3 time(s), the finding is NOT printed
  FAIL the hook fails and prints the word `non-fast-forward`: exit 1, the hook ran 3 time(s), the finding is NOT printed
  FAIL --branch master while `feature` is checked out: exit 0, the remote master is now ['wip', 'one'], the local master is ['one']
  6 stories, 5 fail
  ```
- **Impact:** the default is six attempts, so a hook of ten minutes costs an hour, and the user never sees the finding. The existing test
  of a failing hook (`test_a_failing_pre_push_hook_stops_without_another_try`) uses one text without these words.
- **Proposed fix:** the five hook texts as parameters of that existing test, and one test for `--branch`. The file already has a bare origin
  and two clones. In the tool: match only git's own status lines, `! [rejected]`, and `! [remote rejected]` with a lock as the reason;
  `test_a_remote_that_moves_under_the_push_is_retried` must stay green. Refuse `--branch X` while another named branch is checked out.
  No BEHAVIOUR CHANGE for a push that succeeds today, except that refusal.
- **Alternative reading:** the module docstring can be read so that `--branch X` is meant to push HEAD to X (57-U16 says so too). Then the
  last story goes, and the help text needs one sentence.
- **Disposition:** RESOLVED in 6d2c6d7. The proposed check or fix is in place.

## 58-U23 (P3) New tests: where a gate describes another program, that program is the judge
- **Catches:** 40-U5, 44-U24, 44-U7, 44-U8, 44-U9, 44-U25 (SQL), 41-U1, 41-U2, 41-U3, 41-U5 (pandas), 40-U6, 40-U16, 40-U26 (library signatures),
  42-U14, 42-U15, 42-U20 (Python's scopes), 51-U1 (regular expressions), all P3, and the new defect 58-U24.
- **Evidence:** five small tests in the manner of 58-U15. Each one builds inputs, asks the real program and compares its answer with the gate's.
  All five exit 1 on 9c77ed4 (`proto/oracle_sql.py`, `oracle_pandas.py`, `oracle_signatures.py`, `oracle_scopes.py`, `oracle_regex.py`):

  | Rule | The judge | Inputs | Disagreements | Time |
  |---|---|---|---|---|
  | `sql_where_mixed_and_or` | the parse tree of sqlglot: an OR with an AND as its direct operand | 232 WHERE clauses | 62 missed | 0.7 s |
  | `pandas_frame_copy_default` | peak memory with and without `copy=False` | 20 data expressions | 10 false alarms | 23 s |
  | `required_call_kwargs`, `missing_network_timeout` | the default in the function's own signature | 15 functions | 13 | 1.3 s |
  | `ImportAliases.from_tree(scoped=True)` | the interpreter: which object arrives | 29 programs | 10 | 0.4 s |
  | `tracked_secret_shapes`, the prefilter | Python's `re`: a text that the pattern matches holds the demanded literal | 6365 patterns | 2496 | 0.9 s |

  One line of each kind:
  ```
  [missed] the mix is inside a bracket: WHERE '(a = 1 AND b = 2 OR c = 3)'                                              <- 40-U5, 46 clauses
  [missed] a quoted value with a comment marker: WHERE "n = 'a--b' AND b = 2 OR c = 3"                                  <- 44-U24, 16 clauses
  [false-alarm] a dict of list arithmetic, peak 8.26 -> 8.26 with copy=False: pd.DataFrame({'x': [1.0] * N})            <- 41-U1
  [same-call] asyncpg.create_pool(dsn) is reported, asyncpg.create_pool(dsn, command_timeout=None) is accepted          <- 40-U6
  [bounded] asyncpg.connect(dsn) is reported as waiting without bound; the default is 60                                <- 40-U26
  [not-covered] socket.create_connection(('h', 1)) is not reported; its default timeout is no limit                     <- 40-U16
  [not-shadowed] list comprehension target: the resolver says zmod.f, the interpreter hands over another object         <- 42-U14
  [invisible] if import, else import: zmod.f arrives in one of the branches, the resolver names only ymod.f             <- 42-U15
  [never-opened] 'sk-[0-9a-f]{4}\\x41BC' matches 'sk-0f0fABC', but only files with '41BC' are read                       <- 51-U1
  ```
  The SQL table also notices the seven mutants of 44-U7, U8, U9 and U25, which the gate's own 16 tests let pass (`--mutants`). In no report of the
  round: `pd.DataFrame(x)` over an existing Series or DataFrame is reported although pandas does not copy it (peak 0.03 with and without
  `copy=False`), and seven more functions of the standard library have the same open timeout as `socket.create_connection` (in `http.client`,
  `ftplib`, `smtplib`, `poplib`, `imaplib`).
- **Impact:** each rule was written from memory of the other program. Its samples come from the same memory, so they agree with the rule.
- **Proposed fix:** four test files next to the tests of these gates. For the prefilter widen
  `test_every_text_a_regex_matches_holds_its_required_literal`, which asks the same question for four patterns, none with a code escape. sqlglot,
  pandas and numpy are in `[dev]` already; asyncpg and httpx are not, so add them or the signature test skips in CI. The docstring of the pandas
  gate speaks of pandas 3, so run that test only there. Follow the fix notes of the verdicts, not the first proposals: 41-U1 must keep reporting
  new arrays, which this judge confirms (peak 2.01 against 1.02). BEHAVIOUR CHANGE where a gate learns to see more (40-U5, 40-U6, 40-U16,
  44-U24, 51-U1).
- **Alternative reading:** the rule of `sql_where_mixed_and_or` may be meant for the WHERE's own level only. Then let the judge look only there, and say
  so in the docstring; the 16 other clauses stay.
- **Disposition:** RESOLVED in c386d04. The timeout tables are compared with the signatures of the standard library, requests, httpx and asyncpg (both added to [dev]), and the secret prefilter's required literal is checked against re over every combination of three pattern pieces, code escapes included.

## 58-U24 (P3) New defect: `missing_network_timeout` says that a bare httpx call can hang forever, but httpx stops after 5 seconds
- **Evidence:** `code_audit/network_timeout.py:37` and `:39` list httpx beside requests, and the message says "can hang indefinitely on an unresponsive
  server". `inspect.signature(httpx.get)` has the default `Timeout(timeout=5.0)`. Measured against a local server that accepts and never answers
  (`proto/silent_server.py`, httpx 0.28.1, requests 2.34.2):
  ```
  httpx.get(url)                   connected after 10.2 s, ReadTimeout 5.0 s later
  httpx.Client().get(url)          connected after  0.4 s, ReadTimeout 5.0 s later
  httpx.get(url, timeout=None)     connected after  0.4 s, still waiting 20 s later
  requests.get(url)                connected after  0.0 s, still waiting 20 s later
  ```
  The scanner reports the first two (P2) and is right about the last two.
- **Impact:** a finding with a false reason. It is the same class as 40-U26. No scanned consumer has one today: `src/` of pyutilz, llm_bench and finance have
  none, and neither have the two folders of social that use httpx most.
- **Proposed fix:** report an httpx call only for `timeout=None`, which the scanner can already tell. No green consumer turns red.
- **Alternative reading:** the docstring names httpx, so the rule may be a wish for an explicit value. Then change the reason in the message.
- **Disposition:** RESOLVED in 69e39ed. The proposed check or fix is in place.

## 58-U25 (P3) Widen the canary harness: text that Python reads as the same code gets the same verdict
- **Catches:** 48-U4, 48-U5, 48-U9, 40-U1 (P3), and the new defect 58-U33.
- **Evidence:** many gates skip a file early with a word test on the raw source, for example `predictable_tmp_path.py:44`
  `_SOURCE_WORDS = ("tempdir", "/tmp", "mktemp")`. The test rewrites each canary so that its AST stays equal, and the verdict must stay equal too.
  Output of `proto/same_ast.py` on 208 gates of 9c77ed4 (85 s in two slices) and of a second run that adds a comment (174 gates, 40 s):

  | Rewrite with an equal AST | violation lost | clean control reported |
  |---|---|---|
  | one letter of a string as a `\x` escape | 0 | 3 |
  | one string as two adjacent literals | 0 | 3 |
  | a comment on the reported line that holds words the gate looks for | 2 | 1 |
  | an identifier in a letter form that Python normalises (NFKC) | 25 | 2 |

  The three clean controls in the first two rows are doc_identifier_parity, git_child_env and unpruned_tree_walk. The two gates of the comment row
  are truncating_discretisation and unpruned_tree_walk (40-U1); its clean control is `loc_budget`, which counts lines, so that is correct. The
  canaries are weaker than the tests here: with the same rewrite applied to the samples inside four test files, `tests/` went from
  `117 passed` to `3 failed, 114 passed`, twice on the `/tmp` literal (48-U4 and 48-U9).
- **Impact:** the early word test is repeated in more than 20 gates, and only `machine_specific_paths.py:224` handles letters that fold to ASCII.
- **Proposed fix:** one `_core` helper `may_mention(source, words)` that answers True when the source holds a word, a backslash escape, two adjacent
  literals or a letter outside ASCII in a name. Then the harness test with the first three rewrites. No BEHAVIOUR CHANGE in practice; the gates
  read a few files more.
- **Limits:** nobody writes the NFKC form by accident, so do not block on that row. 48-U3 was not reproduced: its canary holds the word in another place.
- **Disposition:** RESOLVED in e7011d2. The proposed check or fix is in place.

## 58-U26 (P3) The same-meaning test for the `code_audit` scanners, with their own tests as the samples
- **Catches:** 40-U13, 40-U14, 40-U15 (P3), and the new defect 58-U27.
- **Evidence:** the 108 scanners have no canary, so 58-U6 does not reach them. But each one has a positive and a negative sample in its tests
  (`tests/code_audit/test_scanner_positive_and_negative_cases.py` holds that). The prototype is a pytest plugin. While a scanner's test file runs, it
  repeats every scanner call on copies of the sample whose files were rewritten as in 58-U6. The test itself still sees the real result. I
  ran 48 of the 115 test files, one process at a time (`proto/plug/scanner_samples.py`, two runs of four slices, 454 tests passed, 461 samples):
  ```
  SCANNER unread_declared_field: violation no longer reported: alias x2, from-as x2          <- 40-U15
  SCANNER salted_hash_seed: violation no longer reported: deep x2                            <- 40-U14
  SCANNER console_unicode: violation no longer reported: by-name x1                          <- 40-U13
  SCANNER sync_blocking_in_async: violation no longer reported: alias x1, from-as x1
  SCANNER parameter_aliasing_mutation: violation no longer reported: annotate x4
  SCANNER unguarded_optional_test_import: clean sample now reported: from x1, from-as x1
  SCANNER async_primitive_reinit_per_call: clean sample now reported: inline x1
  ```
  In total 28 different scanners lose a finding in at least one rewrite, and 14 report a sample that was clean before. The last line is a false
  alarm: `sem = asyncio.Semaphore(4); run(session, sem)` is clean, because the docstring exempts a primitive that is "handed to a helper as an
  argument", and `run(session, asyncio.Semaphore(4))` is reported.
- **Impact:** most of the scanners run by default wherever `code_audit` is used. Each scanner's tests use one spelling, so no test asks the question.
- **Proposed fix:** the plugin as a fixture in a new `tests/code_audit/conftest.py`, with a frozen list of (scanner, rewrite) pairs that may only shrink.
  No sample has to be written: a new scanner brings its own.
- **Limits:** 67 test files were not run. The 28 are not judged one by one; 58-U27 lists what I confirmed by direct calls. A rewrite can also
  change what a scanner is about, for example a moved import for `unreachable_import_fallback`; such pairs stay on the list with a reason.
- **Disposition:** RESOLVED in e7011d2. The proposed check or fix is in place.

## 58-U27 (P3) New defect: `code_audit` scanners miss a violation when the function was imported by name
- **Evidence:** the same lines in two spellings, given to the registered scanner by a direct call (`proto/scanner_forms.py`, number of findings, and
  the line that differs in the second spelling):
  ```
  nan_equality                     1 -> 0  MISSED          from numpy import nan
  sync_blocking_in_async           1 -> 0  MISSED          from time import sleep
  sync_blocking_in_async           1 -> 0  MISSED          from requests import get
  sync_blocking_in_async           1 -> 0  MISSED          from subprocess import run
  resource_handle_safety           1 -> 0  MISSED          from subprocess import Popen
  wall_clock_assertion             1 -> 0  MISSED          from time import perf_counter
  salted_hash_seed                 1 -> 0  MISSED          from numpy.random import default_rng as rng
  parameter_aliasing_mutation      1 -> 0  MISSED          local: list = x
  unguarded_optional_test_import   0 -> 1  FALSE POSITIVE  from pytest import importorskip
  ```
  So `async def f(): time.sleep(5)` is reported and `from time import sleep` with `sleep(5)` in the same place is not. The docstring of
  `scan_sync_blocking_in_async` (`code_audit/missed_await.py:203`) names one limit, calls inside helper functions, and not this one; it also calls the
  bug "P1 (a real, confirmed-in-the-wild event-loop-stall bug class)".
- **Impact:** a clean result for code that has the bug. I found no live miss today: pyutilz, llm_bench, finance and social import `sleep` by name in 20
  places, none of them in async code, and none compares with a `nan` imported by name. mlframe was not scanned.
- **Cause:** of the 99 scanner modules only `network_timeout.py` resolves names through `ImportAliases`. It does so since 40-T5 of round 2026-11-16,
  which fixed this class in one scanner and left it in the others.
- **Proposed fix:** a callee helper in `code_audit/_base.py` on top of `ImportAliases.qualified_name`, used by the scanners that compare a callee name;
  58-U26 shows which are left. BEHAVIOUR CHANGE: consumers can get new findings, so release it with a note and run it on them first.
- **Disposition:** RESOLVED in e356296. The proposed check or fix is in place.

## 58-U28 (P3) Widen `test_audit_exempt_marker_scanners.py`: one contract for `# audit-exempt`, for every scanner
- **Catches:** 44-U1, 44-U18, 44-U19, 44-U20 (P3), and the new defect 58-U29.
- **Evidence:** the file has a hand-written row for each scanner that somebody remembered. The prototype (`proto/plug/exempt_marker.py`) is a pytest plugin
  like the one of 58-U26: while a scanner's own tests run, it puts the marker on every line that the scanner reports and asks again. With a
  reason of 20 characters, which CHANGELOG 1.23.5 gives as the minimum, the public gate must accept the file, and so must a scanner that reads
  the marker itself. With 19 characters, or with no reason, both must still report. Output on 9c77ed4 over 26 test files (two runs of 12 s,
  shortened):
  ```
  MARKER [gate, 19 characters] wrong verdict in 14 scanner(s): additive_epsilon_denominator bare_except credential_shaped_log_arg ...
  MARKER [gate, 19 characters] wrong verdict in 15 scanner(s): duplicate_function_body except_skip_masks_call_under_test ...
  MARKER [gate, 20 characters] wrong verdict in 1 scanner(s): retry_loop
  ```
  So all 29 scanners judged accept 19 characters (44-U20). The other three findings are rules without a test. The contract notices each of their
  mutants, one run each: the filter of the gate switched off (44-U18), and the marker ignored in `optional_dep_test_import` (44-U1),
  `machine_dependent_test` and `nondiscriminating_test` (44-U19).
- **Impact:** the marker is the only way to accept one place by hand, and for three scanners nothing would notice if it stopped working.
- **Proposed fix:** the plugin as a fixture in the new `tests/code_audit/conftest.py` of 58-U26; a new scanner is covered by its own positive
  sample. First decide between 19 and 20: CHANGELOG 1.23.5 says 20, the text of three scanners says 19 (`optional_dep_test_import.py:58`,
  `salted_hash_seed.py:19`, `unread_declared_field.py:80`). BEHAVIOUR CHANGE if it becomes 20: a consumer's reason of 19 characters stops
  working.
- **Limits:** 20 of the 23 scanners that read the marker themselves were judged. The plugin leaves out calls with extra arguments (import cycles, near
  duplicates) and lines that are comments (comment_names_missing_symbol). One more line of the output, `unthrottled_hot_loop_log` with 20
  characters, is an artefact: that sample holds a file that does not parse on purpose.
- **Disposition:** RESOLVED in 515b963. The proposed check or fix is in place.

## 58-U29 (P3) New defect: a busy retry loop cannot be exempted, because the marker turns it into another finding
- **Evidence:** `while True:` with `try: return do_connect()` and `except ConnectionError: continue`, and each marker that a user can write on the
  reported line, through the public gate (`proto/exempt_probe.py`):
  ```
  no marker                reported: busy_retry_loop [P1] mod.py:2 -- `while True:` retry loop's except handler has no `sleep()
  busy_retry_loop          reported: unbounded_retry_loop [Low] mod.py:2 -- `while True:` retry loop with a sleep-backed except
  unbounded_retry_loop     reported: busy_retry_loop [P1] mod.py:2 -- `while True:` retry loop's except handler has no `sleep()
  both, busy first         reported: unbounded_retry_loop [Low] mod.py:2 -- `while True:` retry loop with a sleep-backed except
  both, unbounded first    reported: busy_retry_loop [P1] mod.py:2 -- `while True:` retry loop's except handler has no `sleep()
  ```
  `code_audit/retry_loops.py:142` tests the marker inside the `if` of the first shape. An exempt loop therefore falls into the `elif` of the second
  shape, whose message says that the loop sleeps. The existing test has such a loop (`test_audit_exempt_marker_scanners.py:110`), but it looks only
  at findings with the id it exempted (line 119).
- **Impact:** a reasoned exemption is refused; only the baseline is left. The loop must have no `break` and no bounding `raise`.
- **Proposed fix:** decide the shape first and test the marker for that shape after it. The contract of 58-U28 holds it. No green consumer turns red.
- **Disposition:** RESOLVED in 515b963. The proposed check or fix is in place.

## 58-U30 (P3) New tests for `host_gate_lock`: one fault at every file operation, and every order of two gates
- **Catches:** 57-U9, 57-U14, 57-U17 (P3), and the new defects 58-U31 and 58-U32.
- **Evidence:** the lock takes its clock, sleep and liveness probe as parameters, so both tests run in one process without waiting. Test 1 lets
  each file operation of `held()` fail once and be interrupted once. When `held()` is over, no ticket and no heartbeat thread of this process may
  remain, and an empty queue may not make it wait. Output on 9c77ed4 (`proto/lock_faults.py`, 4.5 s, exit 1, shortened):
  ```
  [left-behind] `rename it into place` fails once: ['tmp-....ticket'] still in the lock directory
  [waited] `set its mtime` fails once: 180 s on an empty queue
  [still-beating] `list the queue` is interrupted: 1 heartbeat thread(s) still running
  [left-behind] `remove the ticket` fails once: ['q-....ticket'] still in the lock directory
  [left-behind] the wait behind another holder is interrupted: ['q-....ticket'] still in the lock directory
  13 faults, 9 of them break the invariant
  ```
  Test 2 runs a whole `acquire()` of gate B before each file operation of gate A; at most one may hold the lock. Its output is in 58-U31.
- **Impact:** a ticket that stays behind blocks every other session until it is 180 s old. The 18 tests of the lock fail the probe and the
  listing, never the write, the rename, the utime or the unlink.
- **Proposed fix:** both tests in `tests/test_host_gate_lock.py`, parametrized. In the lock: call `acquire()` inside the `try` of `held()`, delete the
  temporary file when the rename fails, and retry the unlink. No BEHAVIOUR CHANGE.
- **Disposition:** RESOLVED in f94d943. A fault and an interrupt at every file operation; the lock already held.

## 58-U31 (P3) New defect: two gates can hold the host lock at the same time
- **Evidence:** `host_gate_lock.py:180` reads the clock and line 181 puts it into the ticket's name; the ticket becomes visible later, at line 186. The
  live ticket whose name sorts first holds the lock (line 329). A gate that reads the clock first and writes second is ahead of a gate
  that has already acquired. Output on 9c77ed4 (`proto/lock_interleave.py`, exit 1):
  ```
  [two-holders] B queues and acquires before A's write_text() call no 1: both hold the lock
  [two-holders] B queues and acquires before A's replace() call no 1: both hold the lock
  [two-holders] the wall clock moves by -5 s while a holder runs: the next gate holds the lock too
  7 orders tried, 3 with two holders
  ```
  The time between the clock read and the visible ticket was 28 to 35 ms in five fresh processes on this machine. Of that, 27 to 33 ms is
  `_process_create_time` (line 182), which imports psutil. With psutil already imported it was about 1 ms. The command line calls `acquire()`
  before anything else needs psutil, so the hooks have the long window.
- **Impact:** two gates that start within that time both run, and after a step of the wall clock back every gate that starts within the step runs
  beside the holder. The module exists because parallel heavy gates used up the memory. Rare, and it leaves no message.
- **Proposed fix:** use the queue for the order only, and decide who holds with a second file that is created with `O_CREAT | O_EXCL` and holds the
  ticket's name; it is stale when that ticket is gone. Older copies of the module do not know the file, so both copies must be updated together.
  A one-line step that shortens the window about 30 times but does not close it: call `_process_create_time` before the clock is read. No
  BEHAVIOUR CHANGE for a consumer.
- **Disposition:** RESOLVED in ad32605. The proposed check or fix is in place.

## 58-U32 (P3) New defect: `HostGateLock.release()` leaves its ticket in the queue when one `unlink` fails
- **Evidence:** `host_gate_lock.py:353-358`: `self._path(self._ticket).unlink()`, `except OSError: pass`, `self._ticket = None`. Every other file
  operation of the class goes through `_retry`, this one does not. With one `PermissionError` from `unlink` (`proto/lock_faults.py`):
  ```
  [left-behind] `remove the ticket` fails once: ['q-....ticket'] still in the lock directory
  ```
- **Impact:** on Windows an open handle of a virus scanner or of another waiter that reads the ticket makes `unlink` fail. The command line tool
  exits soon after, so the next waiter removes the ticket as dead. A process that lives on, such as a test session that uses `held()`, keeps all
  others waiting for up to 180 s, because the heartbeat has stopped and the name is forgotten.
- **Proposed fix:** `self._retry(lambda: path.unlink(missing_ok=True), ...)`, and print a line when it fails for good. No BEHAVIOUR CHANGE.
- **Disposition:** RESOLVED in ad32605. The proposed check or fix is in place.

## 58-U33 (P3) New defect: a word in a comment silences `truncating_discretisation`
- **Evidence:** `truncating_discretisation.py:39` is a pattern of words such as `round`, `floor`, `is_integer`, `isclose` and `integer`. Lines 74-76
  search it in the raw text of the whole `if` block, comments included. Two functions that differ only in a comment:
  ```python
  def prep(y):                              # reported at the `if`
      if len(np.unique(y)) <= 32:
          y = y.astype(np.int64)
      return y

  def prep_with_a_comment(y):               # not reported
      if len(np.unique(y)) <= 32:
          y = y.astype(np.int64)  # TODO: nobody checks is_integer here, so 0.5 becomes 0
      return y
  ```
- **Impact:** a comment that describes the defect hides it. The docstring does not mention comments.
- **Proposed fix:** search the names and calls of the block (`ast.unparse` of the node, or its identifiers), not its lines. 58-U25 holds it.
  BEHAVIOUR CHANGE: a consumer can get a finding that a comment hid.
- **Disposition:** RESOLVED in fb6f17f. The proposed check or fix is in place.

## 58-U34 (P3) New defect: two gates report correct code when the guard has another import form
- **Evidence:** both were found by 58-U6 on the gates' own clean controls:
  ```
  api_floor: [from] clean control now reported: seed.py:6: [api-floor] 'pathlib.Path.write_text(newline)' requires Python 3.10, above the floor 3.8; guard it (sys.version...
  destructive_tests_throwaway_only: [alias] clean control now reported: tests/test_seed_db.py:7: [destructive-test-no-throwaway-accessor] writes SQL against a database...
  ```
  `api_floor.py:82` accepts `version_info` only as an attribute (`sys.version_info`), so `from sys import version_info` and then
  `if version_info >= (3, 10):` is not a guard for it. For `TYPE_CHECKING` line 84 accepts the plain name too.
  `destructive_tests_throwaway_only.py:256` compares the plain callee name with the accessor names, so
  `from tests._live_dsn import throwaway_dsn as dsn` is not seen, although line 254 resolves aliases for `connects`.
- **Impact:** correct code turns a gate red. The first form is common in libraries that support old Python versions.
- **Proposed fix:** resolve both names through `ImportAliases`, which the second gate already has at hand. No BEHAVIOUR CHANGE for a green consumer.
- **Disposition:** RESOLVED in a747b47. The proposed check or fix is in place.

## 58-U35 (P3) New defect: `raw_write_row_count` does not see a statement that is held in a name
- **Evidence:** 58-U6 found it. Both findings of the gate's own canary disappear when the SQL goes through a local variable:
  `conn.execute("UPDATE visits SET a = 1")` is reported, `sql = "UPDATE visits SET a = 1"` with `conn.execute(sql)` is not. `_sql_text`
  (`raw_write_row_count.py:38-48`) reads a string, an f-string or `text(...)` and has no answer for a name; the docstring does not mention the limit.
  Tracked files of four consumers, read only (`proto/sql_in_a_name.py`):
  ```
  pyutilz: 664 tracked files, 31 with a write and an execute; reported 0, with the name written back 0
  finance: 16 tracked files, 5 with a write and an execute; reported 0, with the name written back 0
  llm_bench: 64 tracked files, 2 with a write and an execute; reported 2, with the name written back 2
  social: 2332 tracked files, 362 with a write and an execute; reported 6, with the name written back 24
  ```
  I read two of the 18 places. In `_mark_sent_manually` (social, `upwork/new_scraper/dashboard/data.py`) `cur.execute(_MARK_SENT_MANUALLY_SQL, ...)`
  runs and nothing reads `rowcount`.
- **Impact:** in the consumer with the most raw writes three of four are not seen. None of the four runs the gate today; social has it on its list of
  gates to look at, so it would decide on the 6.
- **Proposed fix:** follow a name that is bound once, in the function or at module level. `psycopg2_param_arity` has that lookup for module-level names
  (`_module_texts`, line 87); make it one `_core` helper. BEHAVIOUR CHANGE: more findings, 18 more in social.
- **Disposition:** RESOLVED in 899443a. The proposed check or fix is in place.

## 58-U36 (P3) New defect: two gates judge a method call only when its object is built in the same expression
- **Evidence:** direct calls on 9c77ed4, both gates on two spellings of the same code:
  ```
  unsafe_deserialization   return pickle.Unpickler(fh).load()                    reported
  unsafe_deserialization   u = pickle.Unpickler(fh); return u.load()             not reported   (dill.Unpickler: the same)
  polars_null_equality     df.filter(pl.col("a").is_in([None, 1]))               reported
  polars_null_equality     a = pl.col("a"); df.filter(a.is_in([None, 1]))        not reported   (a == None: the same)
  ```
  `unsafe_deserialization.py:403` asks that the receiver of `.load` is itself the constructor call. `polars_null_equality.py:153` asks for a
  `pl.col(..)` call, while its first rule does follow a name (`a.min() == a.max()` is reported).
- **Impact:** the two-line form is the usual one for an `Unpickler`, because attributes such as `persistent_load` are set between the lines. A
  loader of unverified bytes passes the gate. No live miss today: pyutilz, llm_bench and finance have no `Unpickler(` call, mlframe calls only
  its own restricted subclasses.
- **Alternative reading:** a code comment in the first gate says "built in the same expression", and the docstring of the second one writes
  `pl.col(...)` for this rule. Neither docstring says that the held form is out of scope.
- **Proposed fix:** both gates accept a name that is assigned once in the function from such a call. The last-but-one row of the table in
  58-U6 holds it. BEHAVIOUR CHANGE: a consumer with the two-line form gets a finding.
- **Disposition:** RESOLVED in 899443a. The proposed check or fix is in place.

## 58-U37 (P3) New test: the documented setup installs what the hooks start
- **Catches:** 56-U3, 56-U6 (P3).
- **Evidence:** the test reads the `python -m X` commands of `.pre-commit-config.yaml`, also behind the `--` of the lock, maps each X to its
  distribution, and compares with what the documented `pip install` line brings (the dependencies and extras of `pyproject.toml`, followed through
  other extras). Output on 9c77ed4 (`proto/hook_env.py`, exit 1, shortened):
  ```
  CLAUDE.md documents: ['pip install -e .']
    [hook-env] `python -m host_gate_lock` (6 hooks: mypy-blocking, ...) comes from ['host-gate-lock'], which that setup does not install
    [hook-env] `python -m pytest` (2 hooks: self-gates-blocking, consumers-pinned-tests) comes from ['pytest'], which that setup does not install
  README.md documents: ['pip install -e ".[dev]"', 'pip install -e .[dev]']
    [hook-env] `python -m host_gate_lock` (6 hooks: mypy-blocking, ...) comes from ['host-gate-lock'], which that setup does not install
    [hook-env] `python -m mypy` (3 hooks: mypy-blocking, mypy-platform-linux, mypy-platform-darwin) comes from ['mypy'], which that setup does not install
  ```
  With the CLAUDE.md line mypy (3 hooks), ruff (1) and xdist (1) are missing too.
- **Impact:** after the documented setup every pre-push hook fails. That is one more reason to work without hooks, as in 56-U2.
- **Proposed fix:** the test, next to `tests/test_python_classifiers_match_ci.py`. Then add `mypy` to `[dev]`, and write one setup line in both
  documents that also installs `packages/host_gate_lock`. No effect on consumers.
- **Disposition:** RESOLVED in 5d15a0d. The proposed check or fix is in place.

## 58-U38 (P3) Enable `drifted_duplicate_functions` on this repo and test for equal bodies too: one question, one definition
- **Catches:** 52-U2, 52-U3, 42-U8, 40-U30 (P3).
- **Evidence:** four looks at the package's own source (`proto/copies.py`, 16 s, and `proto/same_name_sets.py`, 2 s, both exit 1, shortened): the
  shipped gate, which this repo does not enable; equal bodies in two modules under any name, which the gate leaves out by design; one table of
  paths put to every function that is called `is_test_path` or `is_test_file`; and one constant name with overlapping, but different, sets of words.
  ```
  1. find_drifted_duplicate_functions: 11 name(s) with near-identical copies
     _marked | cuda_block_slack_declared.py:50 cuda_grid_caps.py:93 cuda_hw_tuned_literals.py:132 cuda_memory_share_gates.py:71 shared_mutable_placeholder.py:81
  2. 18 group(s) of equal bodies with at least 40 syntax nodes in two or more modules
     find_cuda_block_slack_declared, find_cuda_grid_caps, find_cuda_memory_share_gates, find_cuda_tree_reduction_block | ...
     _marker_reason | global_write_via_reexport_alias.py:98 route_literal_after_catchall.py:88 thread_lifecycle.py:106 unpruned_tree_walk.py:76
  3. is this path a test?                      conftest.py  test/x.py  tests/x.py  pkg/x_test.py
     _core.shared_helpers.is_test_path         yes          no         yes         no
     _gate_report._is_test_file                yes          no         no          yes
     _text_ratchet.is_test_path                no           yes        yes         yes
     code_audit._base.is_test_file             no           yes        yes         yes
     cross_package_private_names._is_test_file yes          no         no          yes
     njit_twin_untested._is_test_path          yes          yes        yes         yes
     phantom_code_references._is_test_file     no           no         yes         yes
  4. 708 constants, 18 name(s) with values that drifted
     _SEED_KEYWORDS: 3 modules, 3 values, common ['random_state', 'seed']
         code_audit/salted_hash_seed.py:22 also has ['rng_seed']
         cuda_parity_test_shape.py:48 also has ['random_seed']
         hardcoded_seed_in_library.py:51 also has ['rand_state', 'random_seed', 'rng', 'seed_value']
  ```
  42-U8 names four of the seven definitions in look 3. `_SEED_KEYWORDS` is 40-U30. Other names of look 4 with three or four different values are
  `_DICT_FACTORIES`, `_LOG_METHODS`, `_MUTATORS`, `_EXIT_CALLS` and `_DEFAULT_EXCLUDE`.
- **Impact:** a fix in one copy does not reach the others, and one file is a test for one gate and production code for the next. `_marker_reason` is
  the loop behind 58-U8: 49-U6 is in four gates because the code is.
- **Proposed fix:** round 2026-11-07 (52-F2, 52-F3) proposed to enable the gate and deferred it until the remaining groups are gone. There were 7
  then, there are 11 now. So enable it now with the 11 names in `allow`, a list that may only shrink. Add look 2 to
  `tests/test_shared_helpers_in_core.py` with today's 18 groups frozen, look 3 with one definition as the goal, and look 4 with its 18 names frozen.
  Some of these sets differ for a reason; then the constant deserves a name that says it. No BEHAVIOUR CHANGE by the check; merging the test-path
  helpers is one (see the verdict of 42-U8).
- **Alternative reading:** "is this file a test" and "does this path belong to the tests" are two questions. Then two functions are right, and
  their names should say which is which.
- **Disposition:** RESOLVED in 41641d5. The gate runs here with nothing allowed; equal bodies and drifted constants are empty lists.

## 58-U39 (P3) Widen `env_flag_parsing` to numbers: a value that is no number gets an answer
- **Catches:** 42-U5, 57-U18 (P3), and the new defect 58-U41.
- **Evidence:** the rule looks at `int(...)` and `float(...)` on a value read from the environment. It reports a call without a guard, and a guard
  (`except ValueError` or `.isdigit()`) that replaces the value and neither raises, prints nor logs. Output on 9c77ed4
  (`proto/env_numbers.py --prefix PY_CI,AUTOPSIA tree`, exit 1, shortened):
  ```
  == tree: 477 files, 91 environment reads, 9 finding(s)
    src/py_ci_shared/_core/memory.py:60: [bad-env-value-silent] PY_CI_SHARED_PARSE_CACHE_MB: a value that is no number is replaced without a word (`mb = -1`)
    src/py_ci_shared/_core/source.py:83: [bad-env-value-crash] PY_CI_SHARED_MAX_SCANNED_BYTES: `int(os.environ.get('PY_CI_SHARED_MAX_SCANNED_BYTES') ...
    src/py_ci_shared/code_audit/registry.py:522: [bad-env-value-silent] PY_CI_SHARED_AUDIT_POOL_MIN_BYTES: a value that is no number is ignored without a word
    src/py_ci_shared/code_audit/registry.py:652: [bad-env-value-silent] PY_CI_SHARED_AUDIT_MAX_WORKERS: a value that is no number is ignored without a word
    src/py_ci_shared/host_gate_lock.py:427: [bad-env-value-crash] AUTOPSIA_GATE_LOCK_WAIT_S: `float(os.environ.get(ENV_WAIT_S, WAIT_S))` raises ValueError ...
    src/py_ci_shared/worker_budget.py:95: [bad-env-value-silent] PY_CI_WORKERS: a value that is no number is ignored without a word
  ```
  The real readers, each in its own process with a typo in the value (`proto/env_numbers_run.py`, shortened):
  ```
  PY_CI_SHARED_PARSE_CACHE_MB=512MB          exit 0  names the variable: no   budget None
  PY_CI_SHARED_AUDIT_MAX_WORKERS=one         exit 0  names the variable: no   workers 3
  AUTOPSIA_GATE_LOCK_WAIT_S=3h               exit 1  names the variable: no   traceback, ValueError: could not convert string to float: '3h'
  ```
- **Impact:** the first two variables exist to protect a small machine from running out of memory. A typo switches the protection off and nobody
  hears about it.
- **Proposed fix:** the package already has the right form for `PY_CI_SHARED_WORKERS` (`_pytest_workers.py:49-53`: a warning that names the variable and
  the value). Make it one `_core` helper and use it for these variables. Add the rule to `env_flag_parsing`, which leaves numbers out today and
  says so, with the same `prefixes=`. No BEHAVIOUR CHANGE for a valid value; a consumer has to turn the new rule on.
- **Limits:** a value that first goes through another function is not followed.
- **Disposition:** RESOLVED in 42090fa. The proposed check or fix is in place.

## 58-U40 (P3) New test: what a user can set or start is named in a README
- **Catches:** 43-U3, 47-U4 (P3).
- **Evidence:** three lists computed from the code, compared with the documents: the keys that the loader accepts in `[tool.py_ci_shared]`, the
  modules with a `__main__` block, and the environment variables that start with the package's prefixes. Output on 9c77ed4 (`proto/doc_surface.py`,
  8 s, exit 1, shortened):
  ```
  [undocumented-key] `secret_shapes` in [tool.py_ci_shared] is accepted by _core/config.py:167 and is not in the README section that describes the table
  [undocumented-key] `skip` in [tool.py_ci_shared] is accepted by _core/config.py:167 and is not in the README section that describes the table
  [undocumented-tool] python -m py_ci_shared.host_gate_lock is in none of README.md, CLAUDE.md, WRITING_TESTS.md
  [undocumented-tool] python -m py_ci_shared.sync_and_push is in none of README.md, CLAUDE.md, WRITING_TESTS.md
  [undocumented-tool] python -m py_ci_shared.wrap_prepush_hooks is in none of README.md, CLAUDE.md, WRITING_TESTS.md
  [undocumented-variable] 16 of 22 variables that the package reads are in no README: AUTOPSIA_GATE_LOCK_DIR, ..., PY_CI_SHARED_AUDIT_MAX_WORKERS,
  ..., PY_CI_SHARED_MAX_SCANNED_BYTES, PY_CI_SHARED_NO_CACHE, PY_CI_SHARED_PARSE_CACHE_MB, ..., PY_CI_SHARED_WORKERS
  ```
  `secret_shapes` and the 16 variables are in no report of the round. It also lists `_consumers` and `_core.open_audit`, which are internal.
- **Impact:** a user learns of the switch that turns the cache off, or that caps the workers, only from the CHANGELOG or the source.
- **Proposed fix:** the third list needs no new code: enable the shipped gate `readme_env_var_parity` on this repo and write the table it asks for.
  Add the first two lists as one test next to `tests/test_audit_20261116_registry_docs.py`, with the internal modules exempt by name. No effect on
  consumers.
- **Alternative reading:** some of the variables are for this repo's own developers (`PY_CI_SHARED_STALE_SWEEP_OUT`, `PY_CI_SHARED_CLI`). One line that
  says so is enough for them.
- **Disposition:** RESOLVED in f297fd8. The proposed check or fix is in place.

## 58-U41 (P3) New defect: a typo in `PY_CI_SHARED_MAX_SCANNED_BYTES` stops every pytest run, also where no gate is enabled
- **Evidence:** `_core/source.py:83` runs at import: `MAX_SCANNED_BYTES = int(os.environ.get("PY_CI_SHARED_MAX_SCANNED_BYTES") or 16 * 1024 * 1024)`. The
  pytest plugin of the package imports that module. A folder with one test that has nothing to do with the package:
  ```
  $ python -m pytest -q -n 0 .                                            1 passed in 1.76s
  $ PY_CI_SHARED_MAX_SCANNED_BYTES=16MB python -m pytest -q -n 0 .        ValueError: invalid literal for int() with base 10: '16MB'
  ```
- **Impact:** every project in the same environment is affected. README.md:480-482 says that the plugin "does nothing until this table exists". The
  README does not name the variable (58-U40), so its unit is a guess.
- **Proposed fix:** read the value at first use, through the helper of 58-U39: a warning and the default. No BEHAVIOUR CHANGE.
- **Disposition:** RESOLVED in 42090fa. The proposed check or fix is in place.

## 58-U42 (P3) Widen `stale_source_citations`: no bare line number, and a cited section must exist
- **Catches:** 48-U8, 54-U4 (P3).
- **Evidence:** the gate reads `path.py:N`. It does not read "line N" without a file name, nor a citation of a document. The prototype reports a
  comment that sends the reader to a bare line number, a docstring that cites `FILE.md:N`, and a section or item that mlframe's CUDA.md does not
  have. Output on 9c77ed4 with CUDA.md of mlframe's origin/master (`proto/citations_live.py`, exit 1, shortened):
  ```
  [bare-line-citation] src/py_ci_shared/code_audit/registry.py:874: `at line 662` is `"code_audit: %d of %d workers fit in the free memory (%d MiB` today
  [bare-line-citation] src/py_ci_shared/cuda_atomic_determinism.py:5: CUDA.md:254 is `- `cuda/choose-launch-configuration`: block size a multiple of` today
  [no-such-section] src/py_ci_shared/cuda_grid_caps.py:4: CUDA.md 18.c (section 18 has the items 1, 2, 3, 4)
  20 section citations read, 6 finding(s)
  ```
  The second line is new, in no report of the round. 62f3f61 wrote that citation on 2026-11-16; mlframe's 32a0502de moved the cited entry from line
  254 to line 255 on the same day. Of the other three findings one citation is still right (CUDA.md:48) and two are no citations: a comment that
  explains the number 1 (`comment_names_missing_symbol.py:132`) and an example (`docs_inventory_parity.py:312`).
- **Impact:** a reader who follows the citation finds unrelated text. Small, but no other check can notice it.
- **Proposed fix:** the bare-line rule as an option of `stale_source_citations`; the repair for a hit is to cite a name or a section. The section rule
  is a test of this repo. No job here checks mlframe out (`configs/consumers.toml` lists pyutilz, llm_bench and claude-usage-notifier), so it runs
  where an mlframe checkout is at hand and says so when it skips. No BEHAVIOUR CHANGE while the option is off.
- **Disposition:** RESOLVED in 478d88b. Rule `bare-line-citation`, and a test that cited CUDA.md sections exist (runs where an mlframe checkout is at hand).

## 58-U43 (P3) Widen `tests/test_python_classifiers_match_ci.py`: a version range in the prose names the blocking versions
- **Catches:** 43-U1, 46-U12 (P3).
- **Evidence:** the test already computes the blocking versions of self-ci and compares the classifiers with them. The addition expands ranges such as
  "3.9 to 3.13 and 3.15" in README.md and CLAUDE.md. Output on 9c77ed4 (`proto/python_prose.py`, exit 1):
  ```
  README.md:7: `3.9 to 3.13 and 3.15` leaves out ['3.14'], which self-ci blocks on
  CLAUDE.md:69: `3.9 to 3.13` leaves out ['3.14', '3.15'], which self-ci blocks on
  2 stale version range(s); advertised by the classifiers == blocking: True
  ```
- **Impact:** README says that a red 3.14 cannot stop a release. It can.
- **Proposed fix:** about 15 more lines in the existing test. Better for CLAUDE.md: write "every Python of self-ci's matrix", then nothing can go stale.
- **Disposition:** RESOLVED in 7253dc9. The proposed check or fix is in place.

## 58-U44 (P3) Widen `uncalled_functions`: a module-level name that nothing reads
- **Catches:** 52-U5, 52-U6, 52-U17, 42-U12 (P3).
- **Evidence:** the gate judges private functions only (`private_only = true` in this repo's configuration). The widened rule judges constants,
  classes and public names of `_core` too. `__all__`, a re-export, a docstring or a comment is not a use. Output on 9c77ed4
  (`proto/dead_names.py`, 39 s, exit 1): `2400 names judged, 17 dead`. The 17: `process_rss_bytes` (`_core/memory.py:45`), `files_read_by_last_scan`
  (`_core/scan.py:138`), `SILENT_RULES` (`adoption_matrix.py:113`), `_EXACT_COVERS` and `_WORDS_RE` (`arb_checks.py:89`, `:110`),
  `_PYTEST_INVOKE_RE` and `_PYTEST_IGNORE_RE` (`ci_test_dir_reachability.py:46`, `:47`), `_TRAILING_COMMENT_RE` (`ci_workflow_gate.py:62`), `_JOB_KEY_RE`
  (`ci_workflow_timeout_gate.py:62`), `_MUTABLE_LITERAL_TYPES` (`code_audit/mutable_defaults.py:52`), `_ASSERT_HELPERS`
  (`code_audit/test_asserts_against_production_constant.py:29`), `_ScopeNode` (`config_call_site_parity.py:123`), `_GETTERS` (`env_flag_parsing.py:33`),
  `_Loop` (`vacuous_loop_assertions.py:156`), and three that no report of the round names: `FLOOR_PARAM` (`_core/gate_contract.py:24`), `parent_of`
  (`_core/node_index.py:170`) and `_CONTINUE_ON_ERROR_RE` (`ci_workflow_gate.py:55`). `git grep -w` confirms the three: only the definition, `__all__` or
  a re-export, and a docstring or comment. The rule also lists 8 names that only tests use, among them `forget_tree_digests` (42-U12).
- **Impact:** a dead pattern reads like a rule that is applied. For `forget_tree_digests` the missing call was the defect.
- **Proposed fix:** an option of `uncalled_functions` for constants and classes, on in this repo and off by default. Remove the 17 names, or give a
  reason for each public one. BEHAVIOUR CHANGE only for a consumer that turns the option on.
- **Disposition:** RESOLVED in 5c29159. The proposed check or fix is in place.

## 58-U45 (P3) New defect: `uv_lock_parity` blames `uv.lock` for a syntax error in `pyproject.toml`
- **Evidence:** a folder with a valid `uv.lock` and a `pyproject.toml` whose `dependencies = ["numpy>=1"` has no closing bracket. Actual output of
  `find_uv_lock_parity`:
  ```
  UnparsedFilesError 1 file(s) could not be read or parsed:
    uv.lock: Unclosed array (at end of document)
  ```
  `uv_lock_parity.py:213-215` loads both files in one `try` and names the lock (`rel`) in both cases. 58-U13 found it.
- **Impact:** the user looks for the error in the wrong file. The verdict (red) is right.
- **Proposed fix:** load the two files one after the other and name the one that failed. No BEHAVIOUR CHANGE.
- **Disposition:** RESOLVED in 0178dc8. The proposed check or fix is in place.

## 58-U46 (P3) New defect: `ci_workflow_paths` does not check a script path in quotes
- **Evidence:** the violation canary has `- run: python tools/seed_gone.py` and gives 5 findings, one of them
  "runs `tools/seed_gone.py`, which does not exist in the repository". With `- run: python "tools/seed_gone.py"` it gives 4, and this one is missing.
  `_RUN_SCRIPT_RE` (`ci_workflow_paths.py:57`) wants the path directly after the interpreter name; `_WORKING_DIR_RE` (line 54) accepts quotes. The
  docstring gives the shape `python <path>` and does not mention quotes.
- **Impact:** a step that runs a deleted script passes when the path is quoted.
- **Proposed fix:** allow an optional quote in `_RUN_SCRIPT_RE`, or use the shared command splitter of 58-U14. BEHAVIOUR CHANGE: a consumer with
  such a dead path turns red.
- **Disposition:** RESOLVED in c142679. The proposed check or fix is in place.

## What to widen

| Place that exists today | What it gets |
|---|---|
| `tests/test_gate_teeth.py` (the canary harness) | 58-U6, 58-U25, 58-U8, 58-U13, 58-U14, 58-U16, each with a frozen list that may only shrink. In `_core` and `_gate_report`: one helper each for the word prefilter, for assignments, for shell commands and for markers |
| `tests/code_audit/` (a new `conftest.py` there), `test_audit_exempt_marker_scanners.py` | 58-U26, 58-U28 |
| gate `entry_points_resolvable` | 58-U1 |
| `release_guard.py prepare`, `install_safe_hook --check` | 58-U3 |
| `cache_key_sensitivity.assert_key_sensitive`, `tests/test_corpus_drift.py` | 58-U4 |
| `tests/test_safe_precommit.py`, `test_host_gate_lock.py`, `test_sync_and_push.py` | 58-U5; 58-U30 and 58-U21; 58-U22 |
| `tests/test_bump_pin.py`, `test_wrap_prepush_hooks.py`, `test_core_baseline.py`, `test_tool_pin_docs.py` | 58-U9; 58-U10; 58-U18; 58-U19 |
| `tests/test_route_literal_after_catchall.py` and the tests of the five rules in 58-U23 | 58-U15, 58-U23 |
| gates `tracker_summary_parity` and `round_filing_problems` | 58-U12 |
| gate `drifted_duplicate_functions` (enable it here), `tests/test_shared_helpers_in_core.py` | 58-U38 |
| gate `readme_env_var_parity` (enable it here) | 58-U40, its third list; the other two are a new test |
| gates `env_flag_parsing`, `stale_source_citations`, `uncalled_functions` | 58-U39, 58-U42, 58-U44 |
| `tests/test_python_classifiers_match_ci.py` | 58-U43 |
| `adoption_matrix` and the import census | 58-U20 |
| nothing fits, so it is new | shared gate: 58-U2. Tests of this repo: 58-U11, 58-U37 |

## Root causes that no check can hold

78 findings stay without a check. For most of them the answer is one regression test with the fix.

| Root cause | Findings | Why, and what helps |
|---|---|---|
| The scope of one rule | 53-U7 (P2), 40-U10, 40-U11, 40-U21, 40-U22, 40-U23, 50-U4, 53-U1, 53-U8, 54-U2 | Each one is a decision about what the rule means. One habit helps: the clean canary holds every form that the docstring calls "not reported". It would have shown 53-U3 and 53-U7 |
| A spelling too special for a general rewrite | 40-U7, 40-U9, 40-U31, 48-U3, 50-U3, 53-U9, 53-U10, 54-U6, 54-U7 | One sample per fix. A rewrite for tuple targets shows 40-U9 and 33 more gates, but hardly anybody writes that |
| Prose about behaviour | 43-U2, 43-U5, 46-U7, 47-U3, 47-U5, 48-U2, 48-U6, 48-U7 = 48-U10, 52-U7, 52-U18 | Only a reader can compare such a sentence with the code. A sentence that names a version, a variable, a line or a section is held by 58-U43, 58-U40 and 58-U42 |
| A document of another repository | 54-U1, 54-U3, 54-U5 | CUDA.md is part of mlframe, so the check belongs there |
| A test with one shape of its input | 44-U2, 44-U3, 44-U6, 44-U10 to 44-U13, 44-U16, 44-U23, 44-U26, 44-U27, 42-U9 | A mutation run per new gate would show them. The driver exists (`mutation_rerun`, README.md, "Per-module mutation testing"), but nothing asks for a run. Make it a step of the brief for a new gate, not of CI |
| What one process does once | 57-U2, 57-U5, 57-U15, 57-U23, 57-U24, 42-U21, 45-U1 | A test with the fix. 57-U2 needs a decision first: how long may a live holder be silent? |
| Readers and prefilters of one gate | 40-U20, 53-U5, 53-U11, 52-U16, 54-U9, 42-U3, 50-U1, 51-U2, 51-U3 | A test with the fix |
| Wording of a message | 47-U2, 49-U1, 49-U3, 49-U4 | A snapshot test keeps the words of today. It cannot say that they help |
| Cost | 48-U1, 42-U4 | On a shared machine a timing test fails by chance. Count calls in the profile script |
| Errors of the audit itself | 41-U6, 44-U21 | A second reader, as in this round |
| Decisions and housekeeping | 46-U2, 46-U5, 46-U8, 46-U9, 52-U1, 52-U4, 52-U8, 52-U10, 52-U12 | For 46-U2 the tag command could ask `release_guard.py ci-green` first. 58-U12 shows that the rounds of 52-U10 are not finished |

## Considered and not raised

- One test that asks every gate for its floor and its git parameter (`proto/floor_and_git.py`): green on 9c77ed4 for the four gates of 44-U3, 44-U6,
  44-U10 and 44-U13, so it does not meet the rule of this report. It does notice both mutants of these findings in all four gates. I recommend it
  instead of one more test per gate. Ten other gates report a file that git ignores: they get an explicit list or read the file by its name.
- `import_layering` on this repo with the rule "`_core` imports nothing above it" (`proto/layering.py`): 5 violations, which are 52-U4. 25 private names
  cross between cuda gates in 10 modules, which is 52-U1. It would hold both, but the skeptics call them nits; it is the owner's decision.
- All gates on their own source (`proto/self_decisions.py`): 47 of 250 are enabled here and 203 have no recorded decision. Of the 91 that take only a
  folder 79 report nothing. The 12 others report 72 hits: 33 of `stdlib_json_ban`, the 11 of 58-U38, 14 of cuda gates on the cuda modules of this
  package, and 14 single ones. Of the single ones only the 4 of `drifted_duplicate_literals` deserve a look, for example the same time limit in four
  `*_warn` modules. A decision per gate was put off in round 2026-11-07.
- Starting every `python -m py_ci_shared.<tool>` with an unknown flag: not run, two of them change the real machine (58-U1).
- `cuda_kernel_pointer_types` looks for the word `float32` in the whole module, comments included, and `loc_budget` counts lines, comments included:
  both docstrings say what they read.
- `ci_pin_version_skew` changes its answer when a version gets quotes, and `check_then_act_outside_lock` when a lock gets `: object`: artefacts of my
  rewrites.
- `loop_invariant_cast` reports a cast only when it is assigned, `cuda_tree_reduction_block` leaves out a call inside a call, `survivorship_scoring` reads
  the name of a variable: all three docstrings say so.
- Route pairs with `{x:path}` and 44-U23: the docstring excludes them.
- `unthrottled_hot_loop_log` with a valid marker: that sample does not parse on purpose.
- `tool_config_dead_entries` walks the folder when git fails: it logs a warning.
- `GIT_CONFIG_COUNT` with a value that is no number: git's own variable, and git refuses it too.

## Not covered

- The new defects (58-U7, 58-U17 and the 12 P3) have no second reader.
- mlframe was scanned only where a part says so. The argv check, the import forms and the environment numbers were not run on it. For `social` the
  httpx count covers two folders.
- `ci_install_covers_conftest` and `statement_columns_exist_in_ddl` are left out of the harness runs, because they are slow.
- The same-text test ran on 4 test files of the gates besides the canaries. The scanner plugins ran on 48 and 26 of the 115 files in
  `tests/code_audit/`.
- Marker contract: 4 gates not judged (58-U8).
- Annotations: 52 modules look at `ast.Assign` and not at `ast.AnnAssign`; I tried ten of them by hand (58-U7).
- Simulated, not real: a locked folder (patched `os.scandir`), Ctrl-C, a machine without psutil. POSIX was not run at all.
- The pandas judge ran with pandas 3.0.3 only. clang-tidy, nvcc and a GPU were not used.
- Real commits and pushes were made only in scratch repositories. For 57-U20 (the pre-push hook) I compared the configured stages with the patched
  hooks; I did not run a push with unstaged changes.
- 48-U3 was not reproduced with the canary of its gate. Whole-package mypy was not run again.
- Mutants of report 44 were run only where 58-U23, 58-U15, 58-U9 and 58-U28 name them.
