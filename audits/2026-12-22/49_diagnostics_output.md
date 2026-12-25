# 49 diagnostics_output: round 2026-12-22 (U)

Commit audited: 9c77ed4 (v1.23.27). Scope: what the gates and the CLI say (messages, exit codes, plurals, counts, cp1251 output), and the suppression marker of each gate added since 48e49b1 (tested on the reported line, the line above, an empty reason, and a bare marker without a colon).

Method: read the new gate modules (`git diff --name-status 48e49b1..HEAD -- src`), ran real gates on scratch fixtures under `D:/Temp/AppData/Local/Temp/claude/s/082196310064/scratchpad/audit_U/49/` (`probe/`, `probe2/`, `cu/`, `repo/`), and ran the CLI (`py-ci-shared --help`, `list`, `tool --help`, `run`, `run-all`, `new-gate --help`, `version`) with `PYTHONIOENCODING=cp1251` for the encoding check. Earlier round-1 dispositions in `audits/TRACKER.md` (49-T1..T11, 49-F1..F12, 49-R1..R11, 49-S12/S13) were not re-raised.

Marker results (run, not only read):
- `unpruned_tree_walk` (`# tree-walk-ok:`), `thread_lifecycle` (`# thread-ok:`), `deprecated_docstring_without_warn` (`# deprecated-ok:`), `sql_where_mixed_and_or` (`# sql-precedence-ok:`), `workflow_installs_pinned` (`# unpinned-ok:`) on the reported line: suppress. Marker on the line above (`tree-walk-ok`, `thread-ok`): suppresses.
- Empty reason (`# thread-ok:`, `# tree-walk-ok:`): still a finding, and the message adds "needs a reason after it". Correct.
- `cuda_device_idioms` (`# device-ok: <reason>` on the call): suppresses; bare `# device-ok:` still a finding (see U4).
- `ktc_sweep_tolerances` (`# ktc-ok:`): read, not run (the code path matches its docstring).
- `cuda_warp_intrinsics`, `cuda_kernel_fp_types`, `cuda_atomic_determinism`, `route_literal_after_catchall`, `required_call_kwargs`, `global_write_via_reexport_alias`: read, not run.

## 49-U1 (P3) `run <name>` says "is not enabled" for a name that is not a registered gate at all
- **Evidence:** `_core/config.py:116` builds `gate {name!r} is not enabled in [tool.py_ci_shared] of pyproject.toml (enabled: {enabled}).{hint}`; the `hint` is only set when `difflib` finds a close match (line 107), so an unregistered name with no close match gets no hint. Actual run in a scratch repo with `enable = ["thread_lifecycle", "unpruned_tree_walk", "deprecated_docstring_without_warn"]`:
  `py-ci-shared run nosuchgate` prints `py-ci-shared: gate 'nosuchgate' is not enabled in [tool.py_ci_shared] of pyproject.toml (enabled: thread_lifecycle, unpruned_tree_walk, deprecated_docstring_without_warn).` and exits 2. The same text is printed for a registered but disabled gate, which does get the "Add ... to enable" hint.
- **Impact:** a developer who typos a gate name, or names one that was removed, is told to enable a name that does not exist. Adding it to `enable = [...]` then fails with a different error. No exit-code problem; the wording is wrong.
- **Proposed fix:** when `registry.by_name` raises KeyError and there is no close match, say the name is not a registered gate and point at `py-ci-shared list`. Behaviour change: the text of a config error for unknown names only. No green consumer can turn red.
- **Verdict (skeptic):** PARTLY, P3. The message is true but incomplete: it never says that the name is not registered. It does NOT tell the user to enable it (the `Add ... to enable` text is printed only for registered gates), so that part of the impact is wrong. A typo of a registered gate that is not enabled also gets no suggestion: `run import_cycle` prints no hint although `import_cycles` exists. Fix note: In the KeyError branch reuse the registry wording (unknown module; `py-ci-shared list` shows every registered one), and look for close matches in all registry gate names, not only the enabled ones. Keep `enabled: <names>` (pinned by tests/test_cli.py::test_k12...) and `Did you mean "naive_utcnow"?` (pinned by tests/test_message_wording.py:42; prefer an enabled match first). Exit code stays 2, no consumer verdict changes.
- **Disposition:** RESOLVED in dee5c52. A name that no gate has gets a message of its own, with the closest name when there is one. The exit code stays 2.

## 49-U2 (P3) The FAIL text of `thread_lifecycle` and `unpruned_tree_walk` does not name the suppression marker that their docstrings document
- **Evidence:** actual output of `py-ci-shared run thread_lifecycle unpruned_tree_walk` on a fixture:
  `src/pkg/threads.py:5: [thread-lifecycle] non-daemon ... it keeps the interpreter alive at exit`
  `src/pkg/walk.py:6: [unpruned-tree-walk] ... filter those parts out or use iter_files_pruned`
  The docstrings say "Accepted deliberately with `# thread-ok: <reason>`" (`thread_lifecycle.py:15`) and "`# tree-walk-ok: <reason>`" (`unpruned_tree_walk.py:12`). The sibling gates (`required_call_kwargs.py:104`, `route_literal_after_catchall.py:137`, `deprecated_docstring_without_warn.py:114`, `sql_where_mixed_and_or.py:213`) on the empty-reason path put the marker in the message.
- **Impact:** a developer who gets a finding has no pointer on the line to the opt-out, so they either rewrite a correct line or search the source for the marker name. Only the empty-reason case is named.
- **Proposed fix:** append `; or mark `# thread-ok: <reason>`` (and `tree-walk-ok`) to the message, as the sibling gates do. Behaviour change: message text only.
- **Verdict (skeptic):** PARTLY, P3. thread_lifecycle and unpruned_tree_walk behave exactly like most of their siblings: the marker is named only when it is present with an empty reason. The gap is a family pattern of at least five new gates (add required_call_kwargs, route_literal_after_catchall, sql_where_mixed_and_or, global_write_via_reexport_alias), not a deviation of these two. The marker is documented in each module docstring. Fix note: Fix all of these gates in one pass, with the deprecated_docstring_without_warn wording. Print the opt-out part only when no empty marker is present, otherwise the line says both `or mark ...` and `the marker needs a reason`. Existing tests only check that "needs a reason" is in the message, so they stay green. Text only.
- **Disposition:** RESOLVED in b88fbc5. Every gate with a marker names it in its FAIL text; tests/test_marker_contract.py asks all of them.

## 49-U3 (P3) A bare `# device-ok:` marker is rejected without the reason hint that its sibling gates print
- **Evidence:** `cuda_device_idioms.py:111-118` (`_marked` requires `device-ok:` followed by a non-space, non-`#` character) and the message at `cuda_device_idioms.py:53`. Fixture `cu/pkg/dev.py`, line 15: `cp.cuda.Device(2).use()  # device-ok:`. Actual output:
  `dev.py:13: [cuda-literal-device-id] Device(<literal device>): take the device from the launch (launch_device_id()) rather than a literal, or mark `# device-ok: <reason>``
  Line 13 is the same call with a reason and is correctly not reported, so the empty-marker finding is the only signal. The message does not say the marker was present but empty. Compare `thread_lifecycle.py:153` and `required_call_kwargs.py:104`, which append "the marker needs a reason after it" in that case.
- **Impact:** a developer who wrote `# device-ok:` and kept the colon is told to add a marker they already have.
- **Proposed fix:** detect an empty `device-ok:` on the line and add the same "needs a reason after it" suffix, as the other marker gates do. Behaviour change: message only.
- **Verdict (skeptic):** PARTLY, P3. The core holds, for all three markers of the gate (device-ok, power-ok, sort-ok). The evidence is wrong: the bare marker is on line 13, not 15, and line 13 is NOT "the same call with a reason, correctly not reported"; the call with a reason is line 9. The current message already shows the needed form, `# device-ok: <reason>`, so the harm is very small. Fix note: Make the marker check three-state (absent / empty / with reason) and append `; the # <word>-ok marker needs a reason after it` for all three rules. Text only; no verdict changes.
- **Disposition:** RESOLVED in b88fbc5. A bare marker gets the hint that it needs a reason, in every gate that has a marker.

## 49-U4 (P3) `py-ci-shared run-all` with nothing enabled exits 2 with a message that does not say what to set
- **Evidence:** scratch `pyproject.toml` with `[tool.py_ci_shared]` and `enable = []`. Actual output: `py-ci-shared: no gates enabled in [tool.py_ci_shared]` and exit code 2.
- **Impact:** the message names the table but not the key (`enable = [...]`) or the way to list the gates (`py-ci-shared list`). The exit code is a deliberate error (2), so the verdict is right; only the text is thin.
- **Proposed fix:** add `: set enable = [...] (see py-ci-shared list)`. Behaviour change: message only.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Name both ways to enable a gate: `enable = ["name"]` and a `[tool.py_ci_shared.gates.<name>]` table (a repo can use only the second, as this repo does for version_consistency), and point at `py-ci-shared list`. Exit code stays 2. Very low value.
- **Disposition:** RESOLVED in dee5c52. The message names both ways to enable a gate.

## 49-U5 (P3) The not-enabled message lists every enabled gate on one line with no count
- **Evidence:** `_core/config.py:94-116`. `enabled = ", ".join(enabled_names)` has no cap and no count. With the repo's own `[tool.py_ci_shared]` table, `py-ci-shared run unpruned_tree_walk` printed a single line of about 70 names (`... repository ... (enabled: version_consistency, pytest_markers, ..., repo_hygiene). Add "unpruned_tree_walk" to enable = [...]`). The list is complete, so this is not a truncation, but a consumer with 150 enabled gates gets a very long single line.
- **Impact:** hard to read in a CI log. No wrong verdict.
- **Proposed fix:** print the count (`enabled: N gates, see py-ci-shared list`) or wrap the names. Behaviour change: message only.
- **Verdict (skeptic):** REFUTED, P3. The message is long in a repo with many gates (60 names here), by a documented decision. The only cosmetic point left is that the useful hint comes after the list. Fix note: The first proposed fix (`enabled: N gates, see py-ci-shared list`) breaks the K-12 test, and it points at the wrong command: `py-ci-shared list` prints every registered module, not the enabled ones. If anything is changed, move the hint before the list and keep the names.
- **Disposition:** REFUTED. The list is a documented decision (K-12) and has a test. Nothing changed.

## Checked and clean
- cp1251 console (`PYTHONIOENCODING=cp1251`): a path with `中` is printed as `src/pkg/\u4e2d/t.py:5` by `run` and by `run-all`; no traceback; exit codes unchanged (FAILED exit 1, config error exit 2).
- Exit codes: `run` with a missing argument exits 2 with usage; `run nosuchgate` exits 2; a FAIL row exits 1 with `-> FAILED (exit 1)` in the summary; cached PASS is counted as `(1 cached)`; `version` prints `1.23.27`.
- Plurals: `N passed, N failed, N skipped, N error` and `(N cached)` are correct for 0 and 1. The `finding(s)` hedge is used throughout and is not a count error.
- `py-ci-shared list`: 250 gate rows and 300 lines in total; the count is consistent with the registry.

## Considered and not raised
- The `tool --help` output lists `args` with no description. Cosmetic; not raised.
- `cuda_atomic_determinism` says the marker is "anywhere in the kernel text". That is the documented scope (one reason per kernel source), so the reported line does not need the marker.
- The round-1 items 49-T5 (count of files on pass, OPEN) and 49-T6 (`timezone_honest` tuple repr, OPEN) were not re-raised; they are already in the tracker.

## Not covered
- Read, not run: the marker paths of `ktc_sweep_tolerances`, `cuda_warp_intrinsics`, `cuda_kernel_fp_types`, `cuda_atomic_determinism`, `cuda_wide_load_alignment` (`// align-ok:` is in the docstring and not in any message), `route_literal_after_catchall`, `required_call_kwargs`, `global_write_via_reexport_alias`.
- Not run: the `refresh` output of the new gates that use a baseline; the `tool <module>` command for the new CLI modules; `py-ci-shared run-all` on a repo that enables all ~250 gates (out of budget for one-minute scripts).
- Not run on a real CUDA kernel tree; the CUDA gates were checked only on the Python-side fixture above.
- The `-X utf8`-less stdout path was tested only through `PYTHONIOENCODING=cp1251`, not with the real cp1251 Windows console.

## Defects the skeptic found while verifying

## 49-U6 (P2) A `# <marker>` with a reason on one statement also suppresses a finding on the next line
- **Evidence:** src/py_ci_shared/thread_lifecycle.py `_marker_reason` (loop over `(line, line - 1)`); same helper in unpruned_tree_walk.py, sql_where_mixed_and_or.py, route_literal_after_catchall.py:88, global_write_via_reexport_alias.py:98. Fixture: line 5 `threading.Thread(target=f).start()  # thread-ok: f ends within one second`, line 6 `threading.Thread(target=g).start()`. find_thread_lifecycle returned []: the unreviewed thread on line 6 is hidden by the trailing marker of line 5. sql_where_mixed_and_or does the same: a query on line 2 was not reported because line 1 carried its own `# sql-precedence-ok: ...`, while the same query after an unmarked line was reported. The docstrings say "or the line above", so an alternative reading is that this is literal documented behaviour; but the tracker rows of 41-F1 and 41-F8 describe the marker above as a COMMENT line above. Fix: accept the line above only when it is a comment-only line. BEHAVIOUR CHANGE: a green consumer can turn red. I ran only the thread and sql gates; the others were read.
- **Disposition:** RESOLVED in b88fbc5. A marker behind code belongs to that statement; only a comment line of its own reaches the next one.

## 49-U7 (P3) The marker is matched as a bare substring, so a comment that denies it still suppresses the finding
- **Evidence:** src/py_ci_shared/_gate_report.py:114-122 (`marker in comment`) together with a MARKER without a colon (thread_lifecycle.py:39, unpruned_tree_walk.py:37, sql_where_mixed_and_or.py:39 and most other line_has_marker callers). find_thread_lifecycle returned [] for `threading.Thread(target=print).start()  # TODO: this is not thread-ok, join it` and for `...  # thread-okay?`. find_sql_where_mixed_and_or skipped a line ending in `# FIXME not sql-precedence-ok yet`. The text after the marker is taken as the reason. The docstrings document `# thread-ok: <reason>`, with a colon. 33-F32 and 42-F3 fixed only markers inside string literals. Fix: require the marker as a whole word followed by `:`. BEHAVIOUR CHANGE for consumers who wrote the marker without a colon.
- **Disposition:** RESOLVED in b88fbc5. The marker must open the comment, so a comment that speaks about it is no opt-out.

## 49-U8 (P3) cuda_device_idioms misses a literal device id passed by keyword
- **Evidence:** src/py_ci_shared/cuda_device_idioms.py `_device_id_hit` (looks only at call.args[0]). In one file, `cp.cuda.Device(0)` is reported, while `cp.cuda.Device(device=0)`, `cp.cuda.runtime.getDeviceProperties(device=0)` and `gpu_capability_summary(device_id=0)` are not. `device` is the documented parameter name of cupy.cuda.Device. The module docstring says "with an integer literal as the device" and does not exclude keywords; the power rule of the same gate handles the keyword form explicitly. BEHAVIOUR CHANGE if fixed (the gate is hard).
- **Disposition:** RESOLVED in 8b43614. The device is read by keyword and through a name as well.
