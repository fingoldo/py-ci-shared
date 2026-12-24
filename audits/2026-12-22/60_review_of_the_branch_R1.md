# R1: the shared core and the runners (`_core/*`, `_repo_symbol_scan`, `_text_ratchet`, `_gate_report`, `_gate_run`, `registry`, `meta_test_utils`, `repo_hygiene`)

Reviewed at ba2919a against 9c77ed4. All probes are in `audit_R/scratch/R1/`.

## R1-1 (P1, regression): five gates crash with `ReferenceError` as soon as the corpus does not fit the parse budget
`src/py_ci_shared/_core/source.py:426-430` with `src/py_ci_shared/_core/scan.py:49-68` and `src/py_ci_shared/_core/aliases.py:239-244`

- `parse_text` / `parse_source` clear the WHOLE cache when the cost passes the budget, the entry just parsed included. `LazyParsedFile.tree` reads through the cache on every access, so two reads of `parsed.tree` give two tree objects.
- Since 899443a `ImportAliases` holds only a weak reference to its tree. `ImportAliases.from_tree(parsed.tree, scoped=True)` on a lazy file therefore loses its tree at once and `_tree()` raises.
- Run: `PY_CI_SHARED_PARSE_CACHE_MB=1`, `chunks/finance_00` (16 files): `find_global_write_via_reexport_alias`, `find_hardcoded_seed_in_library`, `find_unsafe_deserialization`, `find_swallowed_exceptions`, `find_systemexit_in_library`
  -> `ReferenceError: the tree of these scoped aliases is gone: hold it for as long as its names are resolved`. The version before the branch gives the right result for the first three with the same budget.
  The same two (`swallowed_exceptions`, `unsafe_deserialization`) crash on `chunks/llm_bench_00` (64 files).

- **Disposition:** RESOLVED in 9382075. Fixed; the commit says how.

## R1-2 (P2, not a regression): gates give a wrong verdict when the corpus does not fit the parse budget
Same root cause: tables keyed by `id(node)` of the first tree do not fit the second tree.

- `chunks/finance_00`, budget 1 MB: `find_machine_specific_paths` 15 findings -> 2; `find_fail_open_handlers` 1 -> 0; `find_connections_without_liveness_kwargs` names `<module>` in place of `connect_to_db`.
- `chunks/llm_bench_00`: `find_fail_open_handlers` 6 -> 5 (loses `src/llm_bench/storage/postgres.py::_record_to_row.<locals>._maybe_json` line 462).
- `scan.py:49` says "the cost of a small budget is time, never a wrong answer".
- Realistic budget: `PY_CI_SHARED_PARSE_CACHE_MB=64` over `chunks/pyutilz_00` (4.2 MB of source, cost about 220 MB): `find_swallowed_exceptions` -> the same `ReferenceError`; with the default budget it passes. (evidence for R1-1)

- **Disposition:** RESOLVED in 9382075. Fixed; the commit says how.

## R1-3 (P2, not a regression): the gate cache replays PASSED after an edit in a tracked package named `venv` or `node_modules`
`src/py_ci_shared/_core/gate_cache.py:44-46` (`_SKIP_DIRS`) against `src/py_ci_shared/_core/corpus.py` (`_SOFT_EXCLUDE`)

- `iter_files` keeps TRACKED files below `build`, `dist`, `venv`, `node_modules`, `site-packages` ("it is a real package"), but the tree digest skips every directory named `venv`, `node_modules`.
- Run (`g1.py`): a git repository with `src/pkg/venv/m.py` committed, gate `machine_specific_paths` passes; then `P = "C:/Users/somebody/data/file.csv"` is written into `src/pkg/venv/m.py` ->
  `passed cached=True 'cached: nothing in the repository changed since it last passed'`; with `PY_CI_SHARED_NO_CACHE=1` the same tree gives `failed: 1 finding(s)`. The same for `node_modules`; `build` is right.
- Fix: digest the tracked files below the skipped names too (`git_listing(root)` already runs for the digest: take the names with a component in `_SKIP_DIRS`), or skip only what `_TrackedNames` skips.

- **Disposition:** RESOLVED in dbad6fc. Fixed; the commit says how.

## R1-4 (P3, not a regression): the tree digest reads every file whole into memory
`src/py_ci_shared/_core/gate_cache.py:117` with `source.read_bytes_cached`

- Run (`g2.py`): one ignored 200 MB file in the checkout -> peak 210 MB, 1.8 s for each process. A dataset larger than the free memory ends in `MemoryError`, which `run_gate` reports as an ERROR of every gate (NOT RUN: the machine is too small to try it).
- Fix: above `_BYTES_MAX_FILE` hash the file in blocks (`hashlib.sha256` over 1 MB reads) and do not go through `read_bytes_cached`.

- **Disposition:** RESOLVED in dbad6fc. Fixed; the commit says how.

## R1-5 (P2, not a regression): `append_only_log_shrink` configured with a pattern in `pyproject.toml` misses a deleted log
`src/py_ci_shared/_core/config.py:63,280-289,350-353` (`_PATH_LIST_KEYS`, `_wants_paths`, `resolve_kwargs`)

- `paths: Sequence[str]` of the gate are git pathspecs, but `resolve_kwargs` turns every argument NAMED `paths` into the files that exist today, whatever its annotation says.
- Run (`k2.py`): two commits, the second deletes `logs/b.jsonl` (2 rows). `paths = ["logs/*.jsonl"]` in `[tool.py_ci_shared.gates.append_only_log_shrink]` -> `passed`; the same value given from a test -> `AssertionError: logs/b.jsonl shrank from 2 to 0 rows`;
  without `paths` -> `failed`. `paths = ["*.jsonl"]`, a part of the gate's own default -> `configuration: '*.jsonl' matches no file`.
- New on the branch: `paths = ["old_logs"]` (no commit ever touched it) ends in `TypeError: sequence item 0: expected str instance, WindowsPath found (append_only_log_shrink.py:89)` in place of the message that CHANGELOG:47 promises.
- Fix: in `_wants_paths` an annotation that is written and does not name `Path` decides before the key's name (`str`, `Optional[str]`, `Sequence[str]` stay text); the gates that want the expansion say `Path` in their annotation.

- **Disposition:** RESOLVED in 7419482. Fixed; the commit says how.

## R1-6 (P2, not a regression): three gates crash on a folder argument set in `pyproject.toml` (`closed_audit_rounds`; two more in the addition below)
`src/py_ci_shared/_core/config.py:62,247-248` with `closed_audit_rounds.py:51-52`

- `closed_dir = "audits/closed"` -> `AttributeError: 'WindowsPath' object has no attribute 'rstrip'`, both versions: the suffix `_dir` makes a `Path` of an argument that is annotated `str`. A repository whose closed rounds are not in `audits/implemented/` has no working configuration.
- Fix: as in R1-5.

- **Disposition:** RESOLVED in 7419482. Fixed; the commit says how.

## R1-7 (P2, not a regression): a PASS reached on an edited file is remembered for the tree as it was at the start of the run
`src/py_ci_shared/_core/runner.py:190-199`, `src/py_ci_shared/_core/gate_cache.py:102-125,286-305`

- The tree digest is taken once, before the first gate, and every later gate records its PASSED under it. A file that is edited meanwhile (a run takes minutes, several sessions share a checkout) is judged in its new form and remembered in its old one.
  `lookup` guards the git state against exactly this ("a commit made meanwhile must not be recorded as the state that was judged"); nothing guards the files.
- Run (`g3.py`): `src/pkg/m.py` holds `P = "C:/Users/somebody/data/file.csv"`; gate 1 runs; the file is repaired; gate 2 (`machine_specific_paths`) passes; the committed text comes back (`git checkout`, `git stash`); next process:
  `machine_specific_paths passed cached=True` on the tree with the defect, `failed: 1 finding(s)` with `PY_CI_SHARED_NO_CACHE=1`.
- Fix: keep `_stat_signature(root)` next to the digest and let `record` compare it with a new one (no file is read for it); when it differs, record nothing and call `forget_tree_digests()`.

- **Disposition:** RESOLVED in dbad6fc. Fixed; the commit says how.

## R1-8 (P2, not a regression): one file that is nested too deeply takes `scan_python` and the whole code audit down, and nothing names the file
`src/py_ci_shared/_core/source.py:365-371` (`_parse_text`)

- Run (`dn.py`): a repository of two files, one of them `X = 1 + 1 + ...` with 3,000 terms (also: 1,500 chained calls, 3,000 `elif`) -> `RecursionError: maximum recursion depth exceeded during ast construction` out of `scan_python`, both versions. No gate built on it gives a verdict, and the message holds no path.
  300 nested brackets, a `SyntaxError`, are reported as `deep.py: unparsable` as they should be.
- Fix: catch `RecursionError` and `MemoryError` next to `ValueError` and raise `SourceParseError(path, "nested too deeply for the parser")`, as `code_audit`'s own parser wrapper does.

Proof of the fix for R1-1 and R1-2 (`fixtry.py`): with `scan.parse_source` wrapped so that the file read last stays available (one entry), all eight gates give their default results on `chunks/finance_00` with a budget of 1 MB.
`tests/test_memory_budget.py:69` (`assert parse_cache_size() == 0` after a parse that passes the budget) pins the present behaviour and has to say 1 then.

- **Disposition:** RESOLVED in 17de4c2. Fixed; the commit says how.

## R1-9 (P3, not a regression): scoped aliases do not follow `global torch; import torch` when the module says `torch = None` first
`src/py_ci_shared/_core/aliases.py:283-323` (`_scan_scope`, `_bindings_of`)

- Run (`gl.py`): `torch = None` / `def _lazy(): global torch; import torch` / `def load(p): _lazy(); return torch.load(p)` -> `find_unsafe_deserialization` reports nothing; without the line `torch = None` it reports line 6. Both versions.
  The import binds the MODULE scope there ("follow Python's scoping" says `from_tree`), but only the function's table gets it, and the module's `None` shadows it. `_names_rebound_elsewhere`, new on the branch, knows such names and is used by `value_of` only.
- Fix: when `_scan_scope` reads the module, add to its imports the imports of the functions that declare the name `global`; "an import beats a plain rebind" then holds as for `try: import x / except: x = None`.

- **Disposition:** RESOLVED in 60607ab. Fixed; the commit says how.

## R1-10 (P3, not a regression): a remembered PASS drops the note that says what was not checked
`src/py_ci_shared/_core/runner.py:190-199`, `src/py_ci_shared/_core/gate_cache.py:292-305`

- Run (`g4.py`): `ci_pin_version_skew` passes with the note `ci-pin-lags-release NOT checked: no known_releases were passed; pass the library's release tags to judge pin lag`. From the second run on the same tree the row says only `cached: nothing in the repository changed since it last passed`, note `''`.
  Whoever looks at any run but the first believes that the pin lag is judged. The same for "read N file(s); M accepted".
- Fix: store the notes beside the input states (`passed[key] = {"inputs": states, "note": "; ".join(notes)}`, the old layout reads as empty) and return them in the cached `GateResult`.

- **Disposition:** RESOLVED in dbad6fc. Fixed; the commit says how.

## R1-11 (P3, not a regression): `leaves` does not know `pytest.fail`, `pytest.xfail`, `self.fail` and an `if/else` that leaves on both sides
`src/py_ci_shared/_core/shared_helpers.py:29-30,234-239`

- Run (`lv.py`): `if sys.version_info < (3, 11): pytest.xfail("x")` followed by `import tomllib`, floor 3.9 -> `find_api_floor`: "'tomllib' module requires Python 3.11, above the floor 3.9; guard it". The same for `pytest.fail`, `self.fail`, `os._exit` and for `if a: return / else: raise X`;
  `pytest.skip`, `raise`, `return`, `sys.exit` are accepted. Before the branch every one of them was reported, so this is the rest of a repair.
- `env_flag_parsing` and `signal_zero_probe` ask the same helper.
- Fix: add `fail`, `xfail`, `_exit`, `abort` to `_LEAVING_CALLS`, and let a last statement `if ... else ...` leave when both of its blocks do.

- **Disposition:** RESOLVED in 18cdaf2. Fixed; the commit says how.

## R1-12 (P3, both versions) gate_cache.py:129 `_GIT_QUERIES`: a remembered PASS of `commit_metadata` survives `git branch -u`

- Sample: `[tool.py_ci_shared.gates.commit_metadata] forbidden_trailers = ["Co-Authored-By"]`; `main` is two commits ahead of
  `base`, the older of the two carries the trailer. Without an upstream the gate looks at `HEAD^!` only and passes. Then
  `git branch -u base` (the range is now `@{upstream}..HEAD`, two commits).
- Observed (`scratch/R1/g5.py`): `passed cached=True`, message `cached: nothing in the repository changed since it last passed`;
  with `PY_CI_SHARED_NO_CACHE=1`: `failed: 1 commit metadata problem(s)`. The version before the branch does the same.
- Why: the git state is made of `rev-parse`, `for-each-ref` with `refname objectname HEAD`, `ls-files --stage` and `worktree list`.
  The upstream of the branch lives in `.git/config`, which none of the four prints. `_default_range` asks `rev-parse @{upstream}`.
- Expected: the gate runs again, as after every other change of what git answers.
- Fix: add `%(upstream)` to the `for-each-ref` format.

- **Disposition:** RESOLVED in dbad6fc. Fixed; the commit says how.

## Addition to R1-6: the same crash in two more gates (both versions, `scratch/R1/k3.py`, `k4.py`)

`_wants_paths` turns every parameter whose name ends in `_dir`/`_path`/`_root` into a path, also when it is annotated `str`.
Of the 287 registered entries 14 parameters are affected (`wp.py`); the ones that break:

- `disposition_test_references`, `tests_dir: str`: `tests_dir = "tests"` (the default, written out) in pyproject gives
  `TypeError: unsupported operand type(s) for +: 'WindowsPath' and 'str' (disposition_test_references.py:117)`; the same value from a
  test reports the 2 missing tests of the sample.
- `ci_pin_version_skew`, `workflows_dir: str`: with an installed distribution whose metadata is older than the imported module (what the rule
  `ci-pin-installed-metadata-mismatch` is for) and one more finding: `TypeError: '<' not supported between instances of 'WindowsPath'
  and 'str' (ci_pin_version_skew.py:260)`; from a test it prints the 4 findings.
- `closed_audit_rounds`, `closed_dir: str`: as described above.
- No crash, but a machine path in the message: `version_consistency` (`files`), and `baseline_dir` of `git_child_env`, `guard_without_fixture`,
  `skip_as_pass`, `wallclock_test_waits` (`_text_ratchet.enforce_findings` says it never shows one).

Fix for all: the written annotation decides first; `str`, `Optional[str]`, `Sequence[str]`, `Iterable[str]` keep the text.

## R1-13 (P3) baseline.py:358 against meta_test_utils.py:589: a refresh writes the blank notes that `findings_ratchet` now refuses

- Sample (`scratch/R1/b1.py`): baseline `["a", "b"]`; `findings_ratchet(["a", "b"], path)` gives `([], [])`. `b` is fixed, the baseline is
  pruned with the package's own `Baseline(path).regenerate(["a"])`, then `findings_ratchet(["a"], path)`.
- Observed: `BaselineError: 1 entry with an empty note: 'a'; write why it is kept`. The same with `{"a": 1, "b": 1}`.
  Before the branch: `BaselineError: 1 entry still marked 'NEEDS-JUSTIFICATION'`, so red as well.
  `Baseline(path).save({"a": 1})` followed by `findings_ratchet(["a"], path)` was `([], [])` before the branch and raises now.
- Expected: `([], [])`. CHANGELOG:23 says that a list or `{key: count}` "holds no notes and stays valid" and that a refresh which only removes
  entries no longer turns the gate red after one fix. `test_a_shrinking_refresh_keeps_a_blank_note_blank` checks this only with `Baseline.enforce`,
  which accepts a blank note.
- Why: both writers put `"note": ""` where there was no note, and `findings_ratchet` tells "no note" and "blank note" apart by the presence of the key.
- Fix: `regenerate` and `save` leave the `note` key out when there is none, and `_entry` returns None for a dict entry without the key
  (it returns `""` today), so "no note" survives the round trip.

- **Disposition:** RESOLVED in 08062c0. Fixed; the commit says how.

## R1-14 (P3, both versions) corpus.py `_git`: a mistyped `PY_CI_SHARED_GIT_TIMEOUT_S` puts ignored files into the corpus of every gate, without a word

- Sample (`scratch/R1/t1.py`): a repository with `scratch/` in `.gitignore` and `scratch/old_copy.py` holding
  `P = "C:/Users/somebody/data/file.csv"`; `PY_CI_SHARED_GIT_TIMEOUT_S=60s` (also `2m`, `0`).
- Observed: `iter_files` lists `scratch/old_copy.py` too and `machine_specific_paths` fails on it. With `60` or without the variable: one file, passed.
  No log line and no message names the variable.
- Expected: README:547 "Here a value that is no number is an error"; the docstring of `git_listing` "falling back to the walk would silently widen the
  corpus to ignored build output and submodules (K-4)".
- Why: `run_git` raises `GitError` for the bad value; `_git` answers every `GitError` that is not a timeout with None, "git is missing", and
  `git_listing` then returns None, "walk the folder".
- Fix: `_git` returns None only when git could not be started (`exc.__cause__` is an `OSError`) and raises `CorpusError` for the rest.

- **Disposition:** RESOLVED in 4595ac4. Fixed; the commit says how.

## R1-15 (P3, both versions) gate_cache.py `_stat_entries`: the digest of the gate cache walks through Windows junctions

- The comment says that linked directories are not entered; the test is `DirEntry.is_symlink()`, which is False for a junction.
- Observed (`scratch/R1/j2.py`, Python 3.11.5), everything below ignored by git, the corpus of the gate has 2 files:
  `src/loop` is a junction to `src`: 66 files read in place of 4 (the folder 32 times); `data` is a junction to a folder with 20 MB outside the repository:
  24 files, 20,971,644 bytes read into memory in place of 124. The same two as symlinks (`mklink /D`): 4 files, 124 bytes, and the PASS is replayed.
- Impact: `run-all` in a checkout with its data behind a junction reads all of that data before the first gate (with R1-4: each file whole into memory),
  and any change in the data forgets every PASS.
- Fix: do not enter a junction below which git lists nothing (`entry.is_junction()` from 3.12, before that
  `entry.stat(follow_symlinks=False).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT`). Size and time in place of the content for files that git
  ignores would cure R1-4 as well.

- **Disposition:** RESOLVED in dbad6fc. Fixed; the commit says how.

## R1-16 (P2, both versions) gate_cache.py `key_for`/`_SKIP_DIRS`: a gate that an argument points into a folder the digest skips replays PASSED after an edit there

- `hook_hygiene` with `hooks_dir = ".git/hooks"` (git's own hook folder unless `core.hooksPath` says otherwise; the gate's message says "Point it at the
  directory `core.hooksPath` names"), `scratch/R1/g7.py`: the hook is honest, passed; the hook becomes
  `[ -f tool/check.sh ] && sh tool/check.sh` / `git add -A`: `passed cached=True`; with `PY_CI_SHARED_NO_CACHE=1`: `failed: 2 hook hygiene problem(s)`.
  With `.githooks` the edit is seen.
- `phantom_markdown_links` with `md_files = ["README.md", ".claude/commands/*.md"]` (`g9.py`): a tracked command file gets a dead link:
  `passed cached=True`; without the cache `failed: Dead markdown-link target(s): .claude/commands/review.md:1`.
- Why: `_SKIP_DIRS` keeps `.git`, `.claude`, `.venv`, `venv`, `node_modules` ... out of the digest. `key_for` refuses to remember a gate whose argument lies
  outside the repository (`_outside`), but not one whose argument lies in a skipped folder.
- Fix: treat a path argument with a component in `_SKIP_DIRS` like one outside the repository, or add the content of those files to the key.

- **Disposition:** RESOLVED in dbad6fc. Fixed; the commit says how.

## Addition to R1-8, severity now P2: the same file ends the whole code audit

- `scratch/R1/d4.py deep` (a package with `T = 1 + 1 + ...` of 3,000 terms beside a file with three findings), `python -m py_ci_shared.code_audit src`:
  `RecursionError` out of `_unparsable_findings` (`code_audit/registry.py:815`, `check_parses(path)`), a traceback and no report at all; both versions.
  With a syntax error in the same file: three findings and one `unparsable` row.
- `code_audit/_base.py:314-319` handles exactly this ("handled like an unparseable file instead of killing the whole run"), but the check in the
  parent process goes through `_core.source.check_parses`, which raises the bare error.
- In `run-all` the damage stays within the gate: `ERROR machine_specific_paths RecursionError: ... (at ...\ast.py:50)`, its finding in another file is lost,
  no file is named (`d3.py`).
- The fix in `_parse_text` (raise `SourceParseError(path, "nested too deeply for the parser")`) cures both places.

## Addition to R1-12: the same through `.git/info/attributes` (both versions, `scratch/R1/g10.py`)

`committed_line_endings`, `notes.txt` committed with mixed line ends, `.git/info/attributes` holding `*.txt -text`: passed. The file is removed:
`passed cached=True`; without the cache `failed: 1 committed file(s) with wrong line endings`. Fix for both: add `%(upstream)` to the refs query, and the digest of
`git config --list -z` and of the file `git rev-parse --git-path info/attributes` names to the git state.

## Fix of R1-1 and R1-2

When the budget is passed, `parse_source` and `parse_text` put the entry just parsed back into `_CACHE`/`_COST`/`_FAST` (`_TEXT_TREES`) after `clear_parse_cache()`: the
last file read stays, so `parsed.tree` gives the same tree again for as long as a gate works on that file. `fixtry.py` did this on finance_00 with 1 MB: all eight
affected gates give the results of the default budget. `clear_parse_cache` and `LazyParsedFile` both say that a small budget never costs correctness.
Test to add: the gates of R1-1 and R1-2 with `PY_CI_SHARED_PARSE_CACHE_MB=1` against the default.

## Held (attacked, no defect)

- Aliases: flat tables old = new over 400 files; scoped ones differ only for comprehension variables (intended); 25 hand cases; no finder mixes trees on llm_bench_00.
- All 171 finders, old against new over llm_bench_00: the same 91 findings.
- Scopes: `qualified_functions` equals the compiler's `co_qualname` for 879 files and 11,199 functions; every node lies in exactly one scope (`sc.py`).
- `unparse.py`: the branch for 3.9/3.10, forced on 3.11, writes what `ast.unparse` writes for 46 statements and 479 files (`u1.py`).
- Code audit with a 1 MB parse budget on finance_00: the same 189 findings, no failed scanner (41.4 s against 12.5 s, `ab.py`).
- Cache key: sets are sorted; no cached answer of git or the clock bypasses `note_input` (`ni.py`); index, refs, clock, network, variables are noted.
- Odd input files (BOM, CR, form feed, U+2028, UTF-16, NUL, Python 2, 3.12 syntax ...), names Windows reserves, markers (35 texts), `value_of` (48 forms).
- `rewrite.py`, `scratch.py`, `file_lock.py` on Windows; corpus listing with junctions and unreadable folders; Python 3.14.
- `run-all` keeps an exception to the gate that raised it.

## Not reached

- Read, not probed: `registry.py`, `gate_contract.py`, `open_audit.py`, `memory.py`, the workflow patterns of `repo_hygiene.py`.
- Tests not read: test_core_rewrite, test_core_cache_files, test_core_corpus_unreadable, test_core_scopes, test_core_source, test_env_values,
  test_shared_helpers_in_core, test_repo_symbol_scan, test_meta_test_utils; test_baseline_semantics_42 only in the part the branch added.
- POSIX behaviour (no such machine): `scratch.remove_tree.on_error` calls `os.chmod`, which follows a symlink; the mode of files that `atomic_write_text` replaces.
- Python 3.9, 3.10, 3.12, 3.13 are not installed here.

## Side effect of this review outside its folder

`PY_CI_SHARED_NO_CACHE=1` covers the gate cache only. Runs of finders and of the code audit left entries in the tool's own caches of this user:
`~/.cache/pyutilz-code-audit` (3 result files between 04:35 and 04:37, `file-digests.json` rewritten at 04:36, probably one result of 03:57) and
`~/.cache/py_ci_shared/vermin` (up to 125 files since 03:37; other sessions may have written some). They are keyed by content, so they replay nothing wrong, and the
tool drops them after 30 days. Not deleted by me. Later runs had the home folder redirected.
