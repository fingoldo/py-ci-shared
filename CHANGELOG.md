# Changelog

Milestones only; the commit log has the detail. Versions are the release tags (`vX.Y.Z`).

## 1.23.34

- New gate `missing_input_stops`: a branch that answers a missing or unreadable file with nothing (`if not path.exists(): return []`) raises instead, or says `# absent-ok: <reason>`.
- New gate `provenance_default_is_empty`: `row.get("study_type", "cohort")` and its other forms, for the fields that a project names. Only a word that says that nothing is known may be a default.
- New gate `waiting_queues`: one table of the lists that wait for a person, each with who reads it, what closes an entry and the longest wait; an unlisted or overdue list fails and the message says what to do.
- New gate `measured_choices`: a switch or a constant that stands as it does because of one measurement is declared with the day, the command, the result and the condition for a new one. An old entry, a mechanism that waits too long for its first measurement, and a switch without an entry are findings.
- New gate `text_patterns`: a pattern that takes a count as bare digits reads 386 in "1,386 patients", and a list such as `pain|ache` finds "ache" in "trachea". The second rule asks the project's own texts for a word that would be taken by mistake, and names it.
- New gate `python_gates_adopted`: every module of this package, and every scanner of `code_audit`, is run by a Python repository or declined with a reason. A reason can name the files or imports that end it.
- New gate `table_pair_agreement`: two tables that answer one question give one answer for every key they share. The pairs are declared; a difference needs a reason, and a reason that is no longer needed is reported.
- The gates remember what each unchanged file gave them, in `~/.cache/py_ci_shared/visits.sqlite`, so a second run reads only what changed. The file has a size limit, and `PY_CI_SHARED_NO_CACHE=1` turns it off. The findings are the same with and without it.
- The gates and the scanners of the code audit are faster. They list the folders once, read each file once, and no longer ask the disk about each file again.
- The gates over Dart, SQL, Markdown, YAML and shell files are remembered too, and hold one text at a time.
- The secret scan of the git index passes over blobs that it has already found clean.
- `SharedPass.share_out` puts the checks that read the same folders into one part, so the parts of a split run parse fewer files twice.
- `stub_signature_parity` keeps short outlines instead of parsing the called modules again, and `possibly_dead_import` opens only the files that spell a name it asks about.
- `meta_memory_budget.disk_budget_fixture(root)`: a meta-test fails when one line of code asks the disk about more than 100 files one by one, and the message names the line. For the gates that a repository writes itself.
- **Behaviour change**: the gates that a repository writes itself have to keep the rules of this package. The pytest plugin finds them by itself (a module that uses a `SharedPass`, imports a gate, or stands in `test_meta`) and adds an item `gate_rules`: no `ast.walk` or `ast.parse` of their own, no `scan_python`, no loop that opens every file it lists, and for each scan a test that hands it a violation. A `gate-rule-ok` that excuses nothing is an error. The budgets for memory, parsing and disk hold there too. What to do: run `py_ci_shared.gate_rules.find_gate_rule_breaks("tests/test_meta")`, mend what it names, and write `# gate-rule-ok: <reason>` where a place has to stay.
- **Behaviour change**: a `SharedPass` refuses to run under pytest without the plugin of this package, and `gate_rules` names a setting, hook or workflow that switches it off. What to do: take `-p no:py_ci_shared` away; with `PYTEST_DISABLE_PLUGIN_AUTOLOAD` add `-p py_ci_shared.pytest_plugin`.
- On Python 3.12 and later a test fails when a gate of the repository calls one of its own functions again with the same arguments and that takes more than 8% of the time and 0.25 s. The message names the function; `# repeats-ok: <reason>` at its head excuses it.
- `meta_memory_budget.remembered_checks_fixture()`: a test fails when a check of its shared pass sees every file again in every run, and the message says which check and why.
- A TOML or YAML text is parsed once for all gates of a pass, and not again in the next run.
- Ten more gates take `allow_unparsed`, and `gate_population_canary` takes `min_files`.
- `assert_ci_install_covers_entry_imports` follows each import once for all jobs: 27.7 million function calls went down to 6.9 million on a repository of 10,000 files.
- A shared pass asks git for the files of a repository once, whatever number of folders its gates read.
- `assert_no_stale_todos` dates four files at a time.
- After an edit of one file `assert_repo_effects_are_asserted` reads that file again and no longer all helper modules of the tests.
- `near_duplicate_function_body` compares the functions of a large repository in about 60% of the time where numpy is installed.
- The gates of a shared pass that judge what a CI job installs read the workflows once together.
- Fixed: a gate that asked a per-file scan for its files got an empty list and reported "0 files read". The list now raises, and the note counts the parsed files.
- Fixed: an audit scanner missed a word that a string spells with an escape.
- Fixed: `redundant_test_fit_calls` reported a handle of a `SharedPass` that two tests call, though the answer is kept.
- Fixed: the two `getattr` scanners did not know an attribute that is put into `x.__dict__` or `vars(x)`.
- `assert_ci_install_covers_entry_imports` called by itself remembers the files too (108 s on a repository of 10,000 files before).
- Fixed: the answer of a gate in a shared pass could depend on the order of the gates.
- Fixed: `effect_flag_outside_its_effect` no longer flags a guard that only prepares the object the next record names; a parquet write skipped for empty rows is still found.
- New: `duplicate_credential_regex` accepts a reviewed `# audit-exempt: duplicate_credential_regex -- <reason>` marker on the line of a regex that sorts words and scrubs no secret.

## 1.23.33

- The code audit and the gates of a `SharedPass` take less processor time: the scanners look only at the nodes they judge. The findings are the same.
- The gates that read files from the git index (line endings, secret shapes) hold one batch of files at a time: 280 MB went down to 49 MB on a repository of 128 MB.
- `git_child_env` is about twenty times faster on a large test tree.
- The gates that follow imports free the import graph and the syntax trees behind it as soon as they end.

## 1.23.32

- New `SharedPass`: the gates of a test folder run over one walk of the files, so each file is parsed once and no tree is kept. See the README.

- `drifted_duplicate_functions` compares large groups of namesakes several times faster (386 s to 52 s on 3,500 modules).

- The code audit parses each file once for all its scanners, whatever the size of the repository, and holds a few files at a time. The findings are the same.
- `SharedPass` under `pytest -n N --dist loadgroup` is cut into N parts, one for each worker. Before, every worker ran all of the gates. Call the new `share_out` at the start of `pytest_collection_modifyitems` and `keep_selected` at its end (README).
- A shared pass reads the next files in a thread while it checks the current one, so a cold disk no longer stops it. `wallclock_test_waits` no longer reads the whole tree before the pass.
- `SharedPass.keep_selected` finds the checks that a test uses through helper functions of its module. Before, each such check walked the whole tree by itself; one that still does is logged.
- A dozen gates that each walked every function by themselves now share one walk. The findings are the same.
- `meta_memory_budget.parse_budget_fixture(limit)`: a test that parses more files than that outside the shared pass fails. It counts real parses, so a gate that parses inside the library is seen too.
- `function_complexity`, `complexity_ratchet`, `caller_frame_mutation`, `env_write_restore` and `api_floor` have a per-file form, so a shared pass runs them without parsing again.
- The code audit and every other gate of a `SharedPass` read the same parse of a file. Before, the audit and the gates without a per-file form walked the tree once more.
- `ci_install_covers_entry_imports` is about five times faster on a large repository, takes the files from a shared pass, and knows that a conftest with `pytest.importorskip("x")` skips its whole folder.
- `skip_as_pass` and `guard_without_fixture` open only the tooling folders instead of every file of the repository, and `repo_hygiene` no longer keeps all text files in memory.
- A `SharedPass` that is split over pytest-xdist workers counts the scanners of the code audit, so that its worker does not run on after the others.
- A `SharedPass` warns when a later hook puts tests of one part into another xdist group, because a second worker then runs the whole part again.
- `gate_canaries` parses only the files that name a canary.
- A `SharedPass` needs far less memory: what the checks collect is kept packed, and they share one list of files. The meta-tests of a repository with 4,000 modules went from 2.8 GB to 1.2 GB over all workers.
- `checked_per_file(..., weight=N)` says how many ordinary checks a heavy gate takes the time of, so the parts of a pass that is split over workers end at about the same time.
- Gates that read comments are faster on Python 3.11 and older, where the tokenizer is written in Python.
- The guard for pytest-randomly no longer imports torch and cupy at the end of a test that put a stand-in of one of them into `sys.modules`.
- `greenlet` is now a dependency: it keeps the gates and the audit scanners in step over the files.

- The code audit no longer reports a loop that blocks on `queue.get()` as a retry loop, an `Args:` section followed by prose as incomplete, or a test that calls a `SharedPass` handle as one without a check.

- `import_cycles.import_graph_check(src_root, package, finish)`: the load-time import graph as a per-file check, so a shared pass parses each module once.

- `git_child_env` and `wallclock_test_waits` take `allow_unparsed`; `verbose_gated_except` also reads `except*` handlers.

- **New gate `eager_log_format`**: a logger.debug or logger.info call formats its message before the level is checked. Moved from mlframe.

- **New gate `module_level_logging_disable`**: a test module calls logging.disable at import time and never restores it. Moved from mlframe.

- **New gate `numba_config_env_mutation`**: a test sets NUMBA_DISABLE_CUDA or NUMBA_DISABLE_JIT in its own process, which numba caches for good. Moved from mlframe.

- **New gate `array_copy_for_size`**: An array converted with np.asarray only to read its size is copied for nothing. Moved from mlframe.

- `module_cache_thread_safety` takes `rules`; `global_write_via_reexport_alias` takes `flag_unbound` and `accept_lines` and has a per-file form.

- **New gate `verbose_gated_except`**: a broad `except Exception:` that swallows the error silently or logs it only under `verbose`. Moved from mlframe.

- **New gate `module_dict_locking`**: a module-level dict mutated without a lock, in its own module or from another one. Moved from mlframe.

- `nested_numba_parallel_guard`: new `joblib_any_backend`, `fan_out_calls`, `prefer_own_module` and `argument_callees` options; a function first reached through a long call chain is expanded again when a shorter one reaches it.
- `fit_at_test_module_import` takes `name_calls` and `follow_helpers`, and no longer judges the body of a `__main__` guard.

- `estimator_mixin_order` takes `transitive` for a base that reaches `BaseEstimator` through project classes.

- `readonly_to_numpy_mutation` follows an uncopied view into a closure; `nested_numba_parallel_guard` takes `allow`; it, `njit_unsupported_calls`, `fit_at_test_module_import` and `estimator_mixin_order` have a per-file form.

- pytest-randomly no longer loads torch and cupy (1.1 GB, several seconds) into a test run that uses neither: a library's seeder loads once that library is in use.

- Corpus drift no longer errors on a repo without Dart sources or guard scripts, and does not run the history gate on one-commit clones.

- The parse cache holds 512 MiB by default instead of half of the memory up to 8 GiB; `PY_CI_SHARED_PARSE_CACHE_MB` raises it.

- A shared pass parses each file once for all its gates (`FileCheck`: check one file, then sum up).

- New gate `meta_tests_parse_once` and fixture `meta_memory_budget`: a meta-test parses through the shared pass and stays within its memory budget.

## 1.23.31

- New gate `sensitive_reexports`: flags a relative import of a name that the target module got by importing a sensitive library, which other gates cannot resolve.

- New gate `option_effects`: every optional parameter of a listed function changes the answer, raises or is warned about.

- `vacuous_assertions` also flags `or True`, `len(x) >= 0` and an `or x is not None` tail whose other operands are all about `x`.

- `env_flag_parsing` also judges a read whose variable name is not a literal when the value is compared with 1, true or yes.

- `ci_workflow_gate` sees the steps of a `steps:` list whose items are at the indentation of the key; `continue-on-error` there passed unreviewed.

- `uncached_constant_cost_probe` flags `cpuinfo.get_cpu_info`.

- `check_then_act_outside_lock` accepts a write that tests the key again in its own lock block, and ignores a test inside a log call.

- `wrapper_protocol_parity` reads what a decorator's parameter has from the decorators below its uses.

- `wallclock_test_waits` accepts `# wallclock-ok: <reason>` on a wait that is the subject of its test.

- New gate `ci_installs_skipped_imports`: a package the tests skip on is installed by some CI job.

- New gate `hook_setup_consistency`: hook stages get installed, uvx runs are pinned, hook modules are declared, MANIFEST.in covers.

- `audit_round_format.assert_closed_findings_name_siblings`: a RESOLVED finding says where else the defect was looked for.

- New gate `core_only_import`: with no extra installed every module imports or names the extra it needs.

- `resource_handle_safety` no longer reports a handle that a later `with name:` closes.

- `ci_workflow_gate.assert_ci_jobs_agree`: compares the workflow jobs with each other.

- New gate `handler_misses_documented_error`: a try with named handlers that lacks the documented exception of a call inside.

- New gate `unescaped_url_part`: a value spliced into a URL, a connection string or a glob pattern without escaping.

- New gate `cwd_program_lookup`: shutil.which, which on Windows looks in the current folder first.

- New gate `retried_write`: a retry that sends a write again without saying why that is safe.

- New gate `non_finite_float_parse`: `float()` of outside text in a `try` for `ValueError` that lets "nan" and "inf" through.

- **Behaviour change**: `tool_config_env_vars_set_in_every_tool_job` counts a test that imports a gate which starts the tool, reads continued pytest commands as one and ignores `--isolated` runs. What to do: set the variable in a job it now names.

- **Behaviour change**: `atomic_write_staging` gained the rule `argument-overwrite`: a truncating write to a path built from an argument. What to do: stage and rename, mark the line `# atomic-ok: <reason>`, or pass `rules=` without it.

- **Behaviour change**: `kwarg_forwarding` no longer takes a call with the caller's own `**kwargs` to pass a declared option on, and follows an option through one helper that lacks it. What to do: pass the option by name, or list a deliberate omission in the baseline.

- **Behaviour change.** `except_skip_masks_call_under_test` also reports a skip around an import of the project's own package (a package under the root or `root/src`, or a relative import): a renamed function turned its tests into skips. A try that imports only third-party modules is still accepted. What to do: import the project's own names at module level, and guard the third-party package with `pytest.importorskip`.

- **Behaviour change.** `retry_loops` also reads a `while True` loop that ends in a `try` as a retry loop when a handler can reach its end: the next pass starts just as after `continue`. A loop that hands a counter to a call is not counted. What to do: bound the loop, or add the line marker the finding names.

- New gate `unicode_line_split` (additive): `splitlines()`, `aiter_lines()` or `iter_lines()` in a scope that parses JSON or reads `lineno` also splits at U+2028, U+0085 and form feed. Marker `# split-ok: <reason>`. Nothing to do for existing consumers.

- **Behaviour change.** `resource_handle_safety` also reports `urlopen(...)` and calls whose name ends in `_urlopen` outside a `with`: the response holds a socket until it is collected. What to do: use the response in a `with` block, or return it to a caller that does.

- **Behaviour change.** `sentinel_cached_as_answer` also follows a name that a broad handler binds to a default (a constant, an empty container, an UPPER_CASE name) into a later store: a global, an entry of a module-level dict or an attribute. What to do: store only what the lookup returned, or add the line marker the finding names.

- **Behaviour change.** `standard_stream_restore` also reports a restore guarded by identity when the function closes the stream it installed and counts no depth: two overlapping blocks left `sys.stdout` closed. What to do: share one stream between blocks behind a lock and restore it when the depth returns to zero.

- **Behaviour change.** `predictable_tmp_path`: a user name in the path (`getuid`, `getuser`, `USERNAME`) is accepted only when the same function also checks the owner (`st_uid`) or a link (`islink`); another user can create the folder first. What to do: use `mkdtemp`, check the owner, or mark the line with `# tmp-path-ok: <reason>`.

- **Behaviour change.** `credential_shaped_log_arg` judges each argument of a log call by itself (one redacted argument used to clear the call) and reports a dump of `kwargs.items()`, also one built into a variable first. What to do: redact the value that is named, or add the line marker.

- New gate `exact_container_type` (additive): `type(x)` compared with a builtin container, and `type(x)(generator)`. Marker `# exact-type-ok: <reason>`. Nothing to do for existing consumers.

- New gate `child_process_limits` (additive): a child process without `timeout=`, or text output without a stated encoding. Marker `# child-ok: <reason>`. Nothing to do for existing consumers.

- **Behaviour change.** `unread_declared_field` no longer switches itself off for the whole tree at the first `asdict(`, `fields(` or `__dict__`: a generic read of an object whose class the code says (`self`, an annotated argument, a construction) exempts that class only, one of an unknown object still exempts the tree; result types (built by the tree, taken by no function) are exempt. What to do: wire the field, remove it, or add the line marker.

- **Behaviour change.** `persisted_negative_probe` follows any string a handler binds around a hardware probe through one more assignment into a write, also by a helper named write, save, store, persist or dump. What to do: store only what the probe returned, or mark `# probe-ok: <reason>`.

- New gate `blind_decorator` (additive): a public decorator whose wrapper treats coroutine and generator functions like plain ones, or reads `f.__name__`. Marker `# sync-only: <reason>`. Nothing to do for existing consumers.

## 1.23.30

- Tag only: its release run failed because v1.23.29 was not listed as a dead tag. Everything meant for it ships in 1.23.31.

## 1.23.29

- Tag only: its release run failed because the changelog heading was not renamed. Everything meant for it ships in 1.23.31.

## 1.23.28

v1.23.27 was tagged but never published (its Release run failed on lint and type errors of the new gate), so this release carries it: the entries under 1.23.27 below ship here.

- `host_gate_lock` (and the standalone package, now 1.1.0): without `psutil` a waiter on Windows no longer ends the process that holds the lock (Python 3.9 to 3.11) or takes the lock from it (3.12 and later); it asked with `os.kill(pid, 0)`, which is a Ctrl+C there. The lock now also stays closed while a wrapped command outlives its killed wrapper, and after the machine was asleep a holder gets two heartbeats before its ticket counts as abandoned. A `.cmd` program such as an npm `pyright` starts by its bare name, an interrupted wait leaves no ticket behind, an interrupted command is ended with its children also without `psutil`, and leftover temporary files are removed. **Behaviour change**: a command that cannot be started exits 127 with a message instead of a traceback, and a wrong `AUTOPSIA_GATE_LOCK_WAIT_S` or `AUTOPSIA_GATE_LOCK_STALE_S` is a usage error (exit 2). Nothing to do.
- `host_gate_lock` (and the standalone package): two gates that started in the same moment could both hold the lock, and so could a gate that started after the wall clock had been set back. A gate now announces itself before it takes its place, the place is always behind everybody who is already in the queue, and the first in the queue waits while another one is joining. A heavy command inside the lock also no longer waits for its own wrapper when an older version has put a ticket in front of it. Nothing to do.
- **Behaviour change**: `python -m py_ci_shared.install_safe_hook` and `python -m py_ci_shared.setup_env` read their command line. `--check` patched the hook and exited 0 instead of only checking, and an unknown argument was ignored. `--check` now also fails when the clone lacks a git hook that `.pre-commit-config.yaml` uses, `pre-push` included. `install_safe_hook` patches every hook that `pre-commit` installed, not only the two of a commit: a push whose hooks had passed failed when another session committed meanwhile. What to do: run `python -m py_ci_shared.install_safe_hook` once per clone, and where `--check` or the manual hook `py-ci-shared-hooks-patched` still fails, the command it prints.
- `py-ci-shared run-all` (outside CI) and `release_guard.py prepare` warn when the clone has no git hooks installed. The warning does not change the exit code. Nothing to do.
- `bump_pin` moves every pin the adoption matrix reads: the pre-commit `rev:`, the `ref:` of a checkout step, a quoted `py-ci-shared-ref`, `git clone --branch`, `requirements*.in`, `constraints*.txt` and the `tag`/`rev`/`branch` of a uv or poetry source were left behind. `--release vX.Y.Z` sets the comment beside a pinned commit, and a commit that an earlier bump wrote as the comment is replaced. **Behaviour change**: it exits 1 and names the pin when one could not be moved. What to do: change the named line by hand.
- **Behaviour change**: `wrap_prepush_hooks` and `assert_pre_push_hooks_under_lock` read `stages:` in every YAML spelling (a block list, quoted names, the old name `push`, `default_stages`); only `stages: [pre-push]` on one line counted, so a heavy hook written another way ran outside the lock and the meta test passed. A heavy hook that also runs at a commit stage is reported and not wrapped. The tool keeps every line ending, and no longer drops the second and later lines of a multi-line `entry:`. What to do: run `python -m py_ci_shared.wrap_prepush_hooks <checkout> --write` when the meta test names a hook.
- `safe_precommit` no longer loses unstaged changes in a checkout that several sessions share. A changed file is moved aside while the hooks run and moved back, never written over, so what another session saves counts at any moment, also in that file; only where two changes overlap is the unstaged version put back, and the other one is kept in `.git/safe-precommit-unrestored/` and named. A file that nobody touched is the same file afterwards (the way through the patch changed line endings), a file that a program holds open costs no other edit, and Ctrl+C waits until the changes are back. After a run that was killed the next one names what is missing, and one command brings it back: `python -m py_ci_shared.safe_precommit --restore <patch>`. Untracked files are no longer deleted when they stand where git tracks something else. **Behaviour change**: a second run in the same checkout waits up to 60 seconds for one that has changes out, and no hook runs when `.git/safe-precommit-unrestored/` cannot be written. A commit is refused, with the reason, when an unstaged change no longer fits because another session committed or staged the same file during the hooks (it went on, and either git refused it or it contained a file that no hook had checked), and when `git commit -a` read the tree while another run had changes out of it (it lacked them). What to do: look at `git status`, then commit again.
- `sync_and_push` stops with exit 4 and prints the findings when a failed hook's output contains a word such as "rejected"; it used to run the hook again for every attempt and then exit 1. With `--branch` it says which commit goes to which branch. Nothing to do.
- `py-ci-shared new-gate` refuses before it writes anything, not half-way. Nothing to do.
- **Behaviour change**: a directory that cannot be listed is an error that names it; its files were missing from every gate and from the code audit without a word, also in git mode, where git only warns. A directory that is excluded, that git ignores or that has just vanished is no error. What to do: make the named directory readable, delete it, or add it to `.gitignore`.
- `run-all` replays a remembered PASS only while everything the gate read is unchanged, not only the files: a staged file, a commit, a tag or a branch for a gate that reads git, the day for a gate that checks a date, the installed packages, `CI` and the `PY_CI_SHARED_*` settings. A gate that uses the network or is pointed at a path outside the repository is not remembered. The first run after the update judges everything once. Nothing to do.
- The code audit remembers its result per interpreter: a file that only a newer Python parses was reported clean by an older one, and the other way round. Parallel workers no longer collide on its temporary file. Nothing to do.
- **Behaviour change**: one rule says what a test file is (a `test` or `tests` directory, `conftest.py`, `test_*`, `*_test.py`, `*_test.dart`); the gates had seven versions of it. `git_child_env` now also judges a `conftest.py` outside `tests/`; `systemexit_in_library`, `module_reload_safety`, `sentinel_or_fallback` and the code audit treat such a `conftest.py`, a `test` directory and `*_test.py` alike as tests; `optional_collaborator_wired` no longer counts a call from one of them as production; `phantom_code_references` no longer takes all code for tests in a checkout that itself lies below a directory named `tests`. What to do: fix what is newly named, and refresh a baseline whose entry no longer fires.
- **Behaviour change**: `unsafe_deserialization`, `naive_utcnow`, `stdlib_json_ban`, `module_reload_safety`, `wallclock_test_waits`, `hardcoded_seed_in_library`, `swallowed_exceptions` and `systemexit_in_library` judge every import a name can come from; of `try: import pickle as p` / `except ImportError: import other as p` only the last one counted. A comprehension variable or a `case` capture named like a library is no longer a finding. What to do: fix or mark the call that is newly named.
- **Behaviour change**: `findings_ratchet` refuses an entry with a blank note, as documented; a list or `{key: count}` holds no notes and stays valid. A refresh that only removes entries leaves the blank notes of the others alone; it marked them all `NEEDS-JUSTIFICATION`, so the gate turned red after one fix. What to do: write the reason into the named entry.
- **Behaviour change**: a `.py` file with NUL bytes or in UTF-16 is reported as unreadable by the gates that read text, and any other UTF-16 or UTF-32 file with a byte-order mark (what `>` writes in Windows PowerShell 5.1) is read; both were skipped as binary files. What to do: save the named file as UTF-8.
- A typo in a variable of this package is reported with the variable's name and then ignored. `PY_CI_SHARED_MAX_SCANNED_BYTES=16MB` stopped pytest before the first test, a malformed `PY_CI_SHARED_PARSE_CACHE_MB` switched the memory limit off, and `PY_CI_SHARED_NO_CACHE=on` and `PY_CI_SHARED_TRACEBACK=true` did nothing: every switch now takes `1`, `true`, `yes` and `on`. The README lists all variables. Nothing to do.
- **Behaviour change**: every gate reads its opt-out comment by one rule (README, "Accepting a finding in place"): `# <name>-ok: <reason>` on any line of the reported code or in the comment lines directly above it. Depending on the gate, a marker used to count without a reason, inside a string, in prose (`# not thread-ok yet`) or behind the previous statement, and not on the last line of a long call or not above it. The failure text of every gate now names its marker. What to do: write `# <name>-ok: <reason>` on the named line, or alone above it.
- A form feed, NEL or U+2028 in a Python file no longer moves the lines a gate reads: its marker was looked for on another line, and the text quoted was that of another line. Nothing to do.
- **Behaviour change**: `truncating_discretisation` accepts only code as a check for whole numbers; a word such as "round" or "integer" in a comment or a message, even in the name of the gate's own marker, hid the cast. `(y.astype(int) == y).all()` and `np.mod(y, 1)` count as checks now. What to do: check the values before the named cast, or mark it `# truncating-ok: <reason>`.
- **Behaviour change**: the gates judge code by what it does, not by how it is spelled. An assignment counts with a type annotation, through unpacking, as `a = b = value` and as `:=`; a function counts under the name it was imported as (`from numba import njit as _njit`), an argument by position or by name, a constant through a name that is bound once where Python looks it up. `oof_buffer_zero_init`, `ordinal_rank_scatter`, `hash_key_determinism`, `loop_invariant_cast`, `ml_api_contracts`, `gpu_timing_sync`, `njit_twin_untested` and the `cuda_*` gates missed such code, `emitted_vocabulary_literals` reported correct code. What to do: treat a new finding like one in the plain spelling, or mark it with the gate's own comment.
- **Behaviour change**: more gates find a defect whose value stands behind a name that is bound once (`SQL = "DELETE ..."` above `execute(SQL)`): the statement in `raw_write_row_count` and `psycopg2_param_arity`, the mode in `lf_file_writes`, the numbers in `numba_seed_range`, the command in `git_child_env`, the pattern in `unpruned_tree_walk`, the reason in `no_xfail_to_defer`, the text in `fail_message_quality`, the target in `patch_target_read_at_call` and `stub_signature_parity`, and the values in `polars_null_equality`, `unsafe_deserialization`, `cuda_hw_tuned_literals` and `cuda_tree_reduction_block`. `survivorship_scoring` also reads a mask that is written in place (`y[np.isfinite(p)]`). What to do: as for the plain form.
- `no_xfail_to_defer` no longer takes a reason that comes from another file for a missing one, `wallclock_test_waits` accepts a wait of a constant that is 0, and `polars_null_equality` leaves values alone that have left polars (`.to_numpy()`, `.to_list()`, `.schema`), and a name that can hold something else than `None`. What to do: refresh a baseline that still lists them.
- **Behaviour change**: a word in a comment or a docstring is no evidence that the code is right; `# ties are not averaged` switched `ordinal_rank_scatter` off for the whole function. The same held for `oof_buffer_zero_init`, `clock_day_boundary`, `git_child_env`, `ml_api_contracts`, `predictable_tmp_path`, `unpruned_tree_walk`, `cuda_tree_reduction_block`, `survivorship_scoring`, `find_unguarded_numeric_gates` and the partial-fix scanners of the code audit. What to do: fix the named place, or mark it with the gate's own comment.
- A gate no longer skips a file in which the word it looks for is written in escapes (`"\x2ftmp"`) or in letters that Python reads as plain ones. Nothing to do.
- **Behaviour change**: `thread_lifecycle` also judges `threading.Timer`, classes of the module that derive from `Thread`, and a thread bound to a name of the module. Threads that are kept in a list or a dict and joined in a loop, threads assigned with a type annotation and threads of a `with` statement are no longer reported. What to do: join or cancel the named thread, make it a daemon, or mark it `# thread-ok: <reason>`.
- **Behaviour change**: `unpruned_tree_walk` follows the repository root through `Path(root)`, `root.resolve()` and a name assigned once, and knows a root that a numpy-style docstring describes. A `glob` that cannot reach the worktrees (`root.glob("*.toml")`) and a walk that leaves out `.claude` are no longer reported. What to do: prune the named walk with `iter_files_pruned`.
- **Behaviour change**: `predictable_tmp_path` sees `gettempdir` and `mktemp` under any import name, `tempfile.tempdir`, and a path built with `%`. What to do: use `mkdtemp`, or put the user into the name.
- **Behaviour change**: `api_floor` finds a newer method on a variable (`path.write_text(..., newline="")`, `name.removeprefix(...)`), which vermin sees only on a literal. A guard that leaves early (`if sys.version_info < (3, 10): return`), `@pytest.mark.skipif(...)` and `from sys import version_info` count as guards. What to do: guard the named call or write it for the floor.
- **Behaviour change**: `cuda_device_idioms` reports a literal device passed by name (`Device(device=0)`) or through a name that is bound once (`card = 0`, `Device(card)`), a sort along a positional axis 0 and the exponent `2.0`. What to do: as for the plain form; an integer array keeps `power`, marked `# power-ok: integer dtype`.
- **Behaviour change**: `hardcoded_seed_in_library` reports a function that replaces its own seed parameter by a number (`random_state = 42` as a statement of its own). What to do: use the caller's seed, or keep the default with `if random_state is None:`.
- **Behaviour change**: `global_write_via_reexport_alias` also reads imports inside functions and unpacked writes. What to do: write through the module that owns the name.
- **Behaviour change**: `secret_assertion_operands` knows a resolver or `os.environ` under another import name, and quotes an operand without the text of its literals; a credential written in a test went into the log. What to do: compare a property of the value (`bool(dsn)`, its length), as the message says.
- **Behaviour change**: `llm_call_archive_gate` finds a provider class under another import name, and accepts an archive wrapper under another name. What to do: wrap the named provider.
- **Behaviour change**: `route_literal_after_catchall` judges all ways to register a route: `api_route`, `add_api_route`, `add_route`, `head`, `options`, `trace` and websocket routes, `path=`, a path held in a constant, and `{name:str}`. Routes are compared per method and per router object; a path with a trailing slash, two routers with the same variable name and decorators in reverse order are no longer reported. What to do: move the named literal route above the parameter route.
- **Behaviour change**: `tracked_secret_shapes` no longer skips a file when the shape is written with `\x`, `\u` or a backreference, and does not read what a tracked symbolic link points to. What to do: remove the secret that is found and rotate it.
- `njit_twin_untested` no longer asks for a parity test of a function that raises when numba is missing: it has no second implementation. Nothing to do.
- **Behaviour change**: `workflow_installs_pinned` reads a workflow command as the shell does: options before the URL or the ref (`git clone --depth 1`), quotes, a command over several lines or behind `bash -c`, a folded value, and `ssh://`, `git@` and `git://` addresses. A URL is shown without its user part. What to do: check out a full commit SHA after the named clone, or put it into the named install.
- **Behaviour change**: `append_only_log_shrink` stops with an error in a shallow clone, whose missing history looked like an untouched log, and for a configured path that no commit ever touched. What to do: check out with `fetch-depth: 0`; correct the path.
- **Behaviour change**: `ci_workflow_paths` checks a script path in quotes and one behind interpreter options (`python -u "tools/x.py"`). What to do: correct the named path or delete the step.
- **Behaviour change**: `sql_where_mixed_and_or` also judges each bracketed group of a WHERE (`(a AND b OR c)`), and a comment marker inside a quoted value no longer hides the rest of the clause. What to do: bracket one side.
- **Behaviour change**: `required_call_kwargs` reports `timeout=None` for asyncpg, which sets no limit; a rule of your own does the same with `"none_is_missing": True`. What to do: pass a number of seconds.
- **Behaviour change**: `deprecated_docstring_without_warn` no longer accepts a `warnings.warn` in a nested function that nothing calls. What to do: warn in the function itself.
- **Behaviour change**: the code audit's `missing_network_timeout` covers the standard library (`socket.create_connection` and the classes of `http.client`, `ftplib`, `smtplib`, `poplib`, `imaplib` and `telnetlib`), accepts a timeout by position and `socket.setdefaulttimeout`, and reports httpx for `timeout=None` only, because httpx stops after 5 seconds by itself. What to do: pass `timeout=` to the named call.
- **Behaviour change**: the code audit finds a `hash()` that reaches a seed through one local name, a renamed function or `random_seed=` (`salted_hash_seed`), non-ASCII text in `msg=`, `message=` or an unpacked list (`console_unicode`), and unread fields of a dataclass whose decorator was renamed; a comment or a docstring that names a field no longer counts as reading it (`unread_declared_field`). What to do: as each finding says.
- **Behaviour change**: `pandas_frame_copy_default` no longer reports a frame for which `copy=False` saves nothing: one built from Python lists, from a dict of lists, from an existing Series or DataFrame, or from a name that only ever holds one of these. A frame over an array stays reported, also when the call builds the array itself, and so does a dict of Series that exist already. What to do: refresh a baseline that still lists the vanished findings (`PY_CI_SHARED_REFRESH=pandas_frame_copy_default`).
- **Behaviour change**: the scanners of the code audit judge code by what it does as well: a renamed import, an annotated or an unpacked assignment, an argument by position or by name and a constant held in a name no longer hide a defect. New among the finds are the NaN of cupy and torch (`nan_equality`), `float("inf")` as a fallback score (`non_neutral_except_fallback`), a parameter changed key by key through another name (`parameter_aliasing_mutation`), a module patched by its dotted path (`reexport_patch_target`), files opened by `gzip`, `bz2` or `io` (`unpicklable_resource_state`) and a constant of the code under test that is reached through its module (`test_asserts_against_production_constant`). The SQL checks read a statement through names, class constants, `text(...)`, `.format`, `%` and `statement=`. What to do: as each finding says, or mark the line `# audit-exempt: <check> -- <reason>`.
- **Behaviour change**: a comment or a docstring is no evidence for the scanners of the code audit either: a flag that only prose names is a `dead_cli_flag`, a column that only prose fills is a `column_no_write_path`, `# if stems is empty` guards nothing (`vacuous_empty_pattern_match`), and an `importorskip` inside a test does not guard the module (`unguarded_optional_test_import`). What to do: as each finding says.
- The code audit no longer reports two patterns tried in turn (`_NEW.search(x) or _OLD.search(x)`), an exception that is raised through a local name, an import guard that stands above the plain import, a point in time taken for a duration (`time.time() - 3600`), a CSV row of a writer whose header is computed, attributes that `setattr` or `vars(self).update` sets, a text default held in a constant (`names or NO_NAME`), a log message that is complete before the logger sees it (`"%d rows" % n`), a LIMIT whose ORDER BY stands in a constant, and a field that is written with `+=`. What to do: refresh a baseline that still lists them.
- The code audit also no longer reports an import guard around a name that another release of the package may lack (`from sklearn.metrics import root_mean_squared_error`) or beside an optional import, `all(...)` over a collection that cannot be empty (`vacuous_empty_pattern_match`), an attribute that a protocol or a base class from another package can bring (`getattr_unknown_attribute`, `getattr_literal_on_known_dataclass`), and a probe inside a test function (`uncached_constant_cost_probe`). What to do: refresh a baseline that still lists them.
- **Behaviour change**: `redundant_test_fit_call` compares what the arguments are made of, not their names: `_fit(X, y)` in two tests is one computation only when both make `X` and `y` the same way. In six repositories 3447 of 6199 findings are gone. What to do: refresh the baseline; a repeated call is now shown at its last place.
- **Behaviour change**: `count_then_fetch_same_table` reports a COUNT only when the fetch reads the same rows: the same text from FROM on, with the same parameters. A fetch with another WHERE, a JOIN, a DISTINCT or one that takes a single row was called an answer to it as well; in six repositories all 18 findings were wrong and are gone. What to do: refresh the baseline.
- **Behaviour change**: `field_read_never_written` (scanner `record_field_flow`) calls a field unwritten only when nothing in the tree gives it. An attribute, a field of a class, a keyword argument, a column or an option written as text, a query or a JSON sample that names it, and a read without a default count now; only dictionaries did, so `getattr(self, "k", None)` was reported beside `self.k = v`. Attributes are judged on objects of the tree's own classes only (`self`, a name annotated with such a class or built from it), and an adapter that hands the default on (`Record(k=raw.get("k", ""))`) gives nothing. In four repositories 173 of 196 findings were of these kinds. What to do: refresh the baseline.
- **Behaviour change**: `cuda_grid_caps` finds a cap whose number stands behind a name of the function or the module, and no longer takes a number per SM (`_BLOCKS_PER_SM`) for the number of SMs or a block width or a `range()` step for a cap. `# grid-ok:` also counts on the line of the number. What to do: derive the cap from the device, or mark it with the reason.
- **Behaviour change**: `numba_cuda_kernels` no longer takes a bounds check (`if i < n:`), `if tid != 0:` or the threads left after `if tid == 0: return` for a guard of `acc[0] += x`: many threads get through and updates are lost. A barrier behind a thread-dependent `continue`, `break` or `raise` is reported as one behind `return`. No longer reported as unguarded: the index of a stride (`for i in range(tid, n, width)`), `row * n_columns + tid`, an index that `min(i, n - 1)` or `i % n` keeps in bounds, and one after `if i >= n:` with `continue`, `break` or `raise`. What to do: use `cuda.atomic.add`, or `# numba-cuda-ok: <reason>` for one thread per block.
- **Behaviour change**: `cuda_warp_intrinsics` knows the warp index in every spelling (`tid / 32` on a copy of `threadIdx.x`, `>> 6`, `/ 32u`, a cast), so a whole warp behind `if (warp == 0)` is no longer reported; the split of anything else (`(tid + 7) >> 5`) is no warp index. What to do: refresh a baseline that still lists them.
- **Behaviour change**: `cuda_barrier_divergence` reports a barrier behind a condition on the warp index (`if (threadIdx.x / 32 == 0) __syncthreads();`): only some threads of the block reach it. What to do: move the barrier out of the branch.
- **Behaviour change**: `cuda_coalesced_reads` knows the thread index behind a copy (`int tid = threadIdx.x;`), the usual first line of a kernel, and a row offset whose factors are both cast (`(long long)s * (long long)N`). A cast group index (`(int)threadIdx.x / tile`) is no longer taken for a row of its own. What to do: read a column-major copy, or mark the read `// coalescing-ok: <reason>`.
- **Behaviour change**: `cuda_kernel_sources` finds every kernel that is written out: also one in a dict entry (`SOURCES["scan"] = ...`, keyed `SOURCES[scan]`), in an unpacked assignment, in a `return`, a default value or an argument, and one put together with a name in the middle or with `"\n".join([...])`. The pieces of an f-string are one source, not `NAME`, `NAME#2`. What to do: look at the kernels that an offline compile check names now.
- **Behaviour change**: `cuda_clang_tidy` reports a 64-bit value that is cut to 32 bits on a line that also reads `threadIdx`, and takes the CUDA toolkit of the highest version (`v12.8`, not `v9.2`). What to do: use `long long` for the named variable.
- `cuda_launch_bounds_literal` reads `__launch_bounds__ (512, 4)`, `4u` and a third argument, `cuda_kernel_pointer_types` reads `double const* x`. What to do: as for the plain form.
- New gate `signal_zero_probe`: `os.kill(pid, 0)` and `process.send_signal(0)` where Windows gets to. Signal 0 is Ctrl+C there, not a question: the call can end the process it asks about. What to do on a finding: ask Windows another way (`psutil.pid_exists`, `OpenProcess`), or keep the call behind `if os.name == "posix":`.
- New gate `entry_points_read_argv`: a command with an `argv` parameter that is started without one and never reads `sys.argv`, so its options do nothing in a shell. What to do on a finding: hand the `None` on to `parse_args`, or start from `sys.argv[1:] if argv is None else argv`.
- New check `env_flag_parsing.assert_env_numbers_answer_a_typo`: a number read from an environment variable (`int(os.environ["PORT"])`) for which a text that is no number gets no answer. It ends in a `ValueError` that names no variable, or a handler, a `suppress` or `isdigit()` takes the default without a word. What to do on a finding: say in the handler which variable is wrong, or give its name a reason in `allowed`.
- **Behaviour change**: `env_flag_parsing` follows a local name in the function that binds it, so a flag is no longer missed when two functions of a file use the same name. It no longer reports `given or os.environ.get(...)`, whose last operand nobody tests, nor a variable that is a path (`Path(os.environ.get("X") or default)`). What to do: route a newly named flag through the shared parser, and remove an `allowed` entry that the gate calls stale.
- A gate argument that takes a set can be given as a list in `[tool.py_ci_shared]`: `third_party_vars` of `readme_env_var_parity` and `exclude_dirs` of `code_audit_meta` ended in a TypeError there. Nothing to do.
- `wrap_prepush_hooks` and `sync_and_push` are listed in the gate catalogue and in `py-ci-shared list`. Nothing to do.
- `py-ci-shared run NAME` says when no gate has that name, and suggests the closest one; it called every misspelled gate "not enabled". `run-all` in a repository that enables nothing names both ways to enable a gate. Nothing to do.
- **Behaviour change**: `uncalled_functions` judges a name by the module that defines it; a dead `_parse` was hidden by any other module with a `_parse` of its own. `__getattr__` and `__dir__` of a module are called by the interpreter and no longer reported. New options: `constants=True` also judges constants and classes (a pattern that nothing applies reads like a rule that is enforced), `defined_in=[...]` judges only the definitions in these files, for an internal package. What to do: delete what nothing uses, or exempt it with a reason; refresh a baseline that lists the two hooks.
- **Behaviour change**: a command line that cannot be run exits 2 with a line on stderr. `bandit_warn`, `advisory_warn` and `format_warn` skipped their scan and exited 0 for an unknown option such as `--srcpath`, `vulture_warn` too, `config_drift_check` ignored it, `worker_budget` and `black_filtered_apply` ended in a traceback, and `black_filtered_apply` exited 1, as for a finding, without `--config` or for a path that is not there. What to do: correct the option in the `args:` of the hook; a finding of the warn hooks still exits 0.
- `pytest_run tests/test_a.py`, with OUTFILE left out, no longer writes pytest's output over the test file: a first argument that is a test, an option or a directory exits 2. Nothing to do.
- `uv_lock_parity` names the file that cannot be read; it named `uv.lock` also when `pyproject.toml` was the broken one. Nothing to do.
- **Behaviour change**: `adoption_matrix` counts published releases only; a tag whose Release run had failed made a consumer "3 releases behind" a version that nobody can use. `--published FILE` names the published tags, one per line; without it a release tag counts when a major tag such as `v1` contains it. A pin on an unpublished tag is noted as `unpublished-pin` and does not fail. Nothing to do.
- `adoption_matrix` and `consumer_import_census` say which commit of each clone they read, its date, and how far it is behind its upstream. A repository without a pin shows `no pins` in the matrix, not a green `yes`. Nothing to do.
- `corpus_drift` leaves out two finders whose number says nothing about a repository: `ci_pin_version_skew` compares pins with the version of this package, and `cuda_offline_report.find_ptxas` returns a path. Nothing to do.
- `PY_CI_SHARED_PARSE_CACHE_MB` limits the memory again: nine gates, `swallowed_exceptions` and `unsafe_deserialization` among them, kept every file they had judged parsed until the end of the run. Nothing to do.
- The caches under `~/.cache` leave no temporary file behind when the disk is full, and entries that nobody has asked for in 30 days are removed; the caches only ever grew. Nothing to do.
- **Behaviour change**: the reason of an `# audit-exempt: <check> -- <reason>` marker needs the documented 20 characters; 19 were accepted. The marker of an accepted busy retry loop no longer turns it into an `unbounded_retry_loop` finding. What to do: write a longer reason where the finding comes back.
- **Behaviour change**: `black_filtered_apply --write` no longer writes a file whose code is another one than before. Its hunks were taken or left out one by one, so a docstring, a string or a bracket over several lines could come out broken, and a statement between two hunks could vanish without a word, most often in code indented with two spaces. Such a file is now merged statement by statement; one that cannot be merged is named, stays as it is and makes the exit code 1. A form feed, NEL or U+2028 no longer ends the protection of strings, an edit saved while Black runs is kept, and a file that cannot be read no longer stops the others. `--check` called every file with a non-ASCII name clean without looking at it. No file, a folder or a missing path is a usage error (exit 2). What to do: run `--write` where `--check` turns red, and look once at the diff of what an older version has written.
- `setup_env`, `wrap_prepush_hooks`, `workflow_runner_labels` and `bump_pin` replace a file of yours in one step, and only while it holds what they have read. A full disk or a kill at the wrong moment left a shell profile of 0 bytes, and an edit saved meanwhile was lost without a word. `mutation_rerun` and `complexity_ratchet` write their baselines the same way, with LF on every system. `wrap_prepush_hooks` exits with 2 when it could not write. Nothing to do.
- **Behaviour change**: `bump_pin` names a pin file that it cannot read or write and goes on with the others; it stopped with a traceback after half of the files. The exit code is 1 when such a file names py-ci-shared. What to do: change the pin in the named file by hand.
- **Behaviour change**: `embedded_postgres.fetch(dest)` removes and replaces nothing in a folder of yours; it deleted `bin`, `lib` and `share` there. *dest* must be a folder called `bin`, and files that are there already are refused. An unpack that was interrupted is no longer taken for a finished one. `fresh_database` returns the DSN of the new database for every form of DSN; for most of them it returned the original one, so the test ran in that. The cleanup of an old data folder no longer stops another server that has got the old process number. What to do: name an empty folder `.../bin`.
- **Behaviour change**: a mutation sweep changes nothing outside its own copy of the repository. A target with a leading slash or a `..` is an error; on Windows `/src/x.py` was the real file. A `cache_path` or `checkpoint_path` that holds something else is left alone and reported; it was replaced or written to. When another sweep holds the cache, that is said once. What to do: give both options files of their own.
- A mutation sweep, `stale_baseline_sweep` or `cuda_clang_tidy` that was killed left its copy of the repository in the temporary folder for good, `.env` included; the next one removes it now. Nothing to do.
- `stale_baseline_sweep` goes on when the tests of one consumer do not end or fail to start: the processes are ended, the problem is in the report, and `--output` is written after each consumer. A sweep started by a git hook no longer runs the consumers' git commands in the repository of that hook. Nothing to do.
- **Behaviour change**: `checkout_resolution` deletes a folder `copy` in *workdir* only when it has made that folder itself, and otherwise raises an error. It no longer writes its probe through a linked `tests` folder, follows Windows junctions or copies its own copy without end. What to do: pass a *workdir* without a folder of that name.
- **Behaviour change**: `cuda_clang_tidy` reports a kernel on which clang-tidy crashed or ran out of time (`--timeout`, 600 seconds) as an error, exit 1; it counted as checked and clean. `--only` or `--limit` that leave no kernel are a usage error (exit 2), a wrong `--clang-tidy` counts as not found, and two kernels with one name no longer share a file. What to do: look at the kernel that is named.
- Without a known home directory (neither `HOME` nor `USERPROFILE` is set) the gates run without their caches; each of them ended with an error. When the home directory lies inside the repository, `run-all` remembers no result, because its own record changed the tree. Nothing to do.
- A file with an invalid escape such as `"\d"` counted as unparsable in every gate when the test run turns warnings into errors (`-W error`, `filterwarnings = error`), and otherwise each run printed Python's warning about it. The gates parse without the compiler's warnings now. Nothing to do.
- **Behaviour change**: `api_floor` asks vermin inside its own process, one file after the other. A file on which vermin failed counted as clean, and so did every file behind it, also in the cache for later runs; when memory was short the gate waited 30 minutes and ended with a traceback. A file without an answer is an error that names it now, unless `allow_unparsed` is given. The `[vermin]` settings of a repository no longer change the verdict, and a class with a type parameter (`class C[T]`, Python 3.12) is reported. What to do: guard the newer API that the gate names, or add it to the baseline with a refresh.
- **Behaviour change**: `unresolved_module_attributes` finds a scanned package by its own name, so with the roots `[package, tests]` the reads in `tests/` are compared; they were counted as reads on foreign modules. It also reads the annotations of parameters and return values, and a submodule that the package's own `__init__` imports. Reads that are guarded, patched or lazy in another everyday spelling (`raises` imported by name, `assertRaises`, `suppress`, `"X" in dir(m)`, `patch("m.X", create=True)`, `lazy.attach`) are no longer reported; `unresolved_imports` knows the same spellings. A scanned module that no searched folder leads to is listed in `skipped`. What to do: restore the name or correct the read; where `skipped` names a folder, pass it in `resolve_roots`.
- **Behaviour change**: the code audit fails for a folder that does not exist, also when only some of its checks run, and `assert_no_new_code_audit_findings` fails when it reads fewer than `min_files` Python files (default 1). A folder without Python files, or an `exclude_dirs` that covers everything, passed, and with a baseline the gate asked for a refresh that emptied it. What to do: correct `root` or `exclude_dirs` when it says that it reads nothing.
- **Behaviour change**: the code audit leaves out files that git ignores. A scratch file made the run red on one machine only, or hid a finding that CI then reported. What to do: refresh the baseline if it holds findings of such files.
- Two `# audit-exempt: <check> -- <reason>` markers on one line both count. Only the first one did, so a line that two checks of the code audit report could not be exempted. Nothing to do.
- **Behaviour change**: `tracked_env_packages` reports only files that git tracks; it took a virtual environment in `env/` for a package. It knows every folder now that the code audit skips by default, `node_modules`, `htmlcov`, `.idea` and `.vscode` among them. What to do: rename or move the tracked package that it names.
- `python -m py_ci_shared.code_audit` names a check that crashed and exits with 1. It printed what the other checks had found and exited with 0. Nothing to do.
- **Behaviour change**: `todo_hygiene` of the code audit and the helpers `scan_todo_markers` and `consumer_corpus` read a repository that lies below a folder called `test` or `tests`, and a folder of that name that they are given. They read nothing there and did not say so. What to do: add a name or a date to the comments that `todo_hygiene` reports now.
- **Behaviour change**: `sibling_floor_skew` and the adoption matrix read the `ref:` of a checkout step and the `rev:` of a hook repository from the step or entry itself, also when it stands above `repository:` or `repo:` or a comment stands behind that. They took it from the neighbouring step, or called the pin "unpinned". What to do: move the pin that `sibling_floor_skew` names, if it names one now.
- **Behaviour change**: `assert_pins_agree` and `pinned_shas` read every pin that decides which commit is installed: the commit in `uv.lock` when a branch, tag or `rev` was asked for, `poetry.lock`, `pdm.lock` and `pylock.toml`, the `rev` of a uv, poetry or pixi source, a URL without `.git`, a variable such as `<NAME>_REF`, `git checkout` in another spelling, and the `ref:` of a checkout step. A lock that names no commit for the package, or cannot be parsed, fails the assert. What to do: bring the pin that it names to the same commit as the others.
- **Behaviour change**: `assert_all_git_dependencies_pinned` reads every spelling of `-e` and `-r` that pip takes (`--editable=URL`, `-eURL`, `-rfile`, quotes, `${NAME}`), `GIT+https`, pixi and pdm tables. What to do: pin the dependency that it names to a full commit. `assert_installed_includes_pin` also accepts a pin in capital letters.
- **Behaviour change**: `effect_assertion_parity` judges the modules that no test imports as well. A commit or a write that no test even reaches was left out without a word, and deleting the last test of a module turned its finding off. `dict(build_import_map(root))` still leaves them out. A module of the map that is no file below the root is reported as `<module>::<missing>`. What to do: write a test, or take the scripts that have none into the baseline.
- **Behaviour change**: `effect_assertion_parity` no longer takes an assertion that also holds without the call for an inspection: `commit.assert_not_called()`, `assert not commit.called`, `call_count == 0`, a bare `conn.commit.called`, and what stands in the message of an `assert`. What to do: assert in one test that the call came.
- **Behaviour change**: `effect_assertion_parity` knows a mock under every name that a test gives it (a parameter of `@patch`, `with patch(...) as m`, a fixture, `patcher.start()`, a mock that is handed in), a helper or fixture in another file that inspects it, `conn.mock_calls == [call.commit()]`, a real database behind a pool, an engine or `setUp`, and a relative import in a test. It also sees an effect under another name (`done = conn.commit; done()`, `asyncio.to_thread(conn.commit)`, `execute_values as ev`) and a driver that is replaced through the module (`patch("store.sqlite3")`). A function that the repository defines itself is no effect. What to do: remove the baseline entries that are gone, and inspect an effect that is newly named.
- **Behaviour change**: `unresolved_module_attributes` no longer takes a patch that needs the name for its definition. `patch("pkg.mod.NAME")` and `monkeypatch.setattr(mod, "NAME", ...)` fail themselves on a name that is gone, and vouched for every other read of it; with `create=True` or `raising=False` they still count. What to do: repair the named read, and the patch beside it.
- The gate cache notices a change in the files of this package. With an editable install (`pip install -e`) a repaired gate went on replaying what the broken one had passed. The first run after the update judges everything once. Nothing to do.
- **Behaviour change**: `skip_as_pass` and `workflow_installs_pinned` read the whole script. An apostrophe in a comment (`# don't ...`), a heredoc inside `"$(cat <<'EOF'` and a comment that ends in a backslash hid everything behind them, and `name () {` with a space was no function. What to do: repair the guard or pin the install that is found now.
- **Behaviour change**: `ci_install_covers_entry_imports` judges every start of Python code: `python -c`, a heredoc, a console script, `python -m unittest`, a bare `pytest` by its configuration, a command inside `$(...)` or `bash -c`, every spelling of `uv run` (`--frozen`, `--isolated`, `-m`), behind `coverage`, `cProfile`, `nice` and the like, and each combination of a matrix. A handler that ends in `raise` or `sys.exit("pip install ...")` is no guard any more, while `find_spec`, an availability flag of any file, `suppress(ImportError)` and a test of the platform are. What to do: install the extra in the job or guard the import; `acknowledge={"ci.yml::job": "why"}` leaves out a job whose image holds the packages.
- `ci_install_covers_entry_imports` reads installs as pip and uv do: `mypkg[signal]`, a wheel with an extra, `signal_tools` for `signal-tools`, dependency groups and `default-groups` provide what they install, `--no-deps` and `--dry-run` do not, and a plain `uv sync` takes an earlier extra away. A folder without `__init__.py` that is called like a declared distribution (`docker/`) no longer hides its import. The verdict no longer depends on what the interpreter that runs the gate has installed. A green gate names the entries it did not judge, with the reason; `scan_ci_entries` returns them.
- `assert_entry_imports_without_extras` fails on an empty list of entries, which started nothing and passed. Nothing to do.
- **Behaviour change**: `ci_install_covers_conftest` chooses the conftests as pytest does (`testpaths`, `--ignore-glob`, `norecursedirs`, `collect_ignore`; a path that is given is never ignored) and knows the guards named above and the platform of the job. `pytest --version` and `command -v pytest` run nothing, `pytest_plugins = ["pytester"]` needs no distribution, and modules on `PYTHONPATH` or in `pythonpath` are your own. New findings: an import whose handler ends in `raise`, a requirement whose marker names another system, tests behind `uvx` or `pipx run`, and `--no-deps` (`ci-install-unevaluated`). What to do: install the package, or acknowledge the job; prune the baseline entries that are gone and the aliases for pytest's own plugins.
- **Behaviour change**: `optional_imports_guarded` answers a guard for the package that is imported: an extra behind the availability flag of a core package is reported, an extra that only replaces a missing core package, stands in the `__main__` block or behind a constant false condition is not, and a flag of another file is followed. What to do: guard the import with a flag of its own; refresh the baseline.
- A corpus that does not fit `PY_CI_SHARED_PARSE_CACHE_MB` (half of the memory by default) gets the same verdicts as one that fits. Each look at a file gave a gate another tree of it there, so `machine_specific_paths` and `fail_open_handlers` lost findings and `connection_liveness_kwargs` named the wrong function. **Behaviour change**: with a small budget these gates can report what they passed over. What to do: fix the finding, or mark it as each gate's message says.
- `run-all` no longer replays a remembered PASS for files that the gates read and the memory did not look at: a tracked package called `venv` or `node_modules`, a path such as `.git/hooks` that a gate takes as an argument, a file that was edited while the gates ran, and git's configuration (`git branch -u`). A replayed PASS shows the note that the gate had printed, for example what it could not check. The memory no longer reads what git ignores, takes a large file in blocks, and does not follow a junction or a link to a folder. Nothing to do.
- **Behaviour change**: a setting in `pyproject.toml` for a parameter that takes only text reaches the gate as it is written. It became a path when its name was `paths` or `roots` or ended in `_dir`, `_path` or `_root`. So `append_only_log_shrink` with `paths = ["logs/*.jsonl"]` missed a log that had been deleted (the pattern had become the files that exist today), `closed_audit_rounds` (`closed_dir`), `disposition_test_references` (`tests_dir`) and `ci_pin_version_skew` (`workflows_dir`) could end in a traceback, and messages showed the full path of the machine. What to do: nothing, unless `append_only_log_shrink` now reports a shrink that it missed; then put the rows back or declare it with the commit trailer.
- A valid file that is nested too deeply for Python's parser (a generated sum of 3,000 terms, a chain of 3,000 `elif`) is reported as unparsable, with its name. It ended every gate that read it, and the whole code audit, with a `RecursionError` that named no file. Nothing to do.
- **Behaviour change**: the gates that follow Python's scoping (`unsafe_deserialization`, `naive_utcnow`, `stdlib_json_ban`, `module_reload_safety`, `wallclock_test_waits`, `hardcoded_seed_in_library`, `swallowed_exceptions`, `systemexit_in_library`) know `global` and `nonlocal`: a function that says `global torch` and then `import torch` (or `torch = _t`) binds the name of the module. Below a `torch = None` that keeps the place, `torch.load(path)` was no finding. What to do: fix the finding or accept it as any other.
- `api_floor`, `env_flag_parsing` and `signal_zero_probe` accept more ways to leave a block early: `pytest.xfail`, `pytest.fail`, `self.fail`, `os._exit`, `os.abort`, and an `if`/`else` that leaves on both sides. `import tomllib` below `if sys.version_info < (3, 11): pytest.xfail(...)` was reported as newer than the floor. Nothing to do.
- A refresh of a baseline that holds no reasons (a list of keys, or `{key: count}`) no longer writes a blank note for each entry that it keeps: `findings_ratchet` accepted such a file before the refresh and refused it afterwards. An entry that was accepted without a reason is written without a `note`; a note that somebody left blank stays blank, and `"note": null` reads as a blank one.
- A mistyped `PY_CI_SHARED_GIT_TIMEOUT_S` (`60s`, `2m`, `0`) is an error that names the variable. The corpus took it for a machine without git and walked the folder, so every gate also judged the files that git ignores, and said nothing about the variable.
- **Behaviour change**: `stub_signature_parity` finds the real function when its root is the tests folder alone, which is how every known caller wires it. It used to look among the scanned files only, so it judged next to nothing and passed. The function is now looked up in the project around the tests (the nearest folder with a `.git`, else with a packaging file), also through a re-export, a star import, a module that another module imported, a `def` below `if` or `try`, and a base class; `package_roots` names further folders that imports start from. The stub is the function that its name means where the patch stands, not the last `def` of that name in the file, and a stub with `**kwargs` is fine when every caller passes the parameter by keyword. `min_judged` is a floor for the stubs that lead to a function, and the PASS says how many did. What to do: give a reported stub the missing parameter (or `**kwargs`), or refresh the baseline, and set `min_judged`.
- **Behaviour change**: the code audit's `stale_test_spy_arity` reads every way to put a function of the test file in the place of a production function (`new=`, `patch.object`, `monkeypatch.setattr`, a lambda), not only `patch(..., side_effect=name)`. It compares the spy with the calls that look the name up where the patch puts it, and the spy is the one that the name means there, not the last `def` of that name in the file. Its root has to hold the production code: over the tests alone it reports nothing, as before. What to do: give a reported spy the missing parameter, and refresh the code audit's baseline when an entry is gone.
- **Behaviour change**: a gate that knows a function by its name also knows a wrapper that a file imports under that name (`from ._jit import cached_njit as njit`), and each target of a name that is imported twice (`try: from numba import njit` / `except ImportError: from ._compat import noop as njit`). Only the last target counted. What to do: treat a new finding as one of the plain form.
- **Behaviour change**: `njit_fastmath_nan` and `njit_unsupported_calls` judge the kernels of a module that falls back to another `njit` (`try: from numba import njit` / `except ImportError: from ._fallback import njit`), of which they saw none, and functions compiled through `fast = njit(...)`, `functools.partial(njit, ...)`, `njit(...)(plain)` and `**OPTIONS`. What to do: treat a new finding as one of the plain form.
- **Behaviour change**: `njit_fastmath_nan` also reports `a[i] != a[i]`, `x == x` and the reducers that skip NaN (`np.nansum`, `np.nanmax`) under full fastmath, which compiles the test for NaN away. What to do: use a NaN-safe flag set.
- **Behaviour change**: `gpu_timing_sync` accepts `z.get()`, `float(z)`, `int(z)` and `bool(z)` of a cupy value as the end of a timed region: they copy to the host and wait for the device. Nothing to do.
- `gpu_timing_sync` and `cuda_device_idioms` know cupy that a project module hands on (`from ._facade import cupy`). `find_unsynchronized_gpu_timings` takes a single path as well as a list.
- **Behaviour change**: `cuda_fallback_logged` has a second rule, `cuda-fallback-logged-below-warning`: the device work fails, the host code below runs instead and only a DEBUG or INFO line says so. `quiet_log_is_silent=True` treats every log line below WARNING as silence. What to do: log the fallback at WARNING, or refresh the baseline.
- **Behaviour change**: `cuda_fallback_logged` no longer takes a logarithm (`np.log(p)`, `log_loss(...)`) for a log line, and judges `except*`, `contextlib.suppress`, a `*_cupy` function and cupy that a project module hands on. What to do: treat a new finding as one of the plain form.
- **Behaviour change**: `cuda_launch_geometry` no longer calls a block size a literal when its name changes (`b *= 2`, a loop, a parameter), `cuda_coalesced_reads` no longer takes an array that the kernel declares itself for global memory, and `cuda_warp_intrinsics` and `cuda_barrier_divergence` know `int tid; tid = threadIdx.x;` and `#define TID threadIdx.x`. What to do: refresh a baseline that still lists the vanished findings.
- **Behaviour change**: in `cuda_memory_share_gates` a `# share-ok:` marker on a statement inside `async for`, `async with` or `match` no longer covers the whole block. What to do: put the marker on the line it is for.
- `safe_precommit` closes the gaps that two runs in one checkout left: runs that move files at the same moment take turns and never move an index version over a saved change; `git commit <paths>` is refused like `git commit -a` when it names a file whose change was out, also when the other run ended just before the hook started; a file saved with only a part of its unstaged change is kept beside the merged one and named; `--restore` does not write a change twice into a file with repeated lines; and the banner prints a line for PowerShell when the path of Python has a space.
- `bump_pin` keeps what stands behind a ref (the `,` of a flow mapping, the `;` of a shell line), leaves the tag of another source alone, moves entries in braces and `# frozen:` comments, names a file it cannot read, write or parse afterwards and goes on with the others, and names a pre-commit entry in a spelling it does not change.
- `wrap_prepush_hooks` no longer writes invalid YAML for a hook in braces or for `entry :`, keeps two spaces inside quotes, quotes an id with a space, and reads the result again before it keeps an edit.
- `install_safe_hook` asks for a `pre-commit` hook only when the configuration uses one, and an odd entry of `.pre-commit-config.yaml` no longer ends `py-ci-shared run-all` with a traceback. `stale_baseline_sweep --output` makes the folder of the report before the first consumer.
- `sync_and_push` finishes a merge that deletes a file, or that brings more files than fit into one command line, after a hook has rewritten something; and when the line-ending hook rewrote a committed file it stops at once and names the file, since the push takes the commit and every retry failed in the same way.
- `embedded_postgres.fetch`: of two processes that need the binaries at once, one downloads and the other waits; the cache names its version, so another version replaces it, as a whole or, while a server runs from it, not at all; `fresh_database` returns a URI for a URI.
- `black_filtered_apply` keeps one-line statements and packed calls also where Black inserts a blank line nearby, and splits its first look into command lines that Windows can run.
- **Behaviour change** (code audit): the two `getattr` scanners no longer take a foreign class for a class of the tree that shares its name, or an annotated parameter for that class after the function has bound it again. `column_no_write_path` finds a write behind a comment, in another statement of the same function or module, or in a decorator, and reads a file in any declared encoding. A logger, a configuration object, a request parameter and a provider factory count under the name the file gives them, and a comment or `FOR UPDATE` no longer hides a count-then-fetch. Nothing to do; drop baseline lines that are reported stale.
- **Behaviour change** (code audit): fewer false findings from `async_primitive_reinit_per_call` (a primitive kept in a container or a conditional, a cached factory, `Event().wait()`), `count_then_fetch_same_table` (one row, another branch or database, a write between), the `getattr` scanners (`__setattr__`, `__getattr__`, a base named like its class) and `console_unicode` (a file or a buffer, streams already set up). Nothing to do.
- `record_field_flow` no longer crashes on a file that calls `getattr`, and follows a value through a name.
- **Behaviour change** (code audit): fewer false findings from `locals_globals_as_output` (writes that arrive), `docstring_names_a_caller_that_does_not_call` (denials, handed-over functions) and `late_binding_closure`, which now also sees closures stored inside a block or yielded. Nothing to do.
- `baseline_ratchet` reads the file that `_core.Baseline` writes, so a refresh by one no longer leaves the other unable to read it.
- The CI install gates know that `import pywt` needs `pywavelets`, and no longer take `unknown && 'a' || 'b'` in a workflow expression for `'b'`.
- **Behaviour change** (code audit): fewer false findings from `column_no_write_path`, `possibly_dead_import`, `comment_names_missing_symbol` and `guard_decidable_from_constants`; the command line exits with 2 when it finds no Python file, and a very long expression no longer ends the run. What to do: nothing, unless a job runs the command line over a folder without Python files; drop that step.
- **Behaviour change** (code audit): ten more scanners no longer report safe forms (guards, `subTest`, dotted names, `Args:` spellings, repeated calls, self-acting flags, unrelated classes); the credential pattern one now sees every spelling of `re.compile`. What to do: fix a pattern it now reports, or add it to your baseline.
- Fix: `identity_comparisons` no longer takes a lower-case class attribute read through an instance (`node.func`) for a string constant.
- Fix: `disposition_test_references` also reads paths under the folder that `tests_dir` names, not only `tests/`.
- Fix: the findings of a review round may be numbered `R4-1`; `audit_round_format` counts such an id as one.
- Fix: nine code-audit scanners' false positives and misses found in review (standard library constants, fake clocks, conditional names, changing loop conditions, `#` in an exemption reason).
- Fix: `effect_assertion_parity` asks per test whether the database driver is replaced, so one failing-`connect` test no longer discredits the others.
- Fix: `api_floor` lets an exit for an old Python guard only what the surviving versions have, and no longer takes own functions for new `str` or `Path` methods.
- Fix: `env_flag_parsing`, `entry_points_read_argv` and `hash_key_determinism` judge inner brackets, built messages, self-parsing commands and unpacked assignments correctly.
- **Behaviour change:** `tracker_summary_parity` also reads a `Disposition:` that follows other text in its line. What to do: with `check_states=True`, make such lines say the state the tracker says.
- **Behaviour change:** `oof_buffer_zero_init` judges any buffer filled at the validation rows, `hash_fed_by_array_copy` reports raw `.data` of an array, `ml_api_contracts` sees a parameter rebound before it is stored. What to do: fix the new findings.
- Fix: `import_time_global_side_effects(imported_by=...)` works with a root inside packages, and `import_side_effects` skips the `__main__` block.
- **Behaviour change:** `patch_target_read_at_call` also reports a patch with `raising=False` or `create=True` of a name the module does not have. What to do: patch where the code now is, or mark the line `# audit-exempt: patch_target_read_at_call -- <reason>`.
- **Behaviour change:** `import_time_global_side_effects(imported_by=...)` also reports a module-level write that hides a GPU (`*_VISIBLE_DEVICES`, `*DISABLE_GPU`, `NUMBA_DISABLE_*`). What to do: move it under `__main__`.
- **Behaviour change:** new code audit scanner `typeerror_retry_with_fewer_arguments`: a call repeated with fewer arguments after `except TypeError`. What to do: decide by signature, or mark the handler `# audit-exempt: typeerror_retry_with_fewer_arguments -- <reason>`.
- New gate `scan_without_floor`: a test that walks a folder for offenders and would pass when the folder is gone, with the helper `require_scanned`.
- Fix: a quoted `Disposition:` is no finding state, and a `**` glob in the settings fails on a folder that cannot be listed.
- `host_gate_lock` is tested with a fault and an interrupt at every file operation of `held()`. Nothing to do.
- `stale_source_citations` has an off-by-default rule `bare-line-citation` for "at line 612" with no file or name. Nothing to do.
- `llm_call_missing_max_tokens_cap` reads a cap passed through `**` and takes provider names per function. Nothing to do.
- `salted_hash_seed` parses only the files that name `hash`, several times faster on a large tree. Nothing to do.
- **Behaviour change:** `cuda_parity_test_shape` and `hardcoded_seed_in_library` also read `rng_seed` as a seed keyword. What to do: mark or fix a new finding.
- **Behaviour change:** `skip_as_pass.SKIP_DIRS` is `TOOLING_DIRS`, the folders that the gate scans. What to do: rename an import of it, if you have one.
- Copied helpers have one definition each, the shared word sets are in `_core/vocabulary.py`, and the drifted-copies gate allows nothing. Nothing to do.
- The CUDA gates share their kernel readers through internal modules, not through private names of each other. Nothing to do.
- **Behaviour change:** `tracked_secret_shapes` reads UTF-16 and UTF-32 files with a byte-order mark instead of counting them as binary. What to do: fix a new finding.
- **Behaviour change:** `sql_function_privileges` reports a migration that holds a NUL byte as not replayed. What to do: save the file without it.
- **Behaviour change:** `import_side_effects` and `sibling_floor_skew` fail on a folder they cannot list instead of passing. What to do: make it readable.
- **Behaviour change:** `ci_workflow_paths` checks a `working-directory:` that follows a `- run: |` block. What to do: fix a new finding.
- **Behaviour change**: the gate cache now holds the programs a gate looks up on `PATH` (clang-tidy, pg_ctl, git, bash, gh), so installing or removing one runs the gate again. Nothing to do.
- **Behaviour change**: `round_filing_problems` and `assert_rounds_filed` take `tracker=` for one tracker shared by all rounds, and `FIXED`, `BUILT`, `IMPLEMENTED`, `ACCEPTED`, `ACKNOWLEDGED`, `REFUTED` and `NOT REPRODUCED` now close a row. What to do: move a round this reports as finished under `implemented/`.
- `hash_key_determinism`: `sha256(data=json.dumps(x))` was taken for a request body and passed; it is reported now. Sort the keys of what it names.
- Python 3.9: `ci_markers` knows `fcntl` and the other platform modules on Windows, and `possibly_dead_import` finds the line of a name spelled in another Unicode form. Nothing to do.

- New gate `cors_exposed_headers` (additive, `find_unexposed_headers` / `assert_cors_headers_are_exposed`): a header the service sets and `CORSMiddleware` does not name in `expose_headers`, so a page on another origin reads it as missing.
- New gate `zero_is_not_unknown` (additive, `find_zeros_for_unknown` / `assert_zero_is_not_unknown`): `x.get("price", 0)` that is printed as it is, and a comment that says "0.0 means unpriced".
- New gate `predicate_reads_every_collection` (additive, `find_predicates_missing_a_collection` / `assert_predicates_read_every_collection`): a test whether an object is empty that leaves out a collection field of its class.
- New gate `banned_names_exist` (additive, `find_blind_greps` / `assert_guard_greps_tell_an_error` / `assert_banned_names_exist`): a guard whose `grep` passes when it could not read its target, and a forbidden name that exists nowhere.
- New gate `hook_script_runs` (additive, `recorded_commands` / `assert_release_covers_push`): runs the pre-push hook and the release script with stand-ins for the tools and compares the commands they start.
- New gate `flutter_gates_adopted` (additive, `assert_flutter_gates_are_run_or_declined`): the gates that fit a Flutter repository and that it neither runs nor declines. `registry.toml` says `applies_to` and `subject` for them.
- `dart_scanners.scan_tappable_semantics` takes `press_wrappers`: project widgets that build the gesture for others. Every use of one is checked like a bare `GestureDetector`.
- `dart_scanners.scan_source_text_assertions`: a test whose subject is the text says so above the line, `// the text is the subject: why`, and needs no baseline entry.
- `dart_doc_examples` leaves out `audits/` and generated Dart files; `disposition_test_references` accepts a Dart test file `test_*_test` and the gates of this package by name.
- `baseline_hygiene`: with a mapping `{key: what the scan says}` as `current_violations`, a note that only repeats the sentence of the scan is refused, also when the line number in it has moved.
- New module `answer_invariants` (additive): six assertions over the functions of a service that answers people. The language changes words only (`assert_same_answer_in_every_language`), all names of one thing get one answer (`assert_names_agree`), a category in a deciding table is read by the code (`assert_every_category_decides`), two states never read alike (`assert_states_are_told_apart`), requests with one cache key get one answer (`assert_equal_key_equal_answer`), and no typed text comes into a log line, a warning or an exception (`assert_input_never_logged`).
- New gate `payload_reader_parity` (additive, `payload_parity` / `assert_payload_is_read`): renders a document once for each value of its payload with that value changed, and names the values that change nothing and the keys the renderer asked for in vain.
- New gate `record_importer_invariants` (additive, `importer_problems` / `assert_importer_accounts_for_everything`): an importer never crashes on a damaged entry, never drops a fact without a note, and takes over nothing about another person.
- New gate `rendered_text` (additive, `unreadable_texts` / `assert_rendered_text_is_readable`): identifiers, words of the code, `None` and text of another language in a rendered HTML or Markdown document.
- New gate `check_scripts_do_not_write` (additive, `find_writing_checks` / `assert_check_scripts_do_not_write`): a script called `check...` under `tool`, `tools`, `scripts` or `.githooks`, shell or Python, that writes a tracked file outside of `--record`, `--refresh`, `--fix`, `--write` or `--update`. One such script recorded the interface of a server over the committed copy and compared the two afterwards. A target it cannot work out is counted in the note of the passing gate.

- New gate `container_builds_are_pinned` (additive, `find_unpinned_container_builds` / `assert_container_builds_are_pinned`): images without a digest, downloads without a checksum in the same instruction, git repositories without a commit, installs past the lock file, and a `wait*.sh` that waits for a version number instead of a commit. Packages of `apt` and `apk` are left alone.

- New gate `required_variables_are_called_required` (additive, `find_required_called_optional` / `assert_required_variables_are_called_required`): a variable that the start script of a Dockerfile demands, and that a README, an `.env.example` or the file of a hosting platform calls optional.

- New gate `script_portability` (additive, `find_unportable_scripts` / `assert_script_portability`): read from git and never from the disk. An existing repository repairs it with one line in `.gitattributes` and `git update-index --chmod=+x`.

- New gate `recorded_files_manifest` (additive, `find_recorded_file_problems` / `assert_recorded_files_are_current`): `fixtures.lock.json` beside recorded answers says which file mirrors a source, which was recorded at which commit, and which is a frozen case. A missing sibling repository raises `SiblingMissingError`.

- New gate `russian_agreement` (additive, `find_gender_faults`, `find_doubled_words` / `assert_russian_agrees`): needs `pymorphy3`, and fails without it.

- New gate `translation_contradictions` (additive, `find_contradicting_translations` / `assert_translations_agree`): "stronger" over «слабее», and terms a project lists.

- `disposition_test_references.find_closed_rows_without_a_test`, `guard_without_fixture.find_guards_never_seen_failing`, `test_partition_reachability.find_unstarted_browser_suites` and `stale_comment_age.assert_no_stale_todos(postponed=True)` (all additive): a closed tracker row without a test, a guard no test has seen failing, a browser suite nobody starts, and a comment that puts something off.

- New gate `command_parity` (additive, `find_command_differences` / `assert_command_parity`): `flutter build` with the flags of the Dockerfile in every script, `package.json` and document, and families of commands a project declares with the parts every copy needs.

- New gate `nginx_served_files` (additive, `find_nginx_serving_problems` / `assert_nginx_served_files`): `sub_filter` beside `gzip_static`, a long cache for a name without a hash, a cached `index.html` or `flutter_bootstrap.js`, and the address of the visitor in the log format, each with the inheritance of nginx.

- `ci_pin_version_skew` reads `requirements*.txt` in the root, `tool`, `tools`, `scripts` and `requirements/` too. A consumer whose requirements file lags behind its workflows now fails with `ci-pin-mixed`.

- `comment_repo_paths`: with `siblings={"backend": checkout}` a comment may name a document of another repository, with its name in front, and the path has to exist there.

- `docs_inventory_parity.find_list_drift` (additive): a list in a document against a folder, or against a list in a script.

- New gate `dart_library_reachability` (additive, `find_unreached_library_files` / `assert_library_files_are_reached`): a file under `lib/` that no entry of the app imports, exports or takes as a part. `reached_source_text` gives the text of the reached files for `arb_checks.find_dead_keys`, which otherwise counts a reader that nobody reads.

- New gate `flutter_project_files` (additive, `find_flutter_project_file_problems` / `assert_flutter_project_files`): an unused entry of `dev_dependencies`, the blue of the template or a `theme_color` that differs from the page in `web/manifest.json`, an `orientation` there without a reason, and the description `A new Flutter project.`.

- `skip_as_pass` also reports a check whose failure is only printed (`if flutter test; then echo OK; else echo WARNING; fi`), and in `pre-push` and `release-check*` a missing tool that is only printed. An existing baseline needs a line for each accepted one.

- New gate `hooks_check_what_is_pushed` (additive, `find_hooks_not_checking_what_is_pushed` / `assert_hooks_check_what_is_pushed`): an exit code lost in a pipe, a `pre-push` that checks the working tree and never compares it with the pushed commit, `--diff-filter=ACM` without `R`, and a variable that turns a check off for a release too.

- New gate `dart_untested_members` (additive, `find_untested_dart_members` / `assert_dart_members_are_tested`): public members with only zeros in `coverage/lcov.info`. It needs a run of `flutter test --coverage`, so it belongs to the check before a release.

- New gate `dart_doc_examples` (additive, `find_broken_dart_doc_examples` / `assert_dart_doc_examples_compile`): fenced `dart` blocks of documents and doc comments, compiled with `dart analyze`.

- New command `python -m py_ci_shared.dart_statement_deletion FILE TESTS... [--lines A-B]` (additive, `find_unnoticed_deletions`): which statements of a Dart file no test misses.

- `flutter_project_files`: with `held_versions={...}` a dependency that no file under `lib/` imports is a finding too, for a package that others depend on.

- **Behaviour change**: `dart_scanners.scan_hardcoded_ui_strings` also reports an English text in the default of a parameter or in a constant whose name ends in `Label`, `Message`, `Title`, `Text`, `Hint`, `Question` or `Html` (`this.loadMoreLabel = 'Load more'`). What to do: move the text into the catalogue of the app, or run the refresh of the baseline.

- New gate `process_metadata_comments` (additive, `find_process_metadata_comments` / `assert_process_metadata_comments`): comments, docstrings and `.arb` descriptions hold no calendar dates (one that is data stands in backticks), no numbers of findings that this repository's own `audits` folders declare, and no "owner report" or "audit finding 4". Measured on one Flutter app: 1343 places in 361 files, none after the clean-up. An existing repository starts with `baseline_path=`.

- `audit_round_format`: a report that lies both in its round and under `implemented/`, and a dated report directly in `audits/`, are findings.

- `dart_scanners.scan_tappable_semantics` accepts the role or the label announced by a project's own widget whose name ends in `Semantics` (`ControlSemantics(button: true, child: ...)` of flutter_app_core), not only by `Semantics` itself; `MergeSemantics`, `ExcludeSemantics` and `BlockSemantics` announce neither and still do not count. `link: true` counts as a role. A tooltip that repeats the label is no finding when the project's own tooltip widget passes `excludeFromSemantics: true` in its definition. The ink inside the definition of a verified `target_wrappers` widget needs no target around it. A considered exception a repository recorded only because of one of these becomes stale and is reported as such: remove it.

- **Behaviour change**: a `target_wrappers` widget that puts its child in a `Center` or an `Align` under the 24 by 24 minimum, and takes no press itself, is a finding and exempts nothing: the ink inside keeps its own size, so a press beside it is lost. What to do: put the constraint inside the ink (`InkWell(onTap: ..., child: ConstrainedBox(...))`) in the wrapper itself.

## 1.23.27

- New gate `cuda_hw_tuned_literals` (additive, `find_cuda_hw_tuned_literals` / `assert_cuda_hw_tuned_literals`): in modules that mention CUDA, four rules report numbers tuned on one card. `cuda-shared-bytes-literal`: a `*SMEM*`/`*SHARED*` name bound to 4 KB to 256 KB, or any expression folding to 49152 (a factor of a larger literal product, `48 * 1024 * 1024`, is not). `cuda-non-optin-shared-read`: a read of `MaxSharedMemoryPerBlock`/`sharedMemPerBlock` (48 KB on every card; dynamic shared memory up to `MaxSharedMemoryPerBlockOptin` needs the opt-in). `cuda-assumed-hardware`: a non-zero literal default for a device attribute, or an SM count / L2 size variable bound to a literal. `cuda-hw-ratio-literal`: a literal, or a `*PER_SM*`/`*WAVES*`/`*_SHARE` constant, multiplying or dividing an SM count or L2 size (also negated, as in the ceiling idiom `-(-BLOCKS_PER_SM * sms // n)`). Marker `# hw-ok: <reason>` (an empty reason does not suppress). Nothing to do for existing consumers.

## 1.23.26

- The code audit run in one process (`run_all(parallel=False)`, or when the free memory has no room for a pool) parses and walks the corpus once for all the scanners that look at one file at a time, instead of once per scanner. The corpus is cut into slices that fit the parse cache (`PY_CI_SHARED_PARSE_CACHE_MB`), every such scanner runs over a slice before the next is parsed, and the cache is emptied between slices. Scanners that summarise the whole corpus first (`comment_names_missing_symbol`, `getattr_unknown_attribute`, `lazy_log_assertion`, `stale_test_spy_arity`) get their summary slice by slice and then run as the others do. The findings are the same: `tests/test_code_audit_batched.py` runs every listed scanner both ways, and checks that each listed scanner is one plain loop over the files. Measured on mlframe (9928 files, a 128 MB cache): the same 47 scanners took 350 s sliced (340 s of CPU) against 3734 s one after another (3147 s of CPU), measured one after the other on the same host; peak memory of the audit test fell from 5.6 GB to 4.2 GB. A scanner that compares files (duplicate bodies, unused symbols, import cycles) is not sliced and runs over the whole corpus as before. Nothing to do.

## 1.23.25

- **Behaviour change**: `meta_test_utils._repo_symbols` now skips a `.py` file that cannot be read or parsed and logs it in the "could not be read" warning, as its code always intended. Before, `parse_source` raised `SourceParseError`/`SourceReadError`, which the handler did not catch, so one broken file made the call raise. What to do: nothing; a consumer with an unparsable `.py` file now gets the warning instead of a traceback.

- `meta_test_utils._repo_symbols` (behind `unbacked_audit_dispositions` and the audit-disposition meta tests) returns the same set but no longer parses every `.py` file in every pytest worker: the names of each file are remembered per `(path, mtime, size)` in `~/.cache/py-ci-shared/repo-symbols.json` (written atomically and merged between workers, versioned by `SCAN_VERSION`, only for files older than 3 s, so an edit is always noticed), and a file that has to be parsed is walked once with `node_index._walk` instead of three `nodes_of` index passes. Measurements, rejected options and the benchmark (`scripts/bench_repo_symbols.py`) are in `audits/implemented/2026-12-12/repo_symbols_cost.md`. **Behaviour change**: a new file under the user cache directory (`PY_CI_SHARED_SYMBOL_CACHE_DIR` moves it). Nothing to do; delete the file to force a full re-parse.

- `configs/consumers.toml` lists public repositories only (`pyutilz`, `llm_bench`, `claude-usage-notifier`). The private consumers were dropped: `consumer-pins`, `ci-health` and `corpus-drift` read their sources and runs through `CONSUMER_READ_TOKEN` and reported them red on every scheduled run for causes outside this repo. A private consumer comes back by adding a `private = true` block and the secret.

## 1.23.24

- New gate `cuda_memory_share_gates`: a device or host memory budget taken as a fraction of the card or of the free bytes (`free // 4`, `0.25 * total`) is reported; the budget is the bytes the operation needs plus a margin against the absolute free memory (`# share-ok: <reason>` marks a reviewed site).

- New gate `cuda_block_slack_declared`: a block-sizing call (`fit_items`, `pool_column_block`, `max_items`) in a function that sorts on the device must pass `slack=` for the sort scratch (`# slack-ok: <reason>`); removing a fraction without declaring the scratch ran a 100000 x 500 fit out of memory and aborted the process inside thrust.

## 1.23.23

- `scan_python` hands out lazy files (`LazyParsedFile`: tree and source are re-read through the parse cache on access) when the corpus would not fit the parse cache budget, so a gate no longer keeps every tree of the repository alive in its scan result; the price of a small budget is time, never a wrong answer.

- `comment_repo_paths` no longer keeps every tree and text in its scan result (about 1.4 GB on mlframe).

- Python 3.14, the interpreter the owner develops on, is a blocking leg of `self-ci.yml` and of the default `--pythons` of `release_local.py` (it was a preview leg of the CI matrix and absent from the local release run, so 3.14-only breaks such as the 23 red 41-T1 tests were found by hand). A release run now takes one more Python version (about 15-20 minutes with two workers).

## 1.23.22

- `checkout_resolution` leaves a virtual environment out of the copy it probes whatever the directory is called (a `pyvenv.cfg` inside), not only `.venv` and `venv`: a venv kept in a checkout as `.venv-311` or `env` made the copy 53 s against 9-13 s without it (dash_app_core). The probe sees the same first-party files.

- `effect_assertion_parity.build_import_map` and `find_unasserted_effects` parse and keep every module they reach with the cyclic collector paused (restored after, as `scan_python` and the code audit already do): the collector otherwise re-walks the trees just built. First call on the loaded host, alternated fresh processes, CPU seconds, identical map and findings: mlframe build 83.0 / 86.8 -> 53.7 / 51.9 (this and the `relative_to` change above), autopsia find 15.4 / 17.4 -> 10.9 / 10.8, glossum find 15.6 / 17.4 -> 9.2 / 8.7, mlframe find 20.6 / 21.8 -> 19.3 / 21.3 (none).

- `effect_assertion_parity.build_import_map` makes each path repo-relative once instead of twice per import edge: a test reaches hundreds of modules through its one level of transitivity, which made 314,217 `Path.relative_to` calls over mlframe (about 97 s of a 207 s profile; `relative_to` is 20 us a call on Python 3.14). First call over mlframe 73.4 / 74.3 -> 67.9 / 63.5 s CPU (alternated fresh processes, loaded host), the same 2,505-module map.

- `machine_specific_paths` searches a non-ASCII configuration file as UTF-8 bytes (`bytes.lower` and `bytes.find`, offsets mapped back to characters; a file with a lone surrogate or a letter that folds onto ASCII keeps the `str` route) and cuts a file into lines only when it has a candidate: over autopsia's 176 MB of JSON, YAML and scripts (158 MB of it non-ASCII) the configuration pass is 11.4 -> 9.0 s CPU (alternated, parse and read excluded) with the same 28,376 candidate offsets and the same findings.

- `host_load.wait_for_headroom` (and the `host_gate_lock` package copy) ends the wait for commit headroom when the free commit has not grown by `MIN_GAIN_BYTES` (256 MiB) for `STALL_S` (90 s): memory that other processes hold does not come back by waiting, and a gate that waited the whole 600 s on each run cost a push (five gates) about fifty minutes of idle time on a 16 GiB machine with 5 GiB free. A headroom that is growing keeps waiting up to the timeout, as before; the lock still runs the heavy gates one at a time.

## 1.23.21

- The pytest plugin no longer starts automatic xdist workers on a run with `--cov` and no `-n`: pytest-cov 6.x has already chosen its serial controller by then, and the run died with `INTERNALERROR: 'Central' object has no attribute 'configure_node'` (a pre-push hook such as `pytest tests/ --cov=src --cov-fail-under=95` failed on every push). A coverage run stays serial unless `-n` is passed. Nothing to do.
- `tests/test_deep_operator_chain_41_t1.py` no longer fails on Python 3.14 and 3.15 (23 red tests, never seen because the release matrix stops at 3.13): the interpreter's own parser overflows its C stack (`Stack overflow ... during compilation`) on a 30000-operand chain, and the test only recognised the older message (`during ast construction`) as that limit. The test now probes the longest chain the running interpreter parses from 30000, 20000, 10000, 5000 operands (20000 on 3.14 and 3.15, none on 3.12 and 3.13, where the parser cannot build the tree for even 3000 operands and the test still skips) and runs every gate on it; a new test pins that 3.14 and later reach at least 20000. Test change only; nothing to do.

- `code_audit.registry` starts its process pool only for a corpus of at least 64 KiB of Python source (`PY_CI_SHARED_AUDIT_POOL_MIN_BYTES` overrides it; `0` keeps the old always-a-pool behaviour): below that, the spawn of each worker (about 1.4 s of interpreter start and scanner imports) costs more than the scan, so the ~55 scanners run in the calling process. A two-file tree took 3.0 s wall (0.3 s CPU) through the pool and now takes under a second; `tests/test_code_audit_meta.py` ran 5 to 19 s per test and now 0.5 to 1.3 s, `tests/code_audit` plus the meta tests 1085 tests in 52 s. The findings and the `failed` map are the same on both paths (`tests/code_audit/test_pool_threshold.py`). Nothing to do.

- Test suite speed (no gate changes): `tests/test_sync_and_push.py` copies one bare origin with two clones per test instead of building it with a dozen git runs (71 s to 42-50 s, paired); `tests/test_mutation_teeth_sweep.py` shares one four-job sweep between its two concurrency tests and runs as one xdist group, so its module-scoped sweeps are computed once instead of once per worker; `tests/test_mutation_checkpoint.py` takes the interrupted sweep once for the two tests that resume it (119 s to 77 s). Same assertions. Nothing to do.

## 1.23.20

- The pre-push hooks (`mypy-platform-linux`, `mypy-platform-darwin`) and `release_local.py` now also run `mypy src/py_ci_shared --platform linux` and `--platform darwin` (one mypy cache per platform), because a Windows host's plain mypy run never type-checks a Linux or macOS branch: v1.23.19 was tagged with a red self-ci for `ctypes.WinDLL`, which the non-Windows ctypes stubs lack. `tests/test_mypy_platform_check.py` holds a fixture with an unguarded `ctypes.WinDLL` (both platform runs fail) and a `sys.platform == "win32"`-guarded one (both pass), checks the hooks and the release steps are the same commands, and checks that no module imports a Windows-only module at its top level. Both platform runs are clean on the current tree. Development tooling only; nothing to do for consumers.

- `cross_package_private_names` reads a module's imports and private attributes from the type index when the module spells no `TYPE_CHECKING` (only a guard needs the runtime-node walk): the social monorepo's tests 5.2 s to 3.5 s, production 1.1 s to 1.0 s CPU, parse warm; the same 0 and 106 findings. Nothing to do.

- `phantom_code_references` tokenizes a Python file for comment lines only when its text holds a backtick (the judged tokens are backticked) and asks for a file's import list only when it has one (autopsia 16.4 s to 14.5 s, glossum 15.2 s to 14.8 s CPU, parse warm; identical references: 0 and 15; an unparsable file is still reported). Nothing to do.

- `ci_install_covers_entry_imports` builds one `ModuleIndex` per distinct root list for the whole scan instead of two per entry of every workflow job (mlframe 30.8 s to 23.7 s, autopsia 6.6 s to 5.9 s CPU, parse warm; the same result: no gap on any tree). Nothing to do.

- `patch_target_read_at_call` builds the facts of a first-party module (a pass over each of its functions) the first time a patch needs them, not for every module of the package up front, and skips a test file whose text spells no `patch` (mlframe 22.9 s to 19.4 s CPU, autopsia and glossum within noise; identical findings: 0, 0 and 1). Nothing to do.

- `drifted_duplicate_literals` visits only the node types that can yield a site (the type index, in walk order), and `_core.node_index.docstring_ids` reads the docstring owners from that index and keeps its set per tree for every gate that asks (drifted_duplicate_literals, machine_specific_paths, destructive_tests_throwaway_only): mlframe `src` 12.8 s to 11.5 s, autopsia 2.7 s to 2.0 s, glossum 2.2 s to 1.8 s CPU, parse warm; identical groups (205, 1, 18 and 13). Nothing to do.

- `module_reload_safety.find_reloads_in_code` (production code) skips a file whose text spells neither `reload` nor `modules` and asks `reload_primitive` only of calls, assignments and deletes, the only node types a primitive is: mlframe `src` 15.1 s to 2.0 s, autopsia `autopsia` 1.7 s to 0.3 s CPU, parse warm; identical sites (6 and 0). Nothing to do.

- `cancellation_prone_moments` skips a module that holds no `+`/`-` expression or no power (sum) anywhere (a scope's own nodes are nodes of the tree) before it collects the own nodes of each scope: mlframe `src` / `tests` 11.1 / 15.2 s to 4.1 / 8.6 s CPU, autopsia `autopsia` 1.6 s to 0.3 s, parse warm; identical findings (7, 4, 0 and 0). Nothing to do.

- `effect_assertion_parity` searches for inspection helpers only in a module whose text spells `assert_` or an inspection name (3,974 of mlframe's 3,983 modules do not, and each of their 25,218 functions used to be walked), resolves a module's first-party imports against the file system only when an effect call has a bare-name base, and reads the import graph through a new `_core.node_index.import_statements` (statement blocks only) instead of building the whole per-type node index of every module: mlframe build 52.3 s to 45.8 s and find 17.7 s to 10.2 s, autopsia 17.3 / 8.8 s to 9.0 / 5.0 s CPU (glossum within noise); the same import map and findings on all three trees. Nothing to do.

- `host_load` passes mypy on Linux and macOS (the Windows-only `ctypes.WinDLL` call is marked), which kept self-ci red for v1.23.19. Nothing to do.

## 1.23.19

- `secret_assertion_operands` takes each scope's own nodes from the shared scope index (`iter_scopes`) and collects a scope's bindings once instead of walking the scope again in every round of the taint fixed point and once more for its assertions (mlframe `tests` 8.4 s to 7.3 s, autopsia `autopsia` / `tests` 2.0 / 2.2 s to 1.5 / 1.7 s CPU, parse warm; identical findings, none on any real tree: the positives are the 54 unit cases). Nothing to do.

- `drifted_duplicate_functions` computes the display path of a function (`_under_roots`) only for the members of a reported group, not for every module-level function of the tree (mlframe `src` 6.4 s to 4.7 s, autopsia `tests` 7.9 s to 1.5 s CPU, parse warm; identical groups: 18, 189, 23, 68, 10 and 38). Nothing to do.

- `import_side_effects.find_import_time_env_mutations` skips a file that spells none of `environ`, `putenv`, `unsetenv` (an import-time env write names one under any alias): mlframe `tests` 2.5 s to 1.8 s, autopsia `tests` 0.8 s to 0.5 s CPU, parse warm; identical keys (0 and 4). Nothing to do.

- `nondiscriminating_shapes._late_skip` looks for a `pytest.skip` call first and returns when the test has none (almost every test), builds the computing-statement list only then, and builds the whole parent table only for a skip that can still decide the verdict: mlframe `tests` 38.4 s to 29.6 s, autopsia `tests` 11.9 s to 9.6 s, glossum `tests` 8.5 s to 6.9 s CPU, parse warm; identical shapes (89, 26 and 115 tests). Nothing to do.

- `constant_fallback_cache_key` skips a file whose text has no `except` or none of the digest / cache-key name patterns (a finding is an except handler in a function whose name or decorator matches an unanchored pattern, so the file text matches it too): mlframe `src` / `tests` 14.5 / 17.3 s to 10.9 / 4.8 s CPU, autopsia `tests` 5.2 s to 1.4 s, parse warm; identical findings (0, 1 and 2). Nothing to do.

- `latched_availability_flags` skips a file with no `except` keyword (both of its findings sit in a handler) before collecting any function's own scope: mlframe `src` / `tests` 26.8 / 32.2 s to 15.1 / 7.4 s CPU, autopsia `tests` 8.1 s to 1.7 s, parse warm; identical findings (6, 2 and 1). Nothing to do.

- `ci_install_covers_entry_imports` (through `_import_graph.ModuleIndex.is_sibling`) asks the "is this name a sibling script module" file-system question once per (directory, name) for the life of an index, not once per import statement (mlframe 62.9 / 47.9 s to 43.4 / 38.4 s CPU, autopsia 9.2 / 9.6 s to 7.6 / 9.1 s, two alternated rounds, parse warm; the same result: no gap on any of the three trees). Nothing to do.

- `code_audit.redundant_test_fit` judges a helper (cached? only literal data?) by walking its body only for the helper names a test actually calls, skips a file with fewer than two test functions (a finding needs two), and lists the tests through the tree index (mlframe `tests` 30.1 s to 26.4 s, autopsia `tests` 14.1 s to 4.6 s, glossum `tests` 6.1 s to 4.6 s CPU, parse warm; identical findings: 4,302, 425 and 1,023). Nothing to do.

- `unresolved_imports` collects a module's module-scope nodes once per tree (the dynamic-module test, the star-import sources and the bound names each walked them again): autopsia / mlframe / glossum 16.5 / 52.8 / 12.4 s to 10.2 / 33.8 / 10.0 s CPU, parse warm; identical findings (0, 23,445 and 1). Nothing to do.

- `lf_file_writes` looks for its candidate writes first (a text-mode `open`/`write_text` with no `newline=` and no `# lf-ok:` marker, from the `Call` bucket of the tree index) and builds its three per-tree tables (assignments, scopes, enclosing functions: a full pass over the tree each) only for a file that has one (mlframe `src` 7.5 s to 4.2 s, autopsia 4.7 s to 1.6 s, glossum 3.1 s to 0.6 s CPU, parse warm; identical findings: none on the real trees, 533 on a seeded 300-file corpus of flagged and clean writes). Nothing to do.

- `phantom_code_references` reads declarations, string constants, imports and docstring lines through the tree index and takes comment tokens from the shared `comment_tokens` cache (skipped for a source with no `#`) instead of five full walks and a tokenizer of its own per file (autopsia 26.4 s to 22.1 s CPU, glossum 22.8 s to 22.4 s, parse warm; identical references: 0 and 15). Nothing to do.

- `fail_open_handlers` builds its handler-to-try table once per tree from the index instead of walking every function's subtree for it (mlframe `src` / `tests` 21.4 / 34.3 s to 16.7 / 22.7 s CPU, parse warm; identical findings: 180 and 92 on mlframe, 19 and 6 on autopsia, 9 and 4 on glossum). Nothing to do.

- `lock_held_across_io.module_lock_names` (also read by `check_then_act_outside_lock`) finds the functions that take a lock from the with-statements collected once per tree and the parent table, instead of a walk of every function's subtree (a memoised node list per function, nested functions again under each enclosing one): mlframe `src` / `tests` 6.1 / 7.6 s to 2.7 / 3.5 s CPU, parse warm; identical findings and lock names. Nothing to do.

- `duplicate_function_body` counts a statement's nodes from the length of its memoised descendant list instead of iterating them, and it and `near_duplicate_function_body` list a module's functions from the tree index instead of testing every node (duplicate_function_body: mlframe `src` / `tests` 13.0 / 18.7 s to 10.9 / 13.6 s CPU; near_duplicate_function_body: 67.9 / 87.4 s to 62.5 / 73.0 s, the rest of its cost is the shingle comparison itself; identical findings: 22 / 1,020 and 6 / 84). Nothing to do.

- `default_via_or` builds its per-module tables (the parent/field table, the boolean-name and path-name sets, the list of `or` nodes) from the tree index and the per-type field table instead of three full walks, a node-list copy and `ast.iter_fields` per module (mlframe `src` 19.9 s to 12.9 s, autopsia `autopsia` 4.0 s to 2.3 s, glossum 3.8 s to 2.5 s CPU, parse warm; identical findings: 13, 162, 45, 64 and 70 of them on the real trees). Nothing to do.

- `getattr_unknown_attribute` collects the known attribute names, the in-tree classes, the dynamic-attribute classes and the three-argument `getattr` calls through the tree index (one bucket of `Attribute` nodes already holds every assignment target and read) instead of visiting every node four times (mlframe `src` / `tests` 8.5 / 13.2 s to 2.7 / 5.7 s CPU, parse warm; identical findings, 29 in mlframe tests). Nothing to do.

- `llm_call_archive_gate.assert_every_llm_call_is_archived` lists and reads the corpus once and hands the files to its three passes (they each listed and read it again, 2,754 parse calls for 918 files in glossum), and each pass skips a file whose text names none of the methods or classes it looks for (glossum 5.1 s to 2.9 s, mlframe `src` 16.8 s to 8.3 s, autopsia 7.4 s to 4.2 s CPU, parse warm; identical findings and message). Nothing to do.

- `probe_import_side_effects` and `assert_imports_have_no_side_effects` take an opt-in `isolate_batch=N` (with `isolate=True`): one interpreter probes N targets in turn and drops the first-party modules (`reset_prefixes`, default the targets' top-level packages) between them, so the interpreter start-up and the third-party imports are paid once per batch instead of once per module; the default stays one interpreter per target. Nothing to do.

- `reiterated_iterable_params` skips a file that spells none of `Iterable`, `Iterator`, `Generator` (every one-shot annotation does, under any alias or as a string), mlframe `src` 14.6 s to 2.5 s CPU, parse warm; identical findings. Nothing to do.

- `module_state_test_reset` walks a file's functions only for the module-level containers no test mentions (a mentioned container cannot be a finding), mlframe `src` 17.6 s to 6.4 s CPU, parse warm; the same 24 findings. Nothing to do.

- `ImportAliases.from_tree(..., scoped=True)` reads the tree's shared parent table (`node_index.parent_map`) instead of building its own for every file, `systemexit_in_library` finds the imported names through the tree index (and looks for module attributes only in a module that imports a module), and `inert_patch_targets` collects its `getattr` sentinels only from a file that spells `getattr` (swallowed_exceptions: mlframe `src` / `tests` 22.5 / 28.9 s to 16.2 / 22.5 s CPU; systemexit_in_library: mlframe `tests` 3.4 s to 1.8 s; identical findings: 1, 32 and 54 swallowed-exception findings on mlframe, autopsia and glossum). Nothing to do.

- `stub_signature_parity` skips a file that spells neither `setattr` nor `patch` (every patch site does) instead of visiting each of its calls (mlframe `src` / `tests`: 15.0 / 17.6 s to 6.6 / 8.3 s CPU, parse warm; identical findings). Nothing to do.

- `duplicate_test_body` dumps a test body (`ast.dump`) only when another test of its scope has the same kind of def, decorator count and statement types, and not at all for a scope with fewer than two tests (mlframe `tests` 21.2 s to 3.5 s, autopsia `tests` 4.8 s to 1.6 s CPU, parse warm; identical findings). Nothing to do.

- `runtime_registry_mutation` collects the import-time helpers only when the tree has a registry, looks them up by function name instead of testing every helper for every function, and analyses only a file that spells a registry name (mlframe `src` / `tests`: 50.3 / 87.0 s to 1.9 / 2.2 s CPU, parse warm; the same 3 and 6 writes). Nothing to do.

- `persisted_negative_probe` skips a file whose lower-cased text spells none of the hardware-probe words (`cupy`, `cuda`, `nvml`, `nvidia`, `gpu`, `device_count`, ...: a finding needs a try body that probes hardware) (mlframe `src` / `tests`: 11.0 / 12.8 s to 6.5 / 5.6 s CPU, parse warm; identical findings). Nothing to do.

- `clock_day_boundary` skips a file whose text spells none of its day words (`day`, `midnight`, `cursor`, `calendar`, `today`, `yesterday`, `tomorrow`, ...: a test is judged only when it speaks of days), mlframe `tests` 18.4 s to 3.1 s CPU, parse warm; identical findings on mlframe, autopsia and glossum. Nothing to do.

- `ml_api_contracts` runs each of its three rules only on a file that spells that rule's word (`best_iteration`, `argmax`, an estimator base class name) (mlframe `src` / `tests`: 10.8 / 12.1 s to 2.5 / 2.3 s CPU, parse warm; identical findings, 4 of them in mlframe's tests). Nothing to do.

- `ordinal_rank_scatter` skips a file that never spells `argsort`, `lexsort` or `argpartition` (every finding scatters through one) instead of cutting a source segment for every function of it (mlframe `src` / `tests`: 23.6 / 24.0 s to 6.7 / 2.4 s CPU, parse warm; identical findings on mlframe, autopsia and glossum, src and tests). Nothing to do.

- `meta_test_utils` lists the repository once for both the filename set and the symbol scan (`unbacked_audit_dispositions` walked it twice). Same sets. Nothing to do.

- `code_audit` scanners no longer open the extensionless files of a `.hypothesis` directory for a Python shebang (3,277 of autopsia's 3,356 extensionless files, once per scanner): the file walk of one scanner takes 0.34 / 0.38 s instead of 0.83 / 1.58 s CPU over autopsia, the same 3,466 files. Nothing to do.

- `_core.scopes` collects a scope's own nodes without a `child_nodes` call and list per node (the scope collection alone over mlframe's `src`, three alternated rounds: 9.6 / 10.0 / 9.9 s to 7.1 / 7.9 / 8.1 s CPU, the same 4,504,750 nodes), and `vacuous_loop_assertions`, `unresolved_imports` and `ci_install_covers_entry_imports` resolve paths through `resolve_cached` (the first resolved the repository root again for every file: 26.0 / 28.4 s to 20.1 / 19.1 s CPU over mlframe's `src`, the same 42 findings). Nothing to do.

- `comment_repo_paths` does not tokenize a Python file that has no `#` (the tokenizer was 65-80% of the gate's run; such a file has no comment token and its tree already parsed; mlframe `tests` 20.3 s to 18.3 s, autopsia `tests` 5.8 s to 5.0 s, glossum `tests` 5.6 s to 4.2 s CPU, parse warm, so a small gain where the corpus is mostly commented). Identical findings (11, 3, 47 and 55). Nothing to do.

- `effect_assertion_parity.build_import_map` computes a module's own import edges (and parses its file) the first time a test reaches that module instead of for every module under each of its dotted names (autopsia 29.0 to 28.1 s, mlframe 106.9 to 88.1 s, glossum 19.8 to 15.6 s CPU, parse cold; the same map). Nothing to do.

- `tracker_summary_parity` keys its round-heading cache on one `os.scandir` listing of the dated round directories (modification time and size come with the listing) instead of `round_files` plus a `stat` per file, which every tracker of a repository (124 of them, ~3,000 round files, in autopsia) paid again; an edit, an added or a removed round file still invalidates the entry (22.9 / 31.8 s to 11.7 / 14.4 s CPU, the same problems). Nothing to do.

- `doc_identifier_parity` builds the corpus's word set by splitting its UTF-8 bytes at the ASCII separators (a C-speed translate and split; only the distinct pieces with a non-ASCII character go through the regular expression) and answers a token made of word characters from the few megabytes of distinct words instead of a substring search of the whole corpus, which also keeps such a run out of the process pool (mlframe: 18.0 / 18.3 s to 15.5 / 13.4 s parent CPU, wall 23.5 / 32.0 s to 19.9 / 16.7 s; the same 742 problems). Nothing to do.

- `source_text_claims` walks each statement of a scope once per file: `_path_names` (run by every caller of a scope) and the name analyses of a body now share one list per statement, and a body's node list is those lists joined in the order `_walk_scope` yields them (26.5 / 27.7 s to 17.6 / 20.7 s CPU over mlframe's `tests`, 6,861 files, parse warm, alternated; the same claims). Nothing to do.

- `tracked_secret_shapes` finds the blobs that can hold a match with `git grep --cached -F` for the text each shape must contain (`required_literal`, read from the pattern: `sk-or-v1-` for `sk-or-v1-[0-9a-f]{32,}`), reads only those blobs, and counts the binary (NUL in the first 8000 bytes), over-size and unreadable ones from `git cat-file --batch-check` and a NUL grep exactly as the full read counts them; a shape with a group, an alternation or no text of 3 characters falls back to reading every blob (autopsia, 37,000 files: 70 s to 10 s with its two shapes; the same findings and the same counters on autopsia, mlframe and glossum, with the configured shapes and with positives-producing ones). Nothing to do.

- `committed_line_endings` asks `git grep --cached` which index blobs hold a CR byte and runs `git ls-files --eol` (it stats every worktree file: 27 to 51 s on 37,000 files) and the blob read only for those, then counts the `min_files` floor from `git check-attr` and a NUL-byte grep; it falls back to the full read when git cannot answer, a path is conflicted, or most files hold a CR. Same findings (a blob without a CR cannot be one) and the same examined-file count on autopsia (11,662), mlframe (12,106) and glossum (3,141). Nothing to do.

- Tests only: nested test repositories get a git identity and test hooks are executable, so the suite passes on a CI runner. Nothing to do.

## 1.23.18

- `unresolved_module_attributes` resolves each file's path once through `resolve_cached` (it resolved it three times) and asks for each directory's `__init__.py` once per scan (42.9 s to 29.3 s CPU over autopsia's package, bench and tests, parse warm; identical findings). Nothing to do.

- `code_audit.claimed_invariants` answers "is this name in the test corpus" from the corpus's words first (one set lookup) and falls back to the substring search once per name that is no whole word, instead of scanning megabytes of tests for each of 1,625 distinct names (17.6 s to 10.5 s CPU over autopsia's `autopsia` and `bench`, parse warm, 13 identical findings). Nothing to do.

- `hardcoded_seed_in_library` finds its scopes through a new `_core.node_index.block_children` (the statements of a node's `body`/`orelse`/`finalbody`/`handlers`/`cases`) instead of visiting every expression node (20.3 s to 15.4 s CPU over mlframe's `src`, parse warm), `function_complexity` uses it too, and `ImportAliases` reads children through `child_nodes` instead of `ast.iter_child_nodes`. Same findings. Nothing to do.

- `function_complexity` finds the def lines of a file by visiting statement blocks only (9.9 s to 1.3 s CPU over mlframe's `src`), and `_core.scopes` reads children through `node_index.child_nodes` instead of `ast.iter_child_nodes` (the complexity measurement 12.7 s to 10.8 s); the complexities and keys are identical. Nothing to do.

- `single_shot_timing_assertion` reads a file only when its text spells a measurement (`time`, `bench`, `best_of`, `min_of`, `repeat`, a `*_seconds`/`*_elapsed`/`*_duration_s` name, a configured timer or helper) and a test function only when its own lines do or call a local alias of a timer, and looks for timing helpers only in a module that calls a timer (36 s to 25 s CPU over mlframe's `tests`, parse warm; same findings). Nothing to do.

- `order_losing_filters` does not walk a file whose text never spells `iloc`, `take` or `gather` (a finding needs a positional selection); same findings. Nothing to do.

- `loop_invariant_cast` skips a module or function that holds no loop (both rules need an enclosing loop) and builds a function's parent table and name table only when it has a recognised cast or heavy call (33 s to 17.6 s CPU over mlframe's `src` with `heavy=True`, same findings). Nothing to do.

- `api_floor` makes its vermin result directory once per process, keys each file from the shared bytes cache and resolves paths through `resolve_cached`, instead of a `mkdir`, a second file read and two `Path.resolve()` calls per file (12.3 s to 4.3 s CPU over mlframe's `src`, same findings). Nothing to do.

- `numba_seed_range` reads the calls of a file from the tree's node index and builds its scope tables only for a file that has a seeding call, instead of walking every node of each file that mentions "seed" (28 s to 8 s CPU over mlframe's `src`, same findings, parse warm). Nothing to do.

- `code_audit._base._read_src_lines` reads a file through the shared bytes cache the parse uses instead of a second `read_text`, so each worker of the pool opens a file once (25 s of one mlframe run was that second open). Same lines. Nothing to do.

- `machine_specific_paths` finds the lines of a configuration file that can hold a path with `str.find` over the lower-cased text instead of running its case-insensitive alternation at every character (17.6 s of 43 s over autopsia's 176 MB of JSON, YAML and scripts); a text that holds a character `re.IGNORECASE` folds onto an ASCII letter, or whose lower-cased form changes length, still uses the expression. Same findings. Nothing to do.

- `drifted_duplicate_functions` renders the canonical body of a function only when another module-level function shares its name and parameters, instead of rendering every function of the tree first (the gate took 14.8 s on mlframe). Same groups, same similarities. Nothing to do.

- The code-audit run no longer hashes, reads and parses its tree twice over. The result memo's key (`code_audit/_scan_cache.py`) walks the tree with `os.scandir` instead of `os.walk` plus a `Path` and a `stat` per file, reads each file through the shared bytes cache (so the parse that follows finds it in memory) and keeps the digests of settled files in `file-digests.json` beside the memo, so a fresh process hashes only files that changed (the signature of mlframe's tree and of this package took 13 s of a 25 s gate); the unparsable-file check parses with the collector paused, keeps no trees and runs in the parent while the worker pool scans; `_core.memory.total_memory_bytes` asks the OS once per process (the parse cache asked after every file, 6.5 s over 3,600 files). Same findings, same baselines. Nothing to do.

- Heavy gates are sized and queued by live machine load. `py_ci_shared.host_load` reads the Windows commit limit (the resource that exhausts first, not free RAM) and the busy cores when a run starts; `plan_workers` takes both, so a machine busy with other sessions gets fewer pytest workers. `py_ci_shared.host_gate_lock` is the host-wide FIFO lock (moved from autopsia's `scripts/host_gate_lock.py`, same queue directory) and takes `--min-headroom-gib N` to wait for commit headroom before the wrapped command starts. `py_ci_shared.sync_and_push` is the fetch, merge and push loop for a branch other sessions push to at the same time (a port of mlframe's `scripts/sync_and_push.sh`; it never resets, stashes or forces, and stops on a conflict). `py_ci_shared.wrap_prepush_hooks` puts a consumer's heavy pre-push hooks behind the lock (dry run by default) and offers `assert_pre_push_hooks_under_lock` for a consumer's meta test. The lock also ships as the standalone `host-gate-lock` package in `packages/host_gate_lock` (install it once per machine with `pip install -e`; a test keeps it byte for byte equal to the module), and the hooks run `python -m host_gate_lock`, so another session's `pip install` of an older py-ci-shared cannot take the lock away. The four are internal modules, not gates. `gate_integrity` reads through the lock wrapper (module form and autopsia's script form), so a hook queued behind it keeps its declared narrowings and its completion check instead of disappearing from both. Nothing to do.

## 1.23.17

- Gates first shipped here, carried from the unpublished tags v1.23.12 to v1.23.16 (their Release runs failed and no GitHub release exists, so v1.23.11 is the newest published release and these modules say 1.23.17 in `registry.toml`): `append_only_log_shrink`, `bump_pin`, `cuda_atomic_determinism`, `cuda_barrier_divergence`, `cuda_clang_tidy`, `cuda_const_restrict`, `cuda_device_idioms`, `cuda_fallback_logged`, `cuda_grid_caps`, `cuda_kernel_fp_types`, `cuda_ktc_residency`, `cuda_launch_bounds_literal`, `cuda_nvrtc_headers`, `cuda_offline_arch`, `cuda_optout_allocations`, `cuda_parity_test_shape`, `cuda_profile_records`, `cuda_tree_reduction_block`, `cuda_warp_intrinsics`, `cuda_wide_load_alignment`, `deprecated_docstring_without_warn`, `estimator_mixin_order`, `fit_at_test_module_import`, `global_write_via_reexport_alias`, `ktc_sweep_tolerances`, `numba_cuda_kernels`, `pandas_frame_copy_default`, `pytest_defaults_declared`, `required_call_kwargs`, `route_literal_after_catchall`, `sql_where_mixed_and_or`, `thread_lifecycle`, `tool_config_dead_entries`, `tracked_env_packages`, `unpruned_tree_walk`, `workflow_installs_pinned`. Their entries stay under those tags' headings below. Nothing to do.

- Faster gates on large trees, same findings (paired old-versus-new runs on one machine, CPU time): `_gate_report.line_has_marker` skips its comment scan on a line that does not hold the marker, and `machine_specific_paths` rejects a line that holds none of its rule markers before the five rule scans (the gate on autopsia's tree: 126.8 s to 44.1 s and 126.6 s to 37.0 s); `getattr_literal_on_known_dataclass` walks only the modules that name a known dataclass (31.9 s to 4.1 s); `unresolved_module_attributes` walks each scope once, not three times (88.7 s to 50.4 s); `claimed_invariants` builds its call map only for a symbol that needs it and joins the test corpus once (65.4 s to 14.9 s). The mutation harness and `stale_baseline_sweep` switch off the random-order plugin, and the dash, hypothesis, benchmark and anyio plugins and the py_ci_shared plugin only where nothing in the tree or its pytest configuration names them (or, for py_ci_shared, where no gates are declared), in nested runs: a one-test nested run starts in 2.4 s instead of 3.5 s, and a six-mutant sweep went from 53.2 s and 53.7 s to 42.4 s and 41.8 s with the same verdicts (`HARNESS_VERSION` 51). Nothing to do.

- More gates read less, same findings (paired old-versus-new runs, one process, CPU time unless noted): `secret_assertion_operands`, `standard_stream_restore`, `systemexit_in_library`, `spy_arity` and the `wall_clock_assertion`, `sleep_then_assert` and `deleted_attribute_read_unconditionally` scanners skip a file that cannot spell what they read (mlframe's tests: 35.5 s to 2.5 s for `secret_assertion_operands`, 10.3 s to 1.9 s for `standard_stream_restore`, 7.1 s to 1.2 s for `sleep_then_assert`); `committed_line_endings` does not read an index blob git already reports as `lf` or `none` (autopsia, wall: 29.2 s to 17.9 s); `module_reload_safety` builds import aliases only for the files it reads; `meta_test_utils.unbacked_audit_dispositions` answers a test-name citation from a sorted word index, not a scan of the corpus per citation (mlframe's audits: 155 s to 17.6 s); `single_shot_timing_assertion` looks for test functions under statements only; `unresolved_module_attributes` skips node types that cannot bind a name and the `hasattr` walk when no `hasattr` call exists; `machine_specific_paths` visits only the config lines that hold a rule marker. Nothing to do.

- Still more gates skip what they cannot fire on, same findings (paired old-versus-new runs, one process, CPU time, warm): `stdlib_json_ban`, `no_xfail_to_defer`, `env_write_restore`, `atomic_write_staging`, `hash_key_determinism`, `cuda_kernel_pointer_types`, `cuda_kernel_integer_width`, `id_keyed_cache_validates_identity`, `lf_file_writes`, `hardcoded_seed_in_library`, `readme_env_var_parity`, `wallclock_test_waits`, `predictable_tmp_path`, `naive_utcnow`, `wrapper_protocol_parity`, `numba_seed_range`, `unsafe_deserialization` and `connect_error_echo` skip a file whose text spells none of the words their findings need (mlframe: `predictable_tmp_path` 40.0 s to 1.6 s, `env_write_restore` 33.2 s to 5.3 s, `atomic_write_staging` 31.4 s to 6.2 s, `hash_key_determinism` 28.5 s to 3.1 s, `wallclock_test_waits` 5.4 s to 1.3 s); `stale_source_citations` runs its patterns only on strings that hold `.py:`; `unread_function_params` descends through statements only (9.1 s to 2.0 s on mlframe's `src`); `possibly_unbound_local` keeps the names a node binds per node. Nothing to do.

- `_core.scan.scan_python` parses the corpus with the cyclic garbage collector paused and restores its state afterwards: an AST is a large acyclic graph that the collector kept re-walking, and a cold scan of 3607 source files takes 12.5 s CPU instead of 18.1 s (alternated runs in one process). Every gate that scans a tree cold gets it; findings do not change. Nothing to do.

## 1.23.16

- `doc_identifier_parity` checks each distinct backticked token against the corpus once, in two passes; large batches run in a process pool over one shared-memory copy of the corpus. The autopsia identifier gate went from 588.5 s to 74.1 s with the same answers.
- `release_guard.py prepare --check` no longer refuses the tag its own commit carries when that tag is ANNOTATED: `git ls-remote refs/tags/<tag>` lists an annotated tag's own object, not the commit it points to, so the release run verifying `v1.23.13`, `v1.23.14` and `v1.23.15` found `HEAD` missing from the tag's targets and stopped with "already exists on origin: another session prepared that version". The check now also reads the peeled `refs/tags/<tag>^{}` line (tests: `tests/test_release_version.py::test_the_release_run_may_verify_the_tag_its_own_commit_carries`, both tag kinds). Nothing to do.

- Added `pandas_frame_copy_default`: lists `pandas.DataFrame(data, ...)` calls over existing arrays without `copy=` (pandas 3 copies them; at a multi-GB frame that doubles a step's peak memory). Advisory by default, `advisory=False` fails or ratchets with `baseline_path`; `# copy-ok: <reason>` suppresses.

- Three new code_audit scanners, each a meta-test for a defect class that reached a mlframe commit (`code_audit/unread_declared_field.py`, `code_audit/salted_hash_seed.py`, `code_audit/optional_dep_test_import.py`): a public dataclass field that no code reads as `.name`, a builtin `hash()` feeding a random seed (salted per process, so a seeded result changes on every run), and a test module importing `lightning` at module level without an earlier `importorskip`. Each one is reported as P2 and can be suppressed on one line with a reasoned `# audit-exempt:` marker. Nothing to do; a consumer that runs the whole registry sees the new findings.

- `audit_disposition_parity.find_unsupported_dispositions` takes `require_test_citation=True`: a `Disposition: FIXED` line must name a test file (`tests/...py` or `test_*.py`) and that file must exist. Off by default, so a consumer opts in once its FIXED lines cite their tests. Nothing to do until you opt in.

- The on-disk memo of a full code-audit run (`code_audit/_scan_cache.py`, `~/.cache/pyutilz-code-audit`) is keyed on the CONTENT of the scanned tree and of the whole `py_ci_shared` package, not on modification times and not only on `code_audit/`. A fresh checkout, where every mtime is new, now hits an entry that an earlier run of the same files wrote, so a CI job can restore the directory (`actions/cache`) and skip a scan that took minutes on a large repo; a change to `_core` or any other gate module now invalidates it, which the old key missed. The first run after the upgrade scans once. Nothing to do.

- `assert_entry_imports_without_extras` starts its entries concurrently (new keyword `workers`, default the CPU count capped at 4) instead of one after another; the failures are still reported in the order of the entries and the per-entry timeout is unchanged. mlframe's core-only import test went from 177 s to 43 s on the same 16 entries. Nothing to do.

- This repository's own ruff run now selects `ARG001` and `ARG002` for `src` (52-R12): four dead parameters were removed from private helpers (`import_cycles._events`, `module_reload_safety._conftest_fixtures`, `phantom_code_references._outside_head_verdict` and `_token_problem`), and the parameters that belong to a table, visitor, public or pytest-hook signature carry a reasoned `noqa` or a per-file ignore. `HARNESS_VERSION` moves to 49 because one `noqa` comment is part of the tracked mutation harness; no verdict changes. Nothing to do.

- Message wording (49-T10, 49-T11): `unparsed_listing` takes a `consequence` and ends with the fix, and `llm_call_archive_gate`, `marker_runner_coverage`, `meta_private_imports`, `pytest_markers` and `private_imports` build their "could not be parsed" text through it, so every such report names the count, the files and what to do (the phrase "could not be parsed" is unchanged); configuration errors print `<folder>/pyproject.toml` instead of the absolute path; `drifted_duplicate_functions` names each copy by its path under the scanned root. Nothing to do.

- `.github/dependabot.yml` gets a weekly grouped `pip` ecosystem for `.github/constraints`, so the exact pins of the reusable workflows and the scheduled reports receive update PRs (46-R18). Nothing to do.

- `code_audit` `credential_shaped_log_arg` no longer reports a name that carries a counting word next to `token`/`tokens` (`max_tokens`, `input_tokens`, `total_prompt_tokens`, `reasoning_tokens`, `end_token`, `token_count`): those are LLM counts or a text delimiter, not secrets. `auth_token`, `api_token`, `access_token` and a bare `token` are still reported. Nothing to do: a consumer that baselined such names sees them as stale entries after the pin bump and drops them with `--refresh-code-audit-baseline`.

- `ci_health` repeats a GitHub API request that got a transient 500, 502, 503 or 504, up to three tries with a growing pause (`with_retries`, applied by `default_api`), and `gh_api` now reads the HTTP status from `gh`'s error text, so one 502 no longer fails the whole daily health report. Nothing to do.

- `corpus_drift` records `guard_without_fixture` as a count of 0, not as an errored scan, for a consumer with no guard scripts (`EMPTY_IS_A_COUNT`); the gate's own `min_files` floor is unchanged. Nothing to do.

- `ci_workflow_timeout_gate` no longer caps a job-level `timeout-minutes` by default: the 120-minute default is gone (`DEFAULT_MAX_MINUTES` is now `None`), so a job may declare up to 359 minutes. A value of 360 or more is still reported, because it equals the platform default and bounds nothing, and a caller that wants a cap still passes `max_minutes`. Nothing to do: a consumer that passed `max_minutes` explicitly (for example 345) keeps working.

- New gate `pytest_defaults_declared` (`assert_pytest_defaults_declared`): a repo whose `[tool.pytest.ini_options] addopts` lacks `--durations=<n>` or `-p no:cacheprovider` is reported, or a repo with no pytest table at all. **Behaviour change**: a consumer that lacks those flags turns red on the next release. What to do: add `--durations=200 -p no:cacheprovider` to `addopts`.

- **Behaviour change**: a pytest run with no `-n` now gets its xdist worker count from free RAM, capped at the physical cores minus one, through the `py_ci_shared` pytest plugin (`_pytest_workers.plan_workers`). A run on a machine with little free memory, or on CI (`CI` set), stays serial as before. What to do: nothing if the suite passes serially; to keep a run serial or fix its count, pass `-n 0` or `-n N`, or set `PY_CI_SHARED_WORKERS=0` (or `=N`). `PY_CI_SHARED_WORKER_GIB` sets the per-worker memory estimate (1.5 GiB is a guess until measured).

- **Behaviour change** (audit 49-T3): the text-ratchet gates (`skip_as_pass`, `wallclock_test_waits`, `guard_without_fixture`, `git_child_env`, `dup_baseline_percent_key` and others built on `enforce_findings`) now fail with the whole report: header, one finding per line, guidance, and the real reason for a stale or unjustified entry (previously "0 new violation(s)"). A PASS prints its count as a note on its row. Exit codes are unchanged. What to do: nothing for a green consumer; for a red one, read the listed findings, and for a stale entry delete the named keys from the baseline file.
- **Behaviour change** (40-T6, `console_unicode`): the UTF-8 exemption is now structural: a module is exempt for a stream only when its AST has a live `sys.stdout.reconfigure(encoding=...)` (or `sys.stderr`) call. A comment, a string, a stderr-only reconfigure for stdout output, or a function nothing calls no longer exempts. The scanner also reads non-ASCII text in `print(...)` built with `+`, `%` or `.format`, in `sep=`/`end=`, and in `sys.stdout.write`, `click.echo` and `Console().print`. Print and logger output is matched to its stream (`file=sys.stderr` and logging are stderr). What to do: a module flagged now either adds `sys.stdout.reconfigure(encoding="utf-8")` at its entry point (or `sys.stderr` for stderr output), or replaces the non-ASCII text with ASCII, or waives it with an `audit-exempt` marker naming `console_unicode` plus a reason.

- **Behaviour change** (40-T5, `missing_network_timeout`): the scanner now resolves callees through the module's import aliases (`import requests as rq`, `from requests import Session`), judges a `requests.Session()` or `httpx.Client()` (including `async with ... as c`, `self.session`) built without `timeout=` and its method calls, and treats `timeout=None` as no timeout. A preconfigured client is now per function, not file-wide. What to do: a flagged session or client call that is reached only through a helper that sets the timeout elsewhere gets `timeout=` on the call or on the constructor; a call that really must wait forever is waived with an `audit-exempt` marker naming `missing_network_timeout` plus a reason.

- **Behaviour change** (40-T4, `credential_shaped_log_arg`): the scanner now also reads credential-shaped names inside f-strings, `.format`/`%` operands, string keys read by subscript or `.get("...")`, and `extra={...}` dict keys; the vocabulary adds `pwd`, `jwt`, `private_key`, `authorization`, plurals and camelCase (`apiKey`). A comment or an unrelated word within three lines no longer counts as a redaction hint; only a redaction in the call's own arguments or in a code assignment just above it does. What to do: a log call this now reports either passes the value through a redaction call, or the value is genuinely logged and should be redacted or waived with an `audit-exempt` marker naming `credential_shaped_log_arg` plus a reason.
- **Behaviour change** (40-T9, `wallclock_test_waits`): the AST rule is now the default (`python_mode="ast"`), so `from time import sleep` and other aliased waits are found, and a wait written inside a string literal no longer is. Keys are unchanged for a line that really calls `time.sleep`; keys for a line that only appears in a string literal drop out. What to do: run the gate. Each new key it reports must get a note in `tool/meta/baselines/wallclock_test_waits.json` (or the repo's baseline directory) saying why the wait is kept, and each recorded key the gate no longer finds is removed. To keep the old text rule for one repo, call the finder with `python_mode="text"`.

- **Behaviour change** (40-T8, `mutable_default`): the scanner now also flags a lambda default (`lambda x=[]: x`), a list, dict or set comprehension default, a list or set built by `*`/`+` (`[0] * 3`), `bytearray()`, and the numpy constructors `np.array`, `np.zeros`, `np.ones` and `np.empty` (also spelled `numpy.`). What to do: a flagged default is one shared object across calls; move it to `None` and build it in the body, or waive the line with `# audit-exempt: mutable_default -- <reason>`.

- **Behaviour change** (40-T7, `bare_except` and `broad_except_swallow`): a handler counts as re-raising only when its LAST top-level statement is a bare `raise`; a `raise` under an `if` or inside a nested `def` no longer exempts it. `except*` is checked, and a tuple or dotted form containing `BaseException` (`except (BaseException, ValueError):`, `except builtins.BaseException:`) is treated as bare. A conditional re-raise in an `except Exception:` that otherwise passes is a silent swallow. What to do: a flagged handler that re-raises only on one path must re-raise unconditionally at its end (move the `raise` to the last statement), or carry `# audit-exempt: bare_except -- <reason>` on the handler line.
- **Behaviour change** (40-T18, code_audit file walk): an extensionless file whose first line is a `python` shebang (`bin/deploy`, `#!/usr/bin/env python3`) is a Python source file for the code_audit scanners, as an upper-case `.PY` already was. A shell script with an extensionless name is not. What to do: fix or waive the findings the scanners now report in such scripts; `# <gate>-ok` markers apply as usual.

- **Behaviour change** (40-T20, `hardcoded_seed_in_library`): a seed written with `**` or `<<` (`random_state=2**5`), a numpy integer scalar (`np.int64(3)`), a string seed (`random.Random("abc")`) is judged as the literal seed it is, and the seed-parameter names `random_generator` and `generator` now make a function a seeded one (`rs` was already). What to do: pass the function's own seed on, or mark a deliberately fixed seed `# seed-ok: <reason>`.

- **Behaviour change** (40-T19, `systemexit_in_library`): in a library module (no `__main__` guard, not a `__main__.py`), an exit that runs at import time (module level, class body, or a lambda) and `os.abort()` are findings, whatever the name. Library modules are the modules that are not scripts or entry points. What to do: move the exit into `main()` and raise a normal exception from the module, or mark the line `# exit-ok: <reason>`.

- **Behaviour change** (40-T15, `env_flag_parsing`): an alias of `os.environ` or `os.getenv` (`from os import environ as E`) is read like the original, and `int(<env read>)` compared with a number (`int(os.getenv("FLAG", "0")) > 0`, `== 1`) is a hand-parsed flag. What to do: route the flag through the shared parser (`env_flag`), or list the variable in `allowed` with its reason.

- **Behaviour change** (40-T13, `lock_held_across_io`): the blocking call is judged by its real name through import aliases (`from urllib.request import urlopen as uo`), a lock built through an aliased constructor counts (`from threading import Lock as L2`), a subscripted lock family (`self._locks[k]`, and names ending `_locks`) counts, and `os.system`, `os.popen` and `aiohttp` are I/O. What to do: move the call out of the `with` block, or mark it `# lock-io-ok: <reason>`.

- **Behaviour change** (40-T12, `possibly_unbound_local`): a walrus behind `and`/`or` or in a conditional expression binds its name only on the path that evaluates it, and a `with` block that swallows its exception (`contextlib.suppress`, `pytest.raises`, `assertRaises`) leaves its bindings maybe-bound afterwards. What to do: bind the name before the block (`name = None`), or mark the read `# unbound-ok: <reason>`.

- **Behaviour change** (40-T11, `unsafe_deserialization`): a hash, verify or dump/save call before a pickle-family load exempts the load only when that call receives the loaded value (`req.body`, or a name assigned from it). An unrelated `store.save(req)`, `verify_user(req)`, `pickle.dumps(1)` or `sha256(b"x")` no longer exempts `pickle.loads(req.body)`. What to do: pass the loaded bytes to the verification, or add `# deserialize-ok: <reason>` to the load.
- **Behaviour change** (41-T2, `timezone_honest`): when ruff itself fails (a NUL byte, undecodable bytes, a crash), the gate now reports one `ruff could not complete the timezone check` problem instead of raising a traceback. The gate was already red in that case. What to do: nothing for a green consumer; a red one must fix or exclude the unreadable file.

- `default_via_or` (audit 41-T5): a `.get("a") or .get("b")` chain stays flagged, and a line carrying `# get-chain-ok: <reason>` (non-empty reason) clears only that line. The two string-ref chains in `_adoption_pins.py` and `sibling_floor_skew.py` carry the marker. Nothing to do for consumers: the flag is unchanged; the marker is new.

- `conceded_defect_pins` (audit 41-T7): a test whose def line or the comment lines above it carry `# comment-cites-ok: <reason>` (non-empty) is not listed; the concession words stay in the vocabulary. Nothing to do for consumers: the marker is new and the listing is unchanged for tests without it.

- Internal (46-T2): `release_guard prepare` accepts `--published` as `X.Y.Z` or `vX.Y.Z`; a verify re-run after the release is published compares against the release before it (wiring test added). Nothing to do for consumers.

- **Behaviour change** (47-T7, `configs/consumers.toml`): `finance` (private, hook-only, no pin) is now listed, so `consumer-pins` and `ci-health` check it and `adoption_matrix` reports its `unpinned-use` finding. Without `CONSUMER_READ_TOKEN` the private repo is skipped and `consumer-pins` fails on the skip unless it runs with allow-skipped-private. What to do: give the repo a token (the same secret as the other private consumers) or pin py-ci-shared in finance's dev dependencies.

- New tool `bump_pin` (audit 47-T8): `py-ci-shared tool bump_pin <ref> <checkout> [--write]` moves every py-ci-shared pin line of one consumer checkout (workflow `uses:`, `py-ci-shared-ref:` inputs, pre-commit `rev:`, requirements and pyproject URLs) to one ref. Dry run by default; it never writes outside the given checkout and does not follow symlinks. Nothing to do for consumers until they run it.

- **Behaviour change** (`ci_install_covers_entry_imports`): the generated core-only blocker now makes `importlib.util.find_spec` return `None` for every package it blocks, so an entry that probes with `find_spec(name) is not None` sees a blocked extra as absent instead of crashing the import. An entry whose probe now takes its fallback path runs that path, so it can turn red on a real core-only defect it used to hide. What to do: nothing for an entry that never probes; an entry whose probe now takes its fallback path must be checked for real: fix the fallback or add the extra to the install.

- Internal: `mlframe` is no longer in `configs/consumers.toml` (13 to 12 consumers, 5 to 4 corpus). `consumer-pins` no longer checks its pin, `ci-health` no longer reports it, and `corpus-drift` reports REPO-GONE for it until its baseline is reset: run `corpus-drift` with `accept: true` once. Nothing to do for consumers. `corpus-drift.yml` drops its dead `mlframe` worker special case.

- New gates: a CHANGELOG bullet is now part of adding a gate; `CLAUDE.md` and the `new-gate` closing message say so. Nothing to do for existing consumers.

- **Behaviour change** (47-T1, `adoption_matrix --grace-days N`, new, default 0): a fixed pin past `--allow-behind` is stale only once the oldest release it lacks is at least N days old. With the default nothing changes. What to do: to give owners a window after a release burst, pass `--grace-days 7` in `consumer-pins.yml`; without it, the release-count rule applies as before.

- **Behaviour change** (47-T3, `install_safe_hook`): refuses to patch a hook whose `INSTALL_PYTHON` cannot import `py_ci_shared.safe_precommit` and `pre_commit`, naming the interpreter and the fix; `safe_precommit` reports a missing `pre-commit` in one line instead of a traceback. Commits in a clone with a broken hook interpreter were already blocked; now the patch fails first. What to do: if `install_safe_hook` now exits 1, run `pre-commit install -f` from the project environment, then re-run it.

- **Behaviour change** (47-T7, `adoption_matrix`): a repo that imports py_ci_shared modules but pins no py-ci-shared now fails as `unpinned-use`. Nothing in the 11 repos on disk is affected today. What to do: pin py-ci-shared to a release in the repo's dev dependencies. The two other 47-T7 parts (adding `finance` to `configs/consumers.toml`, and a census of sibling repos not listed there) need the owner's decision and are not in this release.

- **Behaviour change** (47-T9, `adoption_matrix` pin-comment wording): the `ci-pin-comment-not-release` text no longer suggests `master <sha>`, which names a branch for a commit that may be several releases old. Enabling `--strict-pin-comments` in `consumer-pins.yml` is NOT part of this release. What to do: none; correct any `# vX.Y.Z` comment the message names.

- **Behaviour change** (47-T5, `adoption_sha_ref`): a pin to a workflow that does not declare `py-ci-shared-ref` at that SHA is no longer reported (it was a false warning). Only fewer warnings. What to do: nothing.

- `install_safe_hook --check` (47-T4, new) exits 1 when a clone's hook is not patched; `.pre-commit-hooks.yaml` has `py-ci-shared-hooks-patched` (stage `manual`) for it. Nothing to do for existing consumers.

- `adoption_sha_ref` (47-T6) takes positional repo roots like `adoption_matrix`, and `--resolve-in` defaults to the checkout the package runs from. Additive. Nothing to do for existing consumers.

- Consumer-pins report (47-T10): findings of one rule about one pinned ref are one line, listing every file that carries them. Only the text changes. Nothing to do for existing consumers.

- `ci_pin_version_skew` reports `ci-pin-installed-metadata-mismatch` when the imported module and the installed distribution metadata disagree (47-T13). Additive. What to do for a flagged clone: reinstall py-ci-shared.

- Unknown `[tool.py_ci_shared]` key errors list the valid keys and the `enable = [...]` form (47-T12). Message only. Nothing to do.

- README: new "Adopting in a new repo" section; the examples that tracked `@v1` or unpinned master now show a release pin (47-T11); `configs/pin_waivers.toml` no longer claims every pin is within tolerance (47-T2). Docs only. Nothing to do.

- **Behaviour change** (audit 2026-11-16 45-T2): the gates that tested `isinstance(node, ast.Try)` now also examine `try: ... except* X:` (PEP 654, `ast.TryStar`, 3.11+) through a shared `_core.ast_try.TRY_NODES`. Affected: `broad_except` (`scan_broad_except_swallows`), `skip_masking_except`, `silent_escalation`, `swallowed_exceptions`, `bare_except`, `retry_loops`, `mutable_defaults`, `raising_stub_swallowed`, `shielded_resource_release`, `asymmetric_except_siblings`, `unreachable_import_fallback`, `machine_dependent_test`, `signature_gated_kwargs`, `external_fact_tables`, `njit_twin_untested`, `numba_cuda_kernels`, `state_before_work`, `no_xfail_to_defer`, `vendored_internal_imports`, `constant_fallback_cache_key`, `env_write_restore`, `uncalled_functions`, `import_cycles`, `unresolved_imports` and others. A consumer on 3.11+ with `except*` handlers can see new findings (a swallow or a skip in an exception-group handler). What to do: on 3.11+, run the gates once; a new finding is either a real swallow to fix or a site to exempt with its marker (the same marker the gate already accepts for `except`), and a baseline entry for it is added with the baseline refresh.

- `python -m py_ci_shared.<gate>` entry modules call `_core.console.safe_stdio()` first: stdout and stderr are reconfigured to `backslashreplace`, so a finding whose text holds a character the console codepage lacks is printed as escapes instead of raising `UnicodeEncodeError` (which lost the finding and gave exit 1). Additive: only a run that crashed before now prints. Nothing to do for existing consumers.

- `pyproject.toml` advertises the Python versions self-ci runs blocking (3.9 to 3.13 and 3.15) as classifiers, the README states the supported range, and `tests/test_python_classifiers_match_ci.py` keeps them equal to the blocking matrix legs. Additive (metadata only). Nothing to do for existing consumers.

- Test-quality round 2026-11-16 (audit 44, test-only and additive): `mutation_teeth` (`HARNESS_VERSION` 46) runs a nested pytest with the sandbox's `src` first on `PYTHONPATH`, so py_ci_shared can mutate its own gates (44-T1); `pandas>=2.0` joins the `dev` extra (44-T6); `adoption_sha_ref.main()` and the multi-pin loop have tests (44-T7); the workflow tests fail a `.yaml` workflow (44-T2); the todo-hygiene test runs on a seeded tree, not on pyutilz (44-T3); `pytest.raises` sites name their message (44-T4); a test no longer asserts its own `sys.exit`, and the `FileNotFoundError`/`ConnectionRefusedError` narrowing replaces two broad `OSError`s (44-T4/T5). Nothing to do for existing consumers. The mutation cache of a consumer is invalidated once by the version bump (a verdict from 45 is not replayed).

- **Behaviour change** (40-T16, `fail_open_handlers` `finite_guarded_reject`): a guard `if isfinite(x) and x > thr:` whose body returns False/None/0, raises, breaks, or calls `.remove`/`.discard` now counts as a rejection that skips NaN/inf, so it is flagged like the `continue` form. What to do: fix each new finding by testing NaN/inf explicitly (reject them too, as `not isfinite(x) or ...`), or accept it in the baseline with a note.

- **Behaviour change** (gate false negatives of audit 2026-11-16, 40-T2/T3/T10/T14/T17/T18): these gates are stricter.
  (1) `skip_as_pass`, `wallclock_test_waits`, `git_child_env` and `guard_without_fixture` raise `CorpusError` when fewer than `min_files` (default 1) corpus files are read, so a wrong root no longer passes silently; `repo_hygiene.assert_repo_hygiene` reports a `workflows_dir` that does not exist. What to do: a repo that has none of the scanned files (no `tool/check*` guards, no test files) passes `min_files=0` to that gate's `find_*`/`assert_*` call; a `workflows_dir=` argument must name an existing directory.
  (2) `skip_as_pass` also reads `Skipping ...`, `SKIP: ...` and `skips ...` as skip messages; `sentinel_or_fallback` names `max_new_tokens`, `num_workers`, `n_estimators`, `max_depth`, `learning_rate`, `top_n` and `min_samples` as zero-is-a-value settings; `no_xfail_to_defer` judges `pytest.mark.skipif` with a constant-true condition as an unconditional skip; code_audit scanners read upper-case `.PY` files. What to do: fix each new finding (a skip that checks nothing, `x or <default>` on one of the names, an unconditional skipif whose reason names no external limit or tracked issue, a bare except in a `.PY` file), or accept it in the baseline with a note.

- `py-ci-shared run-all` prints a WARNING to stderr when, run in a py-ci-shared checkout, the imported package is a different copy (a stale PATH install gave false reds). Exit code unchanged; consumers are never checked. Additive; nothing to do.

- **Behaviour change** (audit 41, gate false positives): `lock_held_across_io` no longer reports an `await` or blocking call under `async with` on a lock bound to an `asyncio` constructor (`self.semaphore = asyncio.Semaphore(4)`), since it yields to the event loop and blocks no thread; a sync `with` on a threading lock is still reported. `default_via_or` no longer reports the record-and-return stub `seen.append(x) or True` (a None-returning method on the left, a `True` on the right). What to do: nothing for a consumer that is green. A baseline entry for a dropped hit goes stale and is pruned by the baseline refresh.

- Additive (audit 41): `assert_no_new_unscrubbed_git_spawns` reports a test file that does not parse as a finding (`git_child_env`) instead of raising `SourceParseError`; `numeric_output_caps` lists unparsable files and raises `UnparsedFilesError` unless the new `allow_unparsed=True` is passed (`llm_output_caps`); `doc_identifier_parity` skips a directory named like a source file. Nothing to do for existing consumers.

- **Behaviour change** (audit 2026-11-16 round 42, 42-T1 to 42-T5): baseline readers now refuse what they used to accept. (1) A refresh that grows a `_core` baseline without a `new_note` writes the `NEEDS-JUSTIFICATION` marker, not a blank note, so enforce stays red until a reason is written. (2) `baseline_ratchet` and `meta_test_utils.findings_ratchet` read `_`-prefixed keys as entries (only `_comment`, `_meta`, `_schema`, `_note` are metadata); a `{"count","note"}` entry is read by its note; a blank or null note fails enforce, and a non-text note raises. (3) `findings_ratchet` reads a file as `_core` does: a duplicated key raises, and a marked or blank note raises. (4) A `_core` baseline whose `gate` header differs from its gate, or whose `schema` is above 1, raises on load. What to do: write a real reason into each entry still marked `NEEDS-JUSTIFICATION` or left blank; if a file reports "was written for gate", fix its `baseline_path=` or its header; if a baseline has a duplicated key, merge it by hand.

- Console and message fixes from audit 2026-11-16 round 49 (diagnostics output). Nothing to do for existing consumers: no gate became stricter, and exit codes are unchanged.
  - Every module `main` writes through `_core.console.write_text`, so a finding whose path has a character the console codepage lacks (cp1251, cp1252) is written as escapes instead of a `UnicodeEncodeError` traceback (49-T2).
  - Under GitHub Actions a failed gate emits one `::error` per `path:line` finding with `file=` and `line=` (at most 10, then one summary), instead of one annotation with the first message line (49-T1).
  - A `budget = "fail"` overrun also gets a `::error` annotation and a job-summary block, and the job summary lists the failed gates (49-T8).
  - The run's summary line ends with a verdict word: `-> OK`, `-> FAILED (exit 1)` or `-> ERROR (exit 2: a gate could not run)`. The head of the line is unchanged (49-T9).
  - A missing baseline whose seed would accept findings says `(add --grow: ...)` (49-T4b). `not enabled` names the `enable = [...]` line for a real gate and suggests the near-miss name of a typo (49-T10, part).
  - Lists cut at 10 to 50 items end with `... and N more` (`repo_hygiene`, `timezone_honest`, `ignore_ratchet`, `arb_checks`), and entry counts read `1 entry` (49-T7, 49-T11, part).

- `scan_near_duplicate_function_body` (code_audit) false positives removed: a body that is one `return`/expression assembling module-level data (`return [*ROWS_A, *ROWS_B]`, names, attributes, literals, `+`/`|`, no call) is no longer compared, since two of them are structurally identical while holding different data; a `duplicate_function_body_subset` hit must now cover at least 30% of the container body (`_MIN_SUBSET_COVERAGE`, picked from the gap in the measured coverage of every hit in py-ci-shared and autopsia, listed beside the constant), so a short helper matching a slice of a long function is no longer reported; and a subset finding honours `# audit-exempt: duplicate_function_body_subset -- <reason>` on the container's `def` line (it had no marker at all). Only fewer findings; a baseline entry for a dropped hit goes stale and is pruned by the baseline refresh. No canary directory: this is a code_audit scanner, not a corpus gate.

- `predictable_tmp_path` reports `mktemp` only when the call resolves to `tempfile.mktemp` (`import tempfile` / `import tempfile as tf` / `from tempfile import mktemp [as x]` / `from tempfile import *` / a `*.tempfile.mktemp` chain). It used to flag any call whose attribute was `mktemp`, including pytest's `tmp_path_factory.mktemp("x")` (a unique, race-free numbered directory), which gave a consumer 23 false positives. Only fewer findings; a consumer baseline entry for such a call is now stale and is pruned by the baseline refresh.

- New `cuda_clang_tidy` (additive, `find_cuda_clang_tidy` / `python -m py_ci_shared.cuda_clang_tidy`): extracts each kernel with `cuda_kernel_sources`, substitutes placeholders, runs clang-tidy with the CUDA.md 17 check set (blockIdx/threadIdx narrowing noise filtered) and prints `file::kernel: check: message`. A kernel with an unresolvable placeholder is reported as skipped; a missing clang-tidy exits 3 (4 with `--require`), never 0. Needs no GPU. Nothing to do for existing consumers.

- New `cuda_launch_bounds_literal` (additive, `find_cuda_launch_bounds_literal` / `assert_cuda_launch_bounds_literal`): fails `__launch_bounds__(T, <literal>)` in kernel text when threads x blocks exceeds 1024 (or threads are not a literal); `// launch-bounds-ok: <reason>` suppresses. Nothing to do for existing consumers.

- New `cuda_offline_arch` (additive library): `offline_archs`, `require_enabled`, `toolchain_problem` and `resource_problems` (entry and helper spills, unlisted warnings, unhonoured launch bounds) on top of `cuda_offline_report`. Nothing to do for existing consumers.

- New `cuda_optout_allocations` (additive library): `count_device_allocations` / `assert_no_device_allocations` count cupy and numba device allocations under an opt-out, and `assert_optout_env_honoured` checks a policy function against the flag and `CUDA_VISIBLE_DEVICES`. Nothing to do for existing consumers.

- New `ktc_sweep_tolerances` (additive, `find_ktc_sweep_tolerances` / `assert_ktc_sweep_tolerances`): fails a `sweep_backend_grid(equiv_rtol=, equiv_atol=)` call whose literal tolerance exceeds `max_value` (default 1e-6); the call and keyword names, the cap, the exempt path parts and a reasoned `allow` table are parameters, `# ktc-ok: <reason>` suppresses. Nothing to do for existing consumers.

- New `cuda_kernel_fp_types` (additive, `find_cuda_kernel_fp_types` / `assert_cuda_kernel_fp_types`): reports a bare `double`/`float` anywhere in a kernel source that uses the `{REAL}`/`{ACC}` placeholders (rule `cuda-bare-fp-type`), and with `include_advisory` an unsuffixed literal such as `0.1` that silently runs a REAL statement in FP64 (`cuda-unsuffixed-fp-literal`); `include_untyped` also lists fixed-type kernels. Suppress with `// fp-type-ok: <reason>`. Nothing to do for existing consumers.

- New `cuda_nvrtc_headers` (additive, `find_cuda_nvrtc_headers` / `assert_cuda_nvrtc_headers`): reports `INFINITY`, `NAN`, `HUGE_VAL(F)`, `FLT_*`, `DBL_*`, `INT_MAX`/`INT_MIN`, `UINT_MAX`, `LONG_MAX`, `LLONG_MAX`, `ULLONG_MAX`, `SIZE_MAX` (all verified undefined on NVRTC 12.9) and `CUDART_*` without `math_constants.h`, with the replacement in the message. Suppress with `// nvrtc-ok: <reason>`. Nothing to do for existing consumers.

- New `cuda_barrier_divergence` (additive, `find_cuda_barrier_divergence` / `assert_cuda_barrier_divergence`): in CUDA kernel source strings, reports `__syncthreads()` (and the `_count`/`_and`/`_or` variants) inside an `if`/`else`, loop or `switch` whose condition depends on `threadIdx` (hard; NVIDIA programming guide), and with `include_advisory=True` a barrier after a thread-dependent `return` (advisory: hardware counts exited threads as arrived). Thread dependence is a scoped taint: `blockIdx`/`blockDim`/`gridDim`, kernel parameters, constants, `__shared__` values and block-reduction helper results are uniform; conservative by design (a miss over a false positive). Suppression `// barrier-ok: <reason>`. Nothing to do for existing consumers.

- New `cuda_warp_intrinsics` (additive, `find_cuda_warp_intrinsics` / `assert_cuda_warp_intrinsics`): in CUDA kernel source strings, reports legacy `__shfl`/`__shfl_up`/`__shfl_down`/`__shfl_xor` (hard; verified: they compile for compute_61 and are undefined for compute_70 on NVRTC 12.9), a `_sync` intrinsic with the full mask `0xffffffff` inside an `if` whose condition depends on `threadIdx` (hard; NVIDIA-documented), and with `include_advisory=True` the deprecated `__ballot`/`__any`/`__all` and `__activemask()` used as a mask. Suppression `// warp-ok: <reason>`. Nothing to do for existing consumers.

- New `cuda_atomic_determinism` (additive, `find_cuda_atomic_determinism` / `assert_cuda_atomic_determinism`): reports a kernel that calls `atomicAdd` on a float, double, `{REAL}` or `{ACC}` target (global parameter, `__shared__` array, local pointer or cast) with no `// atomic-fp-ok: <reason>` note in the kernel text or a Python comment or docstring of its file; integer atomics are never reported, unresolved targets only with `include_unresolved`. Advisory in nature: use it with a baseline or markers. Nothing to do for existing consumers.

- New `cuda_const_restrict` (additive, `find_cuda_const_restrict` / `assert_cuda_const_restrict`): reports a `__global__` function's single-level non-const pointer parameter that the body only reads through as `p[...]`; any write, atomic or address-of use (also through a cast), reference binding or bare use (an alias, a ternary, a call argument) keeps it unreported, with subscripts matched by balanced brackets. Marker `// const-ok: <reason>`. Advisory in nature: use it with a baseline or markers. Nothing to do for existing consumers.

- New `cuda_fallback_logged` (additive, `find_cuda_fallback_logged` / `assert_cuda_fallback_logged`): reports an `except` handler around GPU work that catches a device error or a broad `Exception` and neither logs (logger, `log_throttle`, warnings) nor re-raises, against the rule that a run made slower says so. Narrowed for handlers that only `pass` when a sibling handler, an outer handler or an earlier call of the same function logs; `# fallback-logged-ok: <reason>` suppresses. Advisory: use `baseline_path`. Nothing to do for existing consumers.

- New `cuda_ktc_residency` (additive, `find_cuda_ktc_residency` / `assert_cuda_ktc_residency`): exact AST check that every `kernel_tuner(..., gpu_capable=True)` registration (aliases, `module.kernel_tuner`, `**spec` built in a variable) passes `residencies=`, or its module binds `_SWEEP_RESIDENCIES`, or the call carries `# residency-ok: <the single boundary and why>`. The API, keyword and declaration names are parameters (defaults: pyutilz). Baseline entries are keyed `rule::path::registration name`. Advisory ratchet via `baseline_path`. Nothing to do for existing consumers.

- New `cuda_parity_test_shape` (additive, `find_cuda_parity_test_shape` / `assert_cuda_parity_test_shape`): advisory rule `cuda-parity-single-seed` reports a test that compares a device-named callable with a host twin on random data drawn from fewer than two seeds or datasets (CUDA.md 10.6); `# parity-ok: <reason>` suppresses; intended to be used with a shrink-only baseline from day one. Nothing to do for existing consumers.

- New `cuda_profile_records` (additive, `find_cuda_profile_records` / `assert_cuda_profile_records`): kernel-bearing modules are discovered by AST (`cuda_kernel_sources`), each needs `<profiles_dir>/<stem>.md` holding cProfile, a GPU profiler, launches per call, occupancy and throughput (the required patterns, `profiles_dir`, `exempt` with mandatory reasons and `family_map` are parameters; `EXTENDED_REQUIRED` adds occupancy limiter, SM throughput, DRAM bandwidth, kernel-versus-copy share); a baseline of known-missing records is shrink-only. Nothing to do for existing consumers.

- New `cuda_grid_caps` (additive, `find_cuda_grid_caps` / `assert_cuda_grid_caps`): rule `cuda-literal-grid-cap` flags a launch grid holding `min(<literal 16..512>, ...)` (directly or through a local name, two hops), and a module `*BLOCKS*`/`*GRID_X*` constant of 16..512 that a launch grid uses, unless the grid derives the SM count. Marker `# grid-ok: <reason>` (an empty reason does not suppress); use `baseline_path` because a cap change reorders float sums (CUDA.md 14.4). Nothing to do for existing consumers.

- New `cuda_tree_reduction_block` (additive, `find_cuda_tree_reduction_block` / `assert_cuda_tree_reduction_block`): rule `cuda-tree-block-not-pow2` flags `threads = block_size_for(K, ...)` without `pow2=True` when K is bound inside the same module, by a kernel-name string, to a CUDA kernel with a block-halving loop and no width contract. Binds call to kernel by name, never at file level; silent on anything it cannot bind. Marker `# pow2-ok: <reason>`. Zero hits in mlframe today: a regression guard. Nothing to do for existing consumers.

- **Behaviour change** `cuda_coalesced_reads` (defect fixes, stricter): the gate now also reports a row base held in a pointer (`const float* row = X + i * F;` then `row[c]`), the bare thread index as a row (`X[threadIdx.x * n]`), a gather row (`X[idx[i] * F]`) and a one-argument `#define ROW(i) ((i) * F)` used in a subscript (audit 53-T4; mlframe goes from 1 to 15 findings, all the pointer-row form). It now reads the kernel strings from the Python AST instead of raw file text, so a kernel inside a Python comment or docstring is no longer scanned and the line is the kernel's own, not the first occurrence of its name (53-T5). Two kernels of one name in a file get the keys `<path>::<name>` and `<path>::<name>#2`; existing baseline keys stay valid, but one entry no longer accepts both. What to do: if the gate turns red, read a column-major copy or stage the rows, or review the kernel and mark it `// coalescing-ok: <reason>` (reason of 12+ characters); baseline the accepted kernels with a note, add a `#2` entry for a second same-named kernel, and run `PY_CI_SHARED_REFRESH=cuda_coalesced_reads` once to drop stale entries for kernels that only lived in comments.

- **Behaviour change** `cuda_kernel_integer_width` (defect fixes): `// width-ok:` / `# width-ok:` with an empty reason no longer suppresses (audit 53-T9); the advisory `cuda-int-index-product` now also flags a wide variable initialised by a product of two 32-bit ints (`size_t idx = n * m;`, `long long off = rows * cols;`, `size_t pos = blockIdx.x * n_cols;`), which forms the product in 32 bits before widening it (53-T10, reported only with `include_advisory=True`); string and character literals are ignored, so `printf("a long way")` is no longer a `cuda-platform-long` false positive. What to do: give every `width-ok:` marker a reason; for a new advisory hit cast one operand (`(size_t)n * m`) or mark it; a baseline entry for a printf false positive can be removed with `PY_CI_SHARED_REFRESH=cuda_kernel_integer_width`. Baseline key format unchanged. mlframe: 0 hits before and after.

- **Behaviour change** `cuda_kernel_pointer_types` (defect fixes, stricter): (1) a kernel declared `__global__ __launch_bounds__(N) void k(const double*)` (or with `__maxnreg__`, or the bound after `void`) was skipped silently, so the hard `cuda-bare-double-pointer` rule passed exactly the register-tuned kernels (audit 53-T1); it is now found and reported under its real name. (2) `double2*`/`double4*`, a `double x[]` array parameter and a `typedef`/`#define`/`using` alias of `double` used as a pointer are now `cuda-bare-double-pointer` (53-T10). (3) `// dtype-ok:` / `# dtype-ok:` with an empty reason no longer suppresses (53-T9). (4) The advisory `cuda-bare-float-pointer` skips kernels named `*f32*`/`*fp32*`/`*float*` and every kernel of a module that mentions `float32` (53-T13: 14 of 14 hits on mlframe were deliberate float32 kernels), so a consumer that baselined advisory float findings sees those entries go stale. What to do: if the gate turns red, template the pointer (`{REAL}`) or add `// dtype-ok: <reason>` with a real reason to each reported kernel; with a baseline run `PY_CI_SHARED_REFRESH=cuda_kernel_pointer_types` once to drop stale float entries. Baseline key format unchanged. mlframe: hard rule 0 hits before and after.

- `cuda_kernel_sources.find_cuda_kernel_sources` (audit 53-T6, additive): a kernel written inline in a `RawKernel` / `RawModule` / `ElementwiseKernel` / `ReductionKernel` call that is not the value of an assignment (`return cp.RawKernel("""...""", "k")`) is now extracted, keyed `<path>::<enclosing function>` (`<module>` at module level, `#2`, `#3` for further ones), and a concatenation of string literals and module-level string constants (`SRC = HEAD + BODY`) is returned joined instead of as the first literal only. Existing keys and sources are unchanged (the constants `HEAD` and `BODY` keep their own keys); a consumer's offline compile check simply sees more kernels, which can reveal a kernel that does not compile. mlframe: 173 keys before and after. Nothing to do for existing consumers.

- **Behaviour change** `cuda_launch_geometry` (audit 53-T9): a `# launch-ok:` marker with nothing after the colon no longer suppresses a literal block size; the reason is the review. mlframe: 0 findings before and after (every marker there has a reason). What to do: write the reason after `# launch-ok:` on each launch that carries an empty one, or derive the block size from the device. `cuda_kernel_factories` and `cuda_kernel_names` have no suppression marker, so there is nothing to repair there.

- `cuda_offline_report.ARCH_LIMITS` (audit 53-T11, additive): adds sm_60, sm_80 and sm_100, so `blocks_per_sm` / `occupancy` no longer raise `KeyError` for an architecture `required_arch` can return (60 for cooperative groups, 80 for cp.async, bf16 and `__reduce_*_sync`). sm_60 `(2048, 32, 65536, 64 KiB)` and sm_80 `(2048, 32, 65536, 164 KiB)` are the CUDA C++ Programming Guide values; sm_100 `(2048, 32, 65536, 228 KiB)` is recalled from the CUDA 12.8 table and not re-verified. Nothing to do for existing consumers.

- **Behaviour change** `gpu_timing_sync` (audit 53-T2, 53-T3, 53-T9): the check was blind to a launch through a kernel object. A call shaped `f((grid...), (block...), (args...))`, a call of a name bound to `cupy.RawKernel` / `ElementwiseKernel` / `ReductionKernel` / `<module>.get_function(...)`, and `module.get_function("k")(...)` called inline now count as device work inside a timed region, so a `perf_counter()` pair around such a launch with no device synchronize before the stop is a finding (`direct-gpu-call`). A synchronize now ends the region only when it is a device barrier (a bare `..._synchronize...` function, a method named exactly `synchronize`/`sync`, or a method whose name or receiver carries a device word): `log.synchronize_with_remote()` no longer does. The marker `gpu-timing-async-intentional` must be a comment with a reason after it (`# gpu-timing-async-intentional: measures launch latency`); a bare marker no longer suppresses. Two false positives are removed (additive): `d[k](x)` (a dict of callables) is no longer taken for a numba launch; only `kern[blocks, threads](...)` is. Measured on mlframe `src/mlframe` (1479 timed regions, 24 with device work, all 24 synchronized): 0 findings before and 0 after, so that corpus was clean, not blind. What to do: add a device synchronize (`cp.cuda.Device().synchronize()`, an event `synchronize()`, or a host copy such as `cp.asnumpy` / `.cpu()` / `.item()`) after the last launch and before the timer stop, or write a reason after the marker; a consumer with bare `# gpu-timing-async-intentional` comments adds the reason.

- **Behaviour change** `numba_seed_range` (audit 53-T9, 53-T12): the `# seed-range-ok` marker needs a reason after it (`# seed-range-ok: this build types the seed as uint64`); a bare marker no longer suppresses. `find_wide_numba_seeds` and `assert_numba_seeds_fit_int64` take `min_files` and `allow_unparsed` like every other gate; `find_wide_numba_seeds` now raises `EmptyScanError` when fewer than `min_files` (default 1) files parsed, so an empty root no longer passes silently there (`assert_numba_seeds_fit_int64` already failed on it). mlframe: 0 findings before and after. What to do: write the reason after each `# seed-range-ok` marker; pass `min_files=0` to `find_wide_numba_seeds` only where an empty root is expected.

- New `numba_cuda_kernels` (additive, `find_numba_cuda_kernels` / `assert_numba_cuda_kernels`): reads `@cuda.jit` kernels in Python (any import spelling, `device=True` helpers excluded from the launch-shape rules) and reports four rules: `numba-cuda-unguarded-grid-index`, `numba-cuda-divergent-syncthreads`, `numba-cuda-unsynchronised-rmw`, `numba-cuda-float64-in-float32-kernel`. Suppress with `# numba-cuda-ok: <reason>`. Nothing to do for existing consumers.

- `ci_health` takes `--skip-workflow NAME` (repeatable) to leave a workflow out by name, and `ci-health.yml`'s self-watch step skips `Consumer CI health` itself. The workflow was red since 2026-10-03 for a reason that kept itself red: its own newest completed run was the previous night's run of the same check, so the self-watch step failed because the workflow had failed, and a green consumers step could not end the streak. Additive; nothing to do.

- `mutation_rerun sweep` stamps every survivor with a fingerprint: a 12-character sha256 over the module and the test files it ran against. The `RUN` line and each `SURVIVOR` line carry it, so survivors logged against different test sets can be told apart.

- `tests/test_changelog_mentions_new_gates.py` returns early when no module is first shipped in the next release, instead of failing on every CI leg with "the registry names no module for the next release".

- `git_child_env` (the unscrubbed-git-spawn gate) splits each source file once instead of once per assignment: `ast.get_source_segment` re-split the whole file on every call, so the scan was quadratic in a file's assignments (about 20x on a 180-assignment test file). Same findings, checked against `ast` on every node.

- **Behaviour change** `iter_files_pruned` (audit 51-T1, defect fix, stricter): a symlinked file is no longer listed, matching `iter_files`. Gates that read every listed file (meta_test_utils, deferred_entries, llm_output_caps, dart_scanners, contract_ledger, destructive_tests_throwaway_only, _todo_markers, column_no_write_path, ci_install_covers_entry_imports) stop seeing a file reached through a link, so a link to a file outside the repo can no longer put that file's text into a finding. What to do: replace each symlink under the scanned tree by the file it points to (or move the content into the tree); a gate that reported a finding from a link target will go quiet.

- **Behaviour change** scanning readers refuse large files (audit 51-T2, defect fix, stricter): `read_source`, `read_text_if_not_binary` and `parse_source` raise `SourceReadError` ("larger than 16777216 bytes, not scanned") for a file over `MAX_SCANNED_BYTES` (16 MiB) instead of reading it whole, so the file is a finding, never a crash or a silent skip. The cap is set by `PY_CI_SHARED_MAX_SCANNED_BYTES`. What to do: a legitimately huge generated module turns its gate red; exclude it from the scan, or raise the cap with `PY_CI_SHARED_MAX_SCANNED_BYTES` on the job.

- Security (audit 51-T3, additive): `corpus-drift.yml` scopes `CONSUMER_READ_TOKEN` to the corpus checkout step instead of the snapshot job, so the install and the snapshot run never hold it. `tests/test_security_supply_chain_workflows.py` fails a workflow job that sets `CONSUMER_READ_TOKEN` or `RELEASE_TOKEN` in its job-level `env`.

- New gate `global_write_via_reexport_alias` (`assert_global_write_via_reexport_alias`): the write to a global through a re-exporting facade; a write through a re-exporting facade changes only the facade's copy, not the global. Nothing to do for existing consumers until they enable it.

- New gate `append_only_log_shrink` (audit 50-T12): flags a first-parent commit that shrinks an append-only data file (JSONL, gzipped JSONL) relative to its parent; waive with an `Append-Only-Shrink: <reason>` trailer. No behaviour change for consumers until it is registered.

- New gate `cuda_device_idioms` (audit 55-T10): flags literal device ids in device calls, cupy `.power` with small integer exponents, and explicit `axis=0` device sorts; waive with `# device-ok:`, `# power-ok:` or `# sort-ok:` plus a reason. Nothing to do for existing consumers until they enable it.

- New gate `cuda_wide_load_alignment` (audit 55-T8): flags a byte-pointer cast to a wider type in a CUDA kernel whose signature has no stride, pitch, pad or ld parameter; waive with `// align-ok: <reason>`. Nothing to do for existing consumers until they enable it.

- New gate `deprecated_docstring_without_warn`: a public function documented as deprecated in its docstring's first paragraph must call `warnings.warn` or carry a `deprecated` decorator. Suppress with `# deprecated-ok: <reason>`. Consumers with such a function turn red; add the warning or the waiver.

- New gate `estimator_mixin_order`: flags a scikit-learn mixin (ClassifierMixin, RegressorMixin, ...) listed after `BaseEstimator` in a class statement, which silently makes `is_classifier`/`is_regressor` return False under scikit-learn >= 1.6. Waive with `# mixin-order-ok: <reason>`. Consumers that have such a class turn red; fix by moving the mixin before `BaseEstimator`.

- New gate `fit_at_test_module_import` (audit 50-T5): flags a test module that trains a model while it is imported (module or class-level `.fit`-style calls); waive with `# import-fit-ok: <reason>`. No behaviour change for consumers until it is registered.

- New gate `tracked_env_packages` (`assert_tracked_env_packages`): a tracked Python file under an `env`, `venv`, `build` or `dist` directory is reported, because the code_audit scanners prune those names and never read it (40-T1). The code_audit walk keeps its pruning for speed. Nothing to do for existing consumers until they enable it; a flagged package is renamed or moved out of the pruned name.

- New gate `unpruned_tree_walk` (`assert_unpruned_tree_walk`): a repository-root walk that enters agent worktrees; a walk that does not prune `.claude/worktrees` is flagged. Nothing to do for existing consumers until they enable it.

- New gate `route_literal_after_catchall` (`assert_route_literal_after_catchall`): a literal route declared after a same-shape parameter route; a literal route shadowed by an earlier parameter route is flagged. Nothing to do for existing consumers until they enable it.

- New gate `sql_where_mixed_and_or` (`assert_sql_where_mixed_and_or`): a WHERE clause mixing AND and OR at one parenthesis level; a WHERE clause that mixes AND and OR without parentheses is flagged. Nothing to do for existing consumers until they enable it.

- New gate `thread_lifecycle` (`assert_thread_lifecycle`): a threading.Thread that is neither daemonised, joined nor owned by a context manager; a non-daemon thread that is never joined is flagged. Nothing to do for existing consumers until they enable it.

- New gate `tool_config_dead_entries` (`assert_tool_config_dead_entries`): a pyproject ignore, omit or override naming nothing that exists; a dead pyproject ignore, omit or override entry is flagged. Nothing to do for existing consumers until they enable it.

- New gate `workflow_installs_pinned` (`assert_workflow_installs_pinned`): a CI step that clones or pip-installs a first-party repo without a pinned commit; a CI git clone or pip install from git without a commit pin is flagged. Nothing to do for existing consumers until they enable it.

- New gate `required_call_kwargs` (hard, no advisory mode): a call to a configured callee that passes none of its keywords fails. Default preset: `asyncpg.create_pool` needs `command_timeout`, `asyncpg.connect` needs `timeout`; `**kwargs` counts as present. Suppress with `# call-kwarg-ok: <reason>`. Consumers that call those without the keyword turn red; add it.

## 1.23.15

- Tagged but never published: its Release run stopped in `verify` on the annotated-tag defect described under 1.23.16; everything it carried is listed under 1.23.16, where the modules it introduced carry `since = "1.23.16"`. Nothing to do.

## 1.23.14

- Tagged on a commit whose CI was red and never published (the Release run could not pass `verify`); everything it carried is listed under 1.23.15, where the modules it introduced carry `since = "1.23.15"`. Nothing to do.

## 1.23.13

Tag `v1.23.13` was pushed at `d6e76b7` and its verify job failed (the registry recorded 34 shipped modules as new): it is not a release. Its changes are under the next version.

## 1.23.12

The v1.23.12 tag was never published (its Release run refused its own tag); its entries are listed under 1.23.13.

## 1.23.11

- New `cuda_kernel_sources` (additive library): the AST extractor of the CUDA kernel source strings of a package that a consumer's offline NVRTC -> ptxas meta-test builds on, moved here from a consumer's `tests/`: `find_cuda_kernel_sources(root, exclude=, key_base=, min_files=)` returns `{"<path>::NAME": source}` for every assignment whose value holds a `__global__` string literal (plain, wrapped in `render(...)` / `.replace(...)`, concatenated, an f-string with `{__FSTRING__}` for each interpolation, a class attribute, or built inside a function; several kernel literals of one assignment get `NAME`, `NAME#2`, ...), raising `EmptyScanError` / `UnparsedFilesError` instead of reading an unparsable file as kernel-free; `module_str_constant(path, name)` reads one module-level string constant by AST. No import side effects, no GPU needed.
- Self-ci matrix: 3.15 is a blocking leg. The free-threaded legs (3.13t+) are gone until orjson publishes free-threaded wheels.
- Three test failures on master fixed: an unpruned tree walk in the mutation harness, the nightly corpus install, and the baseline ratchet's kept note.
- Mutation harness content version moves to 45 (no verdict changes).

## 1.23.10

- New `cuda_coalesced_reads` (additive, `find_cuda_coalesced_reads` / `assert_cuda_coalesced_reads`): a CUDA kernel that reads global memory with a stride, moved here from a consumer's `tests/` and widened. Rule `cuda-strided-row-read`: `<thread var> * <non-constant>` in an index, now also through a hoisted offset (`off = i * F; X[off + c]`), in a kernel with no `for` loop (`i = blockIdx.x * blockDim.x + threadIdx.x; X[i * F + c]`) and with the factor on the left; a `threadIdx.x / tile` group index is not a stride. New rule `cuda-indirect-run-read`: `lo = starts[s]; hi = starts[s + 1]; for (r = lo; r < hi; ++r) ... X[r]` with a thread-derived `s` (the lanes read runs one run length apart; measured gld efficiency 6.7% on the kernel it was written for). `// coalescing-ok: <reason>` in or just above a kernel suppresses it; a baseline holds accepted findings with notes keyed `<path>::<kernel>`.
- New `cuda_offline_report` (additive library): the offline NVRTC -> ptxas engine a consumer's CUDA meta-test builds on, moved here from a consumer's `tests/`: `build_ptx_and_report` (PTX plus a report that starts with the NVRTC log of the successful build, lines prefixed `nvrtc: `, then `ptxas -v`; a variant that names its own `-std=` is built with that one only), `entry_reports` (registers, shared memory, stack and spill bytes joined with the f64/f32 opcode counts by entry name), `launch_bounds_violations`, `occupancy` / `blocks_per_sm` over the `ARCH_LIMITS` table, `required_arch`, `find_ptxas`, `local_device_limits` and a markdown report with a per-architecture failure table. The kernel sources and their placeholder recipes stay the consumer's.
- New `cuda_kernel_names` (additive, `find_cuda_kernel_names` / `assert_cuda_kernel_names`): every `__global__` kernel name written in a file must appear in a kernel source the consumer's offline compile check built for that file (`compiled`: file path relative to the root -> source texts; `exclude` names out-of-scope path parts). A template spelling such as `bin_codes_TYPENAME` matches a compiled name with its fixed prefix. Rule `cuda-kernel-not-compiled`; it finds what a file-level coverage check misses when only one kernel of a file was extracted.
- New `cuda_kernel_factories` (additive, `find_cuda_kernel_factories` / `assert_cuda_kernel_factories`): a module-level `kernel` / `kernel_*(cp, real, ...)` factory that the consumer's register-pressure registry does not list (the consumer passes `registered`, `(dotted module, function name)` pairs, matched by the file's dotted path or its tail) is a kernel whose spills nobody checks on a device. Rule `cuda-kernel-factory-unregistered`; methods, nested functions and other signatures are not factories.
- **Behaviour change** (`cuda_launch_geometry`): the gate now also reports a launch with a literal block size when its grid or arguments are not tuple literals (`kern(grid, (256,), (x,))`, `kern((n,), (256,), args)`, `kern(grid, (256,), args)`), when the block is arithmetic over literals (`(2 * 128,)`) or `int(256)`, and for a numba launch `kern[blocks, 256](x)` (block of at least 32 threads for these loose shapes, since a tuple in the second slot of a call is often a shape; calls on `np`/`cp`/`itertools` are never launches). The strict shape and its rules are unchanged; found in a consumer where two literal-256 histogram launches had the grid in a variable. What to do: run the gate; for each new finding take the block from the device or mark the launch `# launch-ok: <reason>`.
- Releases are cut locally with `.github/scripts/release_local.py X.Y.Z`: GitHub Actions cannot run on this account, so
  `release.yml` and the self-ci run it waited for never ran. The script refuses a dirty tree, a HEAD that is not `origin/master` and any
  failing check; runs `release_guard.py prepare --check`, every pre-commit hook over all files, the whole suite on Python 3.9 to 3.13
  (coverage on 3.11), `run-all`, ruff over the whole tree, mypy, black-filtered and the isolated mypy; tags; runs release.yml's tag checks;
  and prints the pushes (`v1` with `--force-with-lease`, `gh release create` with these notes). `--rollback-to` replaces the release
  workflow's rollback dispatch. The pre-commit ruff hook now covers every Python file (it skipped `.github/scripts`), and pre-push
  runs `py-ci-shared run-all`, which only self-ci ran before. Nothing changes for consumers.
- New in-place exemption for `patch_target_read_at_call` (additive): a `monkeypatch` line carrying `# audit-exempt: patch_target_read_at_call -- <reason of at least 20 characters>` is no longer reported, for a reader that resolves the patched name through an accessor the static scan cannot follow (a parent-module bridge such as `_get_live("NAME")`). The check id uses underscores because the shared marker regex allows no hyphens; a marker with no reason, or naming another check, still leaves the finding.
- `complexity_ratchet` accepts a second baseline entry form, `{"count": ceiling, "note": reason}`, next to the bare ceiling. The gate reads the ceiling from either form; `load_complexity_notes` returns the reasons; a refresh keeps the reason of every entry it keeps. What to do: nothing for a consumer whose baseline holds bare ceilings; a consumer that wants a reason next to an entry writes the record form.
- **New** `mutation_rerun` (CLI): the per-module mutation drivers that lived in a session scratchpad, now shared. `python -m py_ci_shared.mutation_rerun --repo . sweep <module> <tests> <checkpoint>` runs a whole module with a resumable checkpoint; `… lines <module> <tests> <survivor-log> <notes.json> [min max]` re-checks only the survivor lines and records a survivor in the journal only when the notes explain it. Paths are relative to `--repo`, the journal path is `--survivors` (default `tests/test_meta/mutation_survivors.json`). What to do: nothing for a consumer that does not run mutation sweeps; a consumer that did may delete its own copies of these scripts.
- **Behaviour change** (`ci_health`): a workflow counts toward a consumer's red days only when its file has a live trigger (`push`, `pull_request`, `pull_request_target` or `schedule`); a `workflow_dispatch`-only workflow no longer keeps a red last scheduled run in the report. Private consumers are left out of the public report unless `--include-private` is passed. What to do: nothing for a public consumer whose workflows all run on push or schedule. A consumer that wants its private repos in the report runs `ci_health --include-private` (the scheduled workflow must pass it to keep them).
- Self-hygiene (audit 52-F6, no behaviour change): every public module defines `__all__`, the 61 public functions without a docstring have one, the 20 unannotated ones are annotated, and library functions no longer call `print` (diagnostics go to stderr; the verifier report of `sql_verify` stays on stdout). `mutation_teeth.HARNESS_VERSION` is now 37 because the tracked sources changed: a consumer's mutation cache is recomputed once, verdicts are unchanged.
- `uncalled_functions` takes `private_only=True` (additive, default off; also a `[tool.py_ci_shared.gates.uncalled_functions]` key): only functions whose own name starts with an underscore (not a dunder) are judged, so a library whose public functions are called only by consumers can still find dead private code. The findings are exactly the private subset of the default ones. This repo enables it over `src` (audit 52-F4): it found 6 private functions with no production caller; 2 were deleted (`possibly_unbound_local._deletes`, `_mutation_operators._container_members` with its unused re-export in `mutation_teeth`) and 4 are allowed by name with a reason in `pyproject.toml`.
- Internal self-gate change (this repository only): `loc_budget` now also covers `tests/**/*.py` (empty baseline). `tests/test_mutation_teeth.py` and `tests/test_gate_teeth.py` were split into parts; `py-ci-shared new-gate` now inserts the `CANARIES` entry into `tests/_gate_teeth_canaries.py` instead of `tests/test_gate_teeth.py` (a developer-facing change for contributors of this repo, not for consumers).
- `local_copy_report`: the content signature of `nondiscriminating_shapes` now names the shapes that gate checks (wide literal range, envelope assert, median round-trip, late skip, non-empty-only) instead of a helper called `_*tautolog*`, which matched glossum's tautology scanner (a different rule) and kept `adoption_matrix` red (fewer findings).
- `adoption_matrix` no longer reports a dunder attribute of the package (`py_ci_shared.__file__`, `__version__`) as an `unknown-module` (fewer findings; pyutilz's pin-coverage test reads `py_ci_shared.__file__`).
- **Behaviour change** (`adoption_matrix`, audit 47-F8): a run without `--resolve-in` now exits 1 unless `--advisory` is given, because the stale-pin, unresolvable-pin, pin-comment and waiver checks did not run and an exit 0 claimed they had passed. What to do: give `--resolve-in <a py-ci-shared checkout with its release tags>`, or pass `--advisory` to keep reporting without failing.
- New `raw_write_row_count` (audit 50-F3, additive): a raw UPDATE or DELETE sent through `execute` in a function that never reads `rowcount` is a finding. Migrations and `batch_*` scripts are not judged. `assert_raw_write_row_count(root, report_only=True)` prints the findings and never fails: the first step before the gate blocks.
- **Behaviour change** (`fail_open_handlers`, audit 37-F35 item 3): a handler that returns a reason code (three or more lowercase words joined by underscores, such as `modifier_refused_by_the_graph`) now counts as reporting the failure in-band, so it is no longer a silent default. What to do: nothing, unless your gate relied on that finding; the gate now finds fewer handlers.

- New `adoption_sha_ref` (CLI, audit 47-F10 and 43-F9, additive, report only): flags a consumer workflow that pins a between-release SHA of the reusable workflows without `py-ci-shared-ref`, which runs an older configuration than its `# vX.Y.Z` comment suggests. It does not fail a consumer until the consumers pass the input. What to do: nothing to do; run `python -m py_ci_shared.adoption_sha_ref --repos-file repos.toml --resolve-in ../py-ci-shared` to see which consumers still need the input.

### Strict private consumers, public names, registry summaries (audits 46-F8, 47-F5, 43-F6, 43-F8)

- **Behaviour change (ci-health, corpus-drift):** a private consumer skipped for want of `CONSUMER_READ_TOKEN` is now a RED row (`ci_health --fail-on-skipped-private`: a table row `NOT CHECKED`, an `::error::` annotation, exit 1) and `corpus-drift.yml` passes `--fail-on-skipped-private` to its checkout, exactly as `consumer-pins.yml` already did. The scheduled `ci-health.yml` and `corpus-drift.yml` pass the flag unless a manual run sets the new `allow-skipped-private` input. While the secret is missing or expired both scheduled jobs are red; `consumer-pins` was already red for the same reason. The flag is off by default on the command line (`ci_health` and `_consumers checkout` keep their warning). What to do: keep the fine-grained secret `CONSUMER_READ_TOKEN` (actions:read, contents:read, metadata:read on the private consumers) valid; it was created on 2026-11-07 and `consumer-pins` then cloned all 13 consumers. If it expires, renew it, or run the jobs by hand with `allow-skipped-private`. With the private repos now actually read, what shows red is real consumer state (a run found mlframe with silent importorskip skips and social with unpinned workflows), not these changes. With the secret absent, public consumers are still checked out and scanned; the strict flag only decides the exit code.
- **Behaviour change (corpus-drift):** `configs/consumers.toml` marks `glossum_backend_scripts` and `algopacksimple` (both private) `corpus = true`, so the nightly snapshot scans them and the first night after the token exists adds their finders to the baseline's comparison (a count that is new in a repo is not a jump, but any gate that raises on them fails the night). Every consumer outside the corpus now says why in `consumers.toml`. What to do: run `corpus-drift` by hand with `accept: true` once if the first night reports drift for the two new repos.
- Public names for what consumers imported by their underscore spelling (additive, the old names stay as aliases): `py_ci_shared.code_audit.is_test_file` and `is_locals_or_globals_call` (were reachable only through `code_audit._base`), `code_audit.registry.physical_cpu_count` and `MIN_SCANNERS_PER_WORKER`, `sql_verify.LITERAL_PERCENT`, and the module `py_ci_shared.toml_compat` (`_toml_compat` re-exports it). Registered in `registry.toml` (`toml_compat`) and `INTERNAL_MODULES`; `tests/test_promoted_public_names.py` pins the aliases.
- New `consumer_import_census --private-imports report|fail [--only-private]` and `find_consumer_private_imports` / `assert_no_consumer_private_imports` (additive, rule `consumer-private-import`): an import of a module path with an underscore component, or of an underscore name, from the package. `consumer-pins.yml` runs it over every consumer in `configs/consumers.toml` in `report` mode (no new red). Consumers would change: pyutilz (`tests/conftest.py`, `tests/test_architecture_audit_20260903.py` and other files) `from py_ci_shared.code_audit._base import is_test_file, is_locals_or_globals_call` becomes `from py_ci_shared.code_audit import ...`; `from py_ci_shared.code_audit.registry import _physical_cpu_count, _MIN_SCANNERS_PER_WORKER` becomes `physical_cpu_count, MIN_SCANNERS_PER_WORKER`; the two `sql_verify` consumers `_LITERAL_PERCENT` becomes `LITERAL_PERCENT`; the two files that use `from py_ci_shared._toml_compat import tomllib` use `from py_ci_shared.toml_compat import tomllib`. Nothing breaks if they do not: the old spellings are kept for the whole v1 line.
- Registry summaries (audit 43-F8): `tests/test_registry_summaries.py` holds every `summary` to balanced code spans, a capital first letter, no trailing period or dangling word, no entry-function prefix, and at least half of the words of the module docstring's first paragraph. Twenty-one summaries were rewritten from their docstrings (among them `ci_workflow_gate`, which was cut off inside a code span and printed `Every ``continue-on-error` in the README, and `setup_env`, cut off mid-quote); the README catalogue was regenerated from the registry. Documentation only.

### Strict baselines, opt-in stubs, fail-closed predicates 2026-11-07 (audits 42-F4, 42-F5, 42-F9, 41-F7)

- **Behaviour change (stale baseline entries fail):** `baseline_ratchet.Baseline.enforce` returns 1, and `_core.BaselineOutcome.ok` is False, when the baseline accepts a key the scan no longer finds or a count above what is still found (a fixed violation left a free slot that a later regression of the same key took for nothing). New `BaselineOutcome.blocking` keeps the old meaning (new, unjustified or missing); `raise_for_pytest` already failed on stale entries unless `fail_on_stale=False`. Callers that tested only `.ok` (`mutation_teeth`, `unexecuted_function_bodies`) are strict through the property; `enforce(..., fail_on_empty_scan=False)` now also fails on the stale entries until the baseline is refreshed. What to do: run the gate's refresh command (`py-ci-shared refresh <gate>` or the `pytest --refresh-...` flag it names); the refresh only shrinks the baseline, nothing is lost.
- New `py-ci-shared tool stale_baseline_sweep REPO...` (additive, read-only: `git archive HEAD` into a temporary directory, never writes a consumer) counts, per consumer, the baselines that would newly go red. Measured on the consumer checkouts at their HEADs 2026-11-07 (pytest files importing `py_ci_shared`, mutation tests excluded): pyutilz, llm_bench, algopacksimple, dash_app_core, flutter_uptime_monitor, claude-usage-notifier 0 stale entries; mlframe, glossum_backend_scripts and autopsia (pytest timed out at 1500 s, no stale entry seen before it), social (19 collection errors) NOT measured; noema_app, polyvocab_app and flutter_app_core have no Python gate tests. So no measured consumer goes red on the bump; the mutation baselines of pyutilz and mlframe (`mutation_teeth`) need their multi-hour run and are not covered.
- `_core.iter_files` and `scan_python` take `include_stubs=False` (default unchanged): `True` also matches `.pyi`, `.pyw` and any-case `.py`. **Behaviour change (more files scanned):** `unsafe_deserialization`, `predictable_tmp_path`, `systemexit_in_library`, `swallowed_exceptions` and `naive_utcnow` opt in (runtime-hazard gates, where an `X.PY` or `.pyw` script is real code and a stub has no body to flag). No consumer checkout holds such a file today, so no finding changes there. What to do: nothing, unless a finding appears in a `.pyw`/`.PY` file; fix it or baseline it.
- **Behaviour change (`fail_open_handlers`, fewer findings):** a `silent_default_return` handler that returns `False`, `None`, `0`, `''` or a bare `return` in a predicate-named function (`is_*`, `has_*`, `can_*`, `check`/`check_*`, `verify*`, `valid*`, `*_ok`, `*_trusted`, `*_valid`, `*_verified`, `*_usable`, `*_available`) is exempt, and so is any handler marked `# fail-closed: <reason>` on the `except` line or the line above. `return True` is still flagged, as is a non-predicate returning `False`; the `token`/`digest` cache-name exemption is unchanged. On autopsia's baseline this clears `_is_trusted`, `load_valid`, `load_verified`, `is_minted_case_id` and `cupy_device_usable`; `_secret`, `load_verified_bytes`, `trailer_mac`, `signed_pickle` and `load_record` stay flagged until marked. What to do: refresh the baseline to drop the cleared keys (stale entries fail), and mark a fail-closed helper with a non-predicate name `# fail-closed: <reason>`.

### New gates from audit 50 (2026-11-07)

- New gate `possibly_unbound_local` (additive): a definite-assignment pass that reports a read of a name bound on only some paths (`possibly-unbound-after-if`, `-after-try`, `-after-match`), the mlframe 169f17000 Muon dispatcher shape (`device_name` bound in the `verdict is None` branch, read by a log line after it: `UnboundLocalError` on every cached call). A consumer would see findings where two tests agree (`if flag: a = 1` ... `if flag: use(a)`); a path ending in `raise`/`return`/`continue`/`pytest.fail` binds nothing, loop-bound names count as bound. Marker `# unbound-ok: <reason>` on the read; baseline supported. Measured at introduction: pyutilz/src 22, glossum_backend_scripts 44, algopacksimple 25, mlframe/src 281, llm_bench/src 0; this repo's own src needed one marker.
- New gate `uv_lock_parity` (additive): `uv.lock` against the `pyproject.toml` beside it, offline: `uv-lock-missing-requirement`, `uv-lock-specifier-differs`, `uv-lock-stale-requirement`, `uv-lock-requires-python-differs`, `uv-lock-no-root-package` (mlframe b5931c12b: the lock drifted and the lint job's `uv lock --check` failed on every run). A consumer without a `uv.lock` has nothing to compare (`min_files=1` fails an empty scan, so do not enable it there). Measured: mlframe 0, glossum_backend_scripts 0; pyutilz, llm_bench and algopacksimple have no `uv.lock`.
- New gate `nested_numba_parallel_guard` (additive): a thread pool (`ThreadPoolExecutor`/`ThreadPool`, `threading.Thread`, joblib threading backend) with an unguarded call path (up to 6 hops, by function name, through dispatch tables) to a `parallel=True` numba kernel (`nested-parallel-via-executor`, `-via-thread`, `-via-joblib`); two threads in one prange region abort the process on macOS. `guard_name` (default `parallel_kernel_entry`) names the context manager; marker `# parallel-guarded: <reason>` on the pool line or its `def`; baseline supported. Measured: mlframe/src 8, pyutilz/src 0, glossum_backend_scripts 0, algopacksimple 0, llm_bench/src 0.
- New gate `nan_admitted_by_reject_guard` (additive): `if loss >= worst: continue` (or `break`/`return`) on a score-like name against a bound-like name in a function with float evidence admits NaN (`nan-admitted-by-loop-reject`, `-by-return-reject`; mlframe 584c9d880). Marker `# nan-ok: <reason>`; baseline supported. Measured: mlframe/src 1, pyutilz/src 0, glossum_backend_scripts 0, algopacksimple 0, llm_bench/src 0.
- New gate `instance_clear_leaves_module_cache` (additive): a `clear*`/`reset*`/`invalidate*` (`instance-clear-leaves-module-cache`) or `release*`/`free*`/`dispose*` (`instance-release-leaves-module-cache`) method that references `self` but reaches none of the cache-named module-level containers its sibling methods use (mlframe 29f1e5c8d: `clear_cache()` left the module LRU holding the C++ matrix). Marker `# cache-scope-ok: <reason>` on the `def`; baseline supported. Measured: 0 in pyutilz, mlframe, glossum_backend_scripts, algopacksimple, llm_bench (the one hand-found pyutilz case is a warn-once set, not named like a cache, and is not matched).
- New gate `tool_config_env_vars_set_in_every_tool_job` (additive): a `$VAR` a `[tool.<name>]` table of `pyproject.toml` reads (llm_bench d5990de: `[tool.ruff] extend = "$PY_CI_SHARED_DIR/..."`) must be defined in every workflow job that runs the tool (`tool-env-var-unset-in-job`) or runs pytest over a test that shells out to it (`tool-env-var-unset-in-test-job`). `allow_jobs=["file.yml::job"]` skips a job; baseline supported. Measured: glossum_backend_scripts 2 (`ci.yml` test, `nightly-thorough.yml` property-tests), pyutilz 2, algopacksimple 0, llm_bench 0.

- New gate `njit_twin_untested` (additive): the inventory of where a pure-Python twin of a numba kernel is owed a parity test, scoped to code that says a second implementation exists, not to every `@njit` (mlframe has 1065 kernel names and 5 test files that touch `py_func`). Rules: `njit-flag-fallback-untested` (a plain function branching on `_HAS_NUMBA`/`_NUMBA_AVAILABLE`/`numba_available()` that also calls an njit kernel: the mlframe 1b56cfb90 frac-diff shape), `njit-twin-name-untested` (`foo`/`foo_py`, `foo_numpy`, `foo_reference`..., or `foo_njit`/`foo`), `njit-redefined-twin-untested` (one name defined with and without `@njit`), `njit-parity-marker-untested` (`# parity-test:` on an njit def is the author's own obligation). Evidence is a test file that reaches the kernel through `py_func`/`assert_njit_twin_parity`, toggles the flag by name, or names both twins. `tests_root=` points at a separate tests directory; `# parity-ok: <reason>` waives; baseline supported. Measured (obligations / unmet): mlframe 82 / 55 (43 flag, 4 name, 8 redefined; 70 flag obligations before tests, so 27 are already covered), pyutilz 1 / 0, algopacksimple 0 / 0, llm_bench 0 / 0 (no njit).
- New library helper `njit_twin_parity.assert_njit_twin_parity(kernel, inputs_factory, ...)` (additive): runs `kernel` and `kernel.py_func` (or `twin=`) on seeded inputs, each with its own deep copy, and compares the returns (nested tuples, lists, dicts, arrays, scalars) and every array argument after the call, bitwise by default (NaN equals NaN, `-0.0` differs from `0.0`), with `rtol`/`atol` where a different summation order is documented. The failure names the case and seed, the path of the differing element, how many differ, both values with their bit patterns and the largest gap. Skips (never silently passes) when numba is absent or the kernel has no `py_func`; `kernel_contexts`/`twin_contexts` toggle a flag around a dispatcher compared with itself. numpy is imported lazily. Its tests run with fake dispatchers everywhere and with real numba where `numba` is installed (`numba` joins the `dev` extra).
- New library helper `launch_dtype_audit` (additive): the launch-time CUDA argument dtype audit promoted from mlframe (`kernel_arg_dtype_audit`, 6e2cc9c97 row_argmax). `kernel_parameters(source, name, defines={"REAL": "float"})` parses a (templated) `__global__` signature, `assert_launch_dtypes(source, name, args, defines)` checks an argument list with no kernel at all, `audited_kernel(kernel, source, name, defines)` refuses a mismatched launch before it happens (or records it), `audit_cupy()` swaps `cupy.RawKernel`/`RawModule` for auditing twins, and `python -m py_ci_shared.launch_dtype_audit script.py` runs a script under it (exit 1 on a mismatch). Arguments are duck-typed, cupy is imported only inside `audit_cupy`, numpy never: the tests use fake kernels and arrays and need no GPU runner.

### Deferred audit findings worked 2026-11-07 (42-F11, 41-F12, 41-F13, 48-F3)

- **Behaviour change (corpus, audit 42-F11):** a work tree that git refuses as "dubious ownership" (a runner whose checkout belongs to another user, `safe.directory` unset) raises `CorpusError` naming the fix instead of silently becoming a directory walk that read ignored files and nested clones. What to do: run `git config --global --add safe.directory <path>` on the runner (actions/checkout does it for its own workspace), or pass `use_git=False` to walk on purpose. Measured on pyutilz, mlframe, llm_bench, glossum_backend_scripts, algopacksimple and py-ci-shared: no corpus changed.
- **Behaviour change (corpus walk, audit 42-F11):** the walk (no git, `use_git=False`, `iter_files_pruned`) also prunes a directory that holds a `.git` DIRECTORY (a nested clone or vendored repository), as it already pruned a `.git` FILE (submodule); git mode never listed their content. Nothing to do on the six consumer trees above: none holds a nested `.git` directory.
- **Behaviour change (`skip_as_pass`, audit 41-F12, fewer findings only):** shell is read by a block parser (`_shell_blocks`), so each `run:` step of a workflow is its own script, a `SKIPPED` print is paired only with an exit in its own `if`/`case`/group/function body, and a top-level unconditional `echo "SKIPPED <optional step>"` in a script that already ran real commands is a progress message, not a guard. What to do: a baseline entry that no longer reproduces fails as stale; delete it. The one consumer baseline (flutter_app_core) is empty.
- `tracker_summary_parity.disposition_state_problems` (audit 41-F13, additive; `assert_tracker_summaries_agree(..., check_states=True)` adds it, default off): one finding must carry the same state word in its tracker row, its round-file table row and its `Disposition:` line, and a RESOLVED cell must not say the finding was not reproduced. This repository's own `audits/` now pass it (tests/test_tracker_summary_parity.py).
- `_core.relative_posix` slices the string when the path is the root plus plain segments instead of calling `Path.relative_to` per file (audit 48-F3): a warm `scan_python` is faster, results identical.

### Release and CI surface 2026-11-07 (audits 43, 46, 47)

- **Behaviour change (reusable workflows `docs.yml`, `mypy-full.yml`, `lint-blocking.yml`):** `install-command` and `deptry-install-command` reach the step through the environment and run as `bash -eo pipefail -c "$VAR"` instead of being expanded into the script text. A multi-line command still runs line by line and stops at its first failure. What to do: nothing, unless the command relied on the caller's `${{ }}` expansion inside the string (it is now passed as written; move such a value into your own `env:`).
- The four reusable workflows' `py-ci-shared-ref` default is the last PUBLISHED tag between releases; `release_guard.py prepare` moves all four (it listed three in prose, four in code). Additive. A caller on master no longer gets a ref that does not exist yet.
- `release_guard.py`: `ci-green` refuses a SHA that is not 40 lowercase hex characters (exit 2), looks only at runs on master, and says how to start a fresh run when only cancelled runs exist; it prints failed jobs of a green run; `rollback --repo` requires a GitHub release for the target; `prepare --check` runs in the Release `verify` job, which now waits up to 100 minutes for self-ci. Additive.
- `self-ci.yml`: push runs are grouped per commit (a newer push no longer cancels a queued run of the previous commit), `workflow_dispatch` is allowed, and a `preview-report` job lists failed `continue-on-error` legs. Additive.
- `ci_health`: a scheduled workflow whose last three scheduled runs were all cancelled is red. New `configs/self_watch.toml` makes `ci-health.yml` read this repository's own schedules. **Behaviour change** for any consumer whose nightly workflow is cancelled every night: it now fails the report. What to do: fix the workflow's timeout, or accept the red.
- **Behaviour change (`adoption_matrix`, new finding `ci-pin-comment-not-release`):** a `Pin` now carries its trailing `# ...` comment, and with `--resolve-in` a fixed pin followed by `# vX.Y.Z` is compared with the commit of that tag (`git rev-parse vX.Y.Z^{commit}`); a different commit (or a tag that does not exist) is reported. It is report-only: the exit status changes only with the new `--strict-pin-comments`, so `consumer-pins.yml` stays green. Without `--resolve-in` the comments are not checked and a note says so. Run against the sibling checkouts on 2026-11-07 it flags mlframe (adba0d7, 24 pins), pyutilz (64e63f5, 12), social (e13229e, 16 pins, and 177acd3 labelled v1.23.3 in `upwork/new_scraper/production_scrapers/requirements.txt`), dash_app_core (e13229e, 1), llm_bench (e13229e, 5) and algopacksimple (e13229e, 8), all labelled `# v1.23.8` while that tag is 630d5b7 (audits 46-F10, 47-F2). What to do: in each consumer pin the tag commit (630d5b7) or change the comment to `# master <sha7>`; pass `--strict-pin-comments` once they are clean.
- `adoption_matrix --waivers FILE` and `configs/pin_waivers.toml`: dated per-consumer lag waivers, so accepted lag is reported as a note and an expired waiver fails again. Additive.
- `registry.toml` `since` of eleven modules corrected to the first live tag that contains them (the README catalogue follows); v1.22.0 and v1.22.2 are dead tags. `tool_versions.MYPY_VERSION` added. Additive.

### Interpreter-independent finding text 2026-11-07

- **Behaviour change (baseline keys, Python 3.9 and 3.10 only):** a finding message that quotes a node is a baseline key, and `ast.unparse` wrote `lambda : 1`, `for (a, b) in c:`, `[x for (a, b) in c]` and `(a, b) = c` before 3.11 where 3.11+ writes `lambda: 1`, `for a, b in c:`, `[x for a, b in c]` and `a, b = c`. A baseline refreshed on 3.11 therefore looked stale on the 3.9 and 3.10 legs, and the same findings looked new. New `py_ci_shared._core.unparse.unparse_stable(node)` renders the 3.11+ shape on every interpreter, and all 53 modules that put a node in a message (alembic_concurrently, naive_utcnow, hash_key_determinism, atomic_write_staging and the rest) use it; `tests/test_unparse_stable.py` bans a bare `ast.unparse` (or `getattr(ast, "unparse", ...)`) in `src`. What to do: nothing on 3.11+. A baseline refreshed on 3.9 or 3.10 whose keys contain `lambda :` or a parenthesised tuple target fails once on those legs; refresh it on any interpreter.
- **Behaviour change (Python 3.9 only):** `resource_leak_checks._imported_library` took `getattr(sys, "stdlib_module_names", frozenset())`, an attribute that exists from 3.10, so on 3.9 every lazily imported standard-library module counted as a library and exempted the test from the stream, `sys.path` and warning-filter leak checks. It now asks `_ci_install_parts.is_stdlib`, whose 3.9 path also recognises the compiled stdlib modules in `<prefix>\DLLs` (`_zoneinfo`, `_ssl`). `code_audit.undeclared_imports` and `phantom_code_references` use the same predicate instead of an empty fallback, and a meta test bans `getattr(sys, "stdlib_module_names", <empty>)` in `src`. What to do: on 3.9 a test that leaks a stream, a `sys.path` entry or a warning filter after a lazy stdlib import is now reported, as it already was on 3.10+.
- **Behaviour change (duplicate function bodies):** `duplicate_function_body` and `near_duplicate_function_body` fingerprint a body with `drifted_duplicate_functions._canonical` instead of `ast.dump`. The token count of one function was 652 on 3.9 and 3.11 and 597 on 3.13 and 3.14, so a pair a hair under the 0.99 / 0.98 similarity threshold flipped between interpreters. What to do: a baseline of either gate may differ by a few borderline pairs; refresh it.
- **Behaviour change (Windows file locks, audit 45-F6):** `_core.atomic_write_text` (baseline refreshes), `install_safe_hook`, the code-audit scan cache and the vermin result cache replace their staged file through the new `_core.replace_file`, which retries a Windows `PermissionError` three times (0.05 s, 0.1 s) before raising. What to do: nothing; a refresh or hook install that used to fail once while an editor or indexer held the target now succeeds, and a lock held longer still raises as before.
- New `tests/test_cross_interpreter_keys.py` runs one corpus through unparse-keyed and fingerprint-keyed gates on every other installed Python (uv's directory, or `PY_CI_SHARED_OTHER_PYTHONS`) and fails when baseline keys differ. Test only. The stale "supports 3.8" comments above removed fallbacks are gone. Additive.
- `self-ci.yml` gains a non-blocking `ubuntu-24.04` / Python 3.14 leg (`preview: true`). Promote it to blocking after one green run.

### Runner and CLI outcomes 2026-11-07 (audit 49 F3-F5/F7-F9/F11, audit 40-F9)

- **Behaviour change (`py-ci-shared refresh` output):** a gate that rewrote its baseline is reported as `REFRESH <gate>: +N -M entries (file)` and counted as `N refreshed` in the summary line, no longer as `SKIP` / `1 skipped` (the exit code is unchanged, 0). Under pytest nothing changes: the gate still skips. What to do: a script that greps `skipped` in `py-ci-shared refresh` output to detect a refresh should grep `refreshed`; nothing to do otherwise.
- **Behaviour change (`py-ci-shared run`/`run-all` output):** the `BUDGET` row is printed on stdout under its gate (it went to stderr), a skipped gate prints `skipped: <reason>`, a PASS replayed from the gate cache adds `(N cached)` to the summary line, and the summary gains `, N refreshed` only when a gate refreshed. Exit codes are unchanged. What to do: a CI step that reads the BUDGET line from stderr must read stdout.
- **Behaviour change (error text):** a gate whose `[tool.py_ci_shared.gates.X]` table omits a required argument is an ERROR (exit 2, as before) that names the table and the missing parameters instead of a bare `TypeError`; a gate crash ends with `(at file:line; PY_CI_SHARED_TRACEBACK=1 prints the traceback)`; the missing-baseline and stale-entry messages name `py-ci-shared refresh <gate>` under the CLI (the pytest flag under pytest). What to do: nothing, unless a script matches the old message text.
- New `skip = "fail"` in `[tool.py_ci_shared]` (default `"ok"`, so green consumers stay green): a gate that skips because it cannot judge its input (a CHANGELOG without the section `changelog_promise_parity` scopes to, `import_side_effects` with no matching files, `sibling_floor_skew`, `tracked_secret_shapes` without its table) fails the run, exit 1. Under GitHub Actions a skipped gate also emits a `::warning::`. Additive.
- A gate may attach a note to its PASS (`_core.outcome.add_note`); `mutation_teeth` does so for a truncated or cached run, so the CLI shows it where `-W ignore` hid the `warnings.warn`. Additive.
- Config-error handlers in `cli.py` no longer log a `WARNING: substituted a fallback` line before their own message (nothing was substituted), and no log message hard-codes `file.py line N` any more.
- **Behaviour change (`fail_open_handlers`, new rule `gate_swallows_error`):** in a function whose name matches `gate_name_re` (`gate|filter|check|_ok$` by default), an `except` for `Exception`, `OSError`, `SyntaxError`, `ValueError` or a bare `except` whose whole body is `pass`, `continue`, `sys.exit(0)`, `pytest.skip(...)` or `print(...)` is a finding keyed `path::function::gate_swallows_error`. 0 findings on this repository, pyutilz and llm_bench. What to do: log at WARNING or above, raise, or mark the `except` line with `# best-effort: <reason>`; or accept the key with `refresh --grow`.

### Entry-point exit codes 2026-11-07 (audit 49)

- **Behaviour change:** `python -m py_ci_shared.import_cycles SRC_ROOT [PACKAGE]` now exits 1 on a cycle or an unparsed file (it exited 0 on every cycle), 2 with a one-line message on a missing root or no arguments (it was a traceback, exit 1), and prints paths prefixed with SRC_ROOT. `python -m py_ci_shared.teeth_sweep` exits 2 (was a traceback, exit 1, the "toothless" code) for an unreadable or malformed `--cases` file and for an empty case list. `python -m py_ci_shared.workflow_runner_labels` exits 2 (was 1 for a config error and 0 silently) on a repo with no workflow files, and prints a problem count; pass `--allow-empty` for the old pass. What to do: a script that relied on exit 0 from import_cycles must fix the cycles (or baseline them via the gate); a release script calling workflow_runner_labels in a workflow-less repo adds `--allow-empty`.
- `bandit_warn`, `advisory_warn` and `format_warn` (still always exit 0) print `skipped: <tool> is not installed (pip install <tool>)` instead of the "findings above are WARNINGS ONLY" banner when the tool is missing. The `function_length` floor message and `EmptyScanError` now name the config keys that fix them.

### Core and gate semantics 2026-11-07 (audits 41 and 42)

- **Behaviour change (more files scanned):** `_core.corpus.iter_files` in git mode keeps a TRACKED file under a directory named `build`, `dist`, `venv`, `node_modules` or `site-packages` (`src/pkg/build/m.py` was dropped from every gate's corpus without an unparsed finding). An untracked one, any file under a dot-directory and `__pycache__` stay excluded, and the walk fallback is unchanged. What to do: a repo with such a tracked package may see new findings from files that were never scanned; fix them or baseline them.
- **Behaviour change (more files scanned):** `_core.scan.scan_roots_excluding` (drifted_duplicate_functions, epsilon_padded_denominators, hash_fed_by_array_copy, latched_availability_flags, standard_stream_restore) matches its `exclude` fragments against the root-relative path. It matched the absolute path, so a checkout under a directory such as `my_tests_dir` parsed zero files and the gates passed. What to do: a checkout that lives under a directory containing an exclude fragment may now report findings it never reported.
- **Behaviour change (baseline files):** a baseline JSON with a duplicated key (`{"k": ..., "k": ...}`, a bad merge) now raises `BaselineError` (it was last-wins, silently changing a count), and a list baseline holding both the pair `["a", "b"]` and the string `"a|b"` raises (the two merged into one count). What to do: remove the duplicate entry.
- `line_has_marker` (the `# <gate>-ok:` opt-out of every gate that uses it) no longer takes text inside a multi-line string literal for a comment, so a docstring or fixture string that mentions the marker cannot suppress a finding. The parse and bytes caches add `st_ctime_ns` to the stat signature (a same-size rewrite with a restored mtime was served stale on POSIX; on Windows ctime is the creation time, so the gap remains there).
- `shared_mutable_placeholder`: new marker `# shared-mutable-placeholder-ok: <reason>` on the assignment or the `return` (or the comment line above), and a call of a class whose name ends in `Executor`, `Pool`, `Client`, `Session`, `Engine`, `Queue`, `Logger`, `ContextVar`, `Local` or `Manager` is no longer a placeholder. Findings only fall. `pickle_state_completeness`: new marker `# pickle-ok: <reason>` for a class that is never pickled. `drifted_duplicate_literals`: `# literal-set-ok:` now also exempts a `named-constant` and a `threshold` site, and integer type bounds (127, 32767, 65535, 2147483647) and significance levels (0.01, 0.025, 0.05, 0.1, 0.9, 0.975) join the ignored numbers. `no_source_text_tests`: a membership test whose right operand is a collection (set/list/tuple/dict display or comprehension, `.keys()`, a name ending in `s`, anything read from `.headers`) is not a probe. `hash_key_determinism`: a dict display with string-constant keys and `dataclasses.asdict(obj)` are fixed-order payloads. `secret_assertion_operands`: `key = "OMP_NUM_THREADS"` / `for name in ("A", "B")` followed by `os.environ.get(key)` is judged by the bound names. `env_flag_parsing`: a variable the same file also passes to `int()`, `float()`, `Path()`, `os.path.*`, `.split` or arithmetic is not a switch. `fail_open_handlers`: `silent_default_return` accepts `KeyError`, `IndexError`, `StopIteration`, `queue.Empty`, `ProcessLookupError`, `ZeroDivisionError` and `CancelledError` around a single statement. All of these only reduce findings; a baseline entry that no longer matches is reported stale, refresh it.
- The `Gate false positives 2026-11-06` entry on single-value parse guards was wrong (audit 41-F3): the code and `tests/test_fail_open_handlers.py` flag them on purpose since commit 70f2152; the entry is corrected in place.

## 1.23.9

### Interpreter-independent drift grouping 2026-11-07

- **Behaviour change:** `drifted_duplicate_functions` similarity no longer depends on the interpreter. It was computed on `ast.dump`, which Python 3.11 writes with empty `args=[]`/`keywords=[]` fields that 3.14 omits, so the same bodies scored 0.93 on 3.14 and 0.44 on 3.11. The bodies are now rendered by a canonical serializer that skips empty, unset and implicit-`Load` fields. On 3.11 the glossum `key_of` (sppas_it/phonitalia_it), `_phones` (duden_de/raevskaya_fr) and `_digest` (batching/prompt_clarity_a3) groups are now reported, as they already were on 3.14. What to do: a 3.11 consumer that was green may go red on those copies; consolidate them or add the name to `allow` with a reason.

### Gate false positives 2026-11-07

- **Behaviour change:** `source_text_assertion` no longer treats a call's result as source text when the text argument is a parameter that the same file's function only hands to `ast.parse`/`ast.walk`/`iter_child_nodes` (`read |= orm_reads(src, table_of)` with `orm_reads` parsing `source`). A test asserting on the table names found that way is not a source-text claim. A text argument that is returned, sliced or read in the function still taints the result, and a real file read through such a helper is still reported. What to do: nothing, unless a claim you had accepted is now absent from the baseline, which the refresh shrinks.
- Windows: `black_filtered_apply --check` passes Black an absolute stdin filename (a relative, missing path was dropped by Black on the Windows 3.9 leg, so `force-exclude` and `.pyi` mode silently did not apply), and the cached resolve anchors a relative path to the working directory before resolving it.

## 1.23.8

- New module `py_ci_shared.meta_test_utils` (additive): the meta-test building blocks (`consumer_corpus`, `public_top_level_symbols`, `capture_signature`, `capture_module_surface`, `findings_ratchet`, `unbacked_audit_dispositions`, `assert_fields_roundtrip`, `optional_scalar_fields`, `enumerate_test_files`, `scan_todo_markers`, `count_user_deferred_entries` and the rest of its `__all__`), moved here verbatim from `pyutilz.dev.meta_test_utils`, which no longer exists (no re-export in pyutilz). Registered as an internal module. It walks through `_core.corpus.iter_files_pruned` (no `walk-ok` marker, no baseline) and reads its ratchet baselines with stdlib `json`, so py-ci-shared still imports nothing from pyutilz. **A consumer must pin a py-ci-shared version that contains it** (autopsia `test`/`dev` extras and workflows, mlframe and glossum through `PY_CI_SHARED_DIR`). Its tests moved with it (`tests/test_meta_test_utils*.py`). See `audits/implemented/2026-11-05/meta_test_utils_move.md`.
- Tree walks no longer enter `.claude` (Claude Code's agent worktrees, each a COMPLETE copy of the repository; one consumer audit test took 19 to 30 minutes with about 20 of them). New `_core.corpus.iter_files_pruned(root, suffixes, exclude_dirs)` is the pruned walk; `llm_output_caps.numeric_output_caps`, `destructive_tests_throwaway_only` (conftest guards), `_mutation_runner` and `_mutation_speed` (test discovery), `contract_ledger.snapshot_files`, `ci_install_covers_entry_imports` (pytest paths), `dart_scanners.dart_files_under`, `deferred_entries`, `code_audit.column_no_write_path`, `code_audit.redundant_test_fit`, `code_audit.source_text_assertions` and `code_audit._todo_markers` use it (or `_iter_py_files`) whatever root they receive. **Behaviour change (fewer findings, only for a root that contains `.claude`):** a worktree copy is no longer read. `dart_files_under` lists in relative-path order and `snapshot_files` also leaves out `.claude`. `tests/test_no_unpruned_tree_walk.py` fails any new `rglob`, `glob("**")` or `os.walk` under `src/py_ci_shared` that is not in a pruning helper and carries no `# walk-ok: <reason>`. What to do: nothing; refresh a baseline that listed a file under `.claude`.
- `cuda_launch_geometry`: a call whose grid or block tuple holds a string or float constant (`itertools.product(("a", "b"), (3, 5), ...)`) is no longer taken for a kernel launch.
- New gate `cuda_launch_geometry` (additive): a kernel launch `f((grid,), (block,), (args,))` whose block tuple holds an integer literal other than 1, a module constant bound to one, or a local name bound once to one (`cuda-literal-block-size`). The best block size depends on the card (SM count, registers and shared memory per SM) and on the kernel's own registers and shared memory, so a literal tuned on one card is wrong on the others; take it from the device (occupancy over `num_regs` / `shared_size_bytes`, e.g. `pyutilz.performance.gpu_hw_launch.block_size_for`). Marker `# launch-ok: <reason>` on the first or last line of the call for a geometry the kernel fixes (a warp per item, a shared array sized by the block); baseline supported.
- New command `py-ci-shared tool pytest_run OUTFILE <paths and pytest options>` (additive): pytest with the flags a developer machine needs (`PYTHONUNBUFFERED=1`, `-s`, `--durations=200`, `--no-cov` and `-n 0` when the plugins are installed, `-p no:cacheprovider`), the whole output in OUTFILE ending with `exit=<code>`, `-q` refused. README "Running pytest on a developer machine" and CLAUDE.md "Running tests" say why each flag is there.

### Gate exemptions 2026-11-06

- `ddl_lock_safety` takes `applied_files` (additive, default empty): a `{repo-relative path: reason}` map for migrations already applied whose history must not change. Every finding of a listed file is dropped; a listed file that no longer exists under `sql_dirs` or has no finding is reported as `ddl-applied-exemption-stale`; an empty reason is a `ValueError`. Consumers that do not pass it see no change.

### Gate false positives 2026-11-06

- **Behaviour change:** `fail_open_handlers` `silent_default_return` no longer flags an `except` whose only body is a return, in a function whose name is a key, encode or freeze builder (`_key`, `_encode`, `_freeze_object`), when the handler catches no I/O error (a bare `except`, `OSError`, `subprocess`, `sqlite3.Error` or `Exception` still flags). Consumers whose baseline lists such a scope must refresh it (it only shrinks). What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- **Behaviour change:** `no_xfail_to_defer` `untracked-reason` no longer judges a `pytest.mark.skip`/`xfail` call bound to a name (`skip_fuzz = pytest.mark.skip(reason=...)`) in a scope that also has an `if` on a runtime condition (`config.getoption`, `os.environ`, `getenv`, xdist, fast mode): the marker is attached only while that condition holds. A marker with no such condition in its scope is still judged, and `xfail-not-strict` and `no-reason` still apply. Consumers: a baseline entry for such a marker no longer matches, so refresh the baseline (it only shrinks) to clear it. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- **Behaviour change:** `drifted_duplicate_literals` `literal-set` no longer counts a literal set whose line (or the line above) carries `# literal-set-ok: <reason>`: a row-count sweep grid measured for one kernel is a separate measurement, not a copy. Only the marked site leaves the group. Consumers: a baseline group that loses its last unmarked copy no longer matches, so the gate reports it as stale; refresh the baseline (it only shrinks) to clear it. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- **Behaviour change:** `fail_open_handlers` `admit_on_error` no longer flags a handler that logs at WARNING or above (a logger call or `log_throttle(..., logging.WARNING, ...)`) and stores a constant under the loop key (`out[i] = 0.0`): the failure is reported and a constant is recorded, not the element. A loud handler that keeps the element (`survivors.append(spec)`) stays flagged. Consumers: the baseline entries for such handlers no longer match, so the gate reports them as stale; refresh the baseline (it only shrinks) to clear them. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- **Behaviour change:** `default_via_or` no longer flags `x / (total or 1)`: a zero denominator replaced by the unit default is a deliberate guard, so the ratio is zero rather than an error. Only a unit default directly on the right of a division is exempt; `n / (d or 5)` and `n * (d or 1)` stay findings. The non-direct guard (`tot = s or 1`, then `/ tot`) stays flagged because it needs data flow the scanner does not track. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- **Behaviour change:** `fail_open_handlers` `silent_default_return` and `quiet_substitution` no longer flag four reasoned fallbacks: an `except ImportError`/`ModuleNotFoundError` handler (an optional dependency), an `except FileNotFoundError` handler (absence is a state), a handler whose returned value carries a message (`DatasetSummary(..., "not installed in this checkout")`, `f"unreadable:{...}"`), a handler in a function named for a cache, stamp, token, digest or signature (a miss the caller recomputes), and a handler that hands the caught exception to the caller (`error = e`). A handler catching `(ImportError, OSError)`, a bare `return None` on `OSError` in any other function, or a quiet fallback value stays flagged. On `autopsia` (the 62 files of audit `2026-11-05/gate_false_positives.md`) the findings fall from 95 to 50. Consumers: the shrink-only baseline now holds entries that no longer match, so the gate reports them as stale; refresh the baseline (it only shrinks) to clear them. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- **Behaviour change:** `drifted_duplicate_literals` takes a role word (`floor`, `ceiling`, `cap`, `tol`, `tolerance`, `mean`, `seed`, `ttl`, `window`, `prior`, `timeout`, `weight`) as generic, as it already does for `max`, `min`, `limit` and the unit words: `_PROBE_FLOOR` and `_WEIGHT_FLOOR` say what kind of number they are, not what they are about, so they no longer form a `named-constant` group. A subject word (`STALE`, `CAVEAT`) still groups. A tuple of calendar years (1900-2100) is a date, not a threshold set, like the dates the rule already ignores, in code and in text. On `autopsia/` the groups fall from 39 to 18 (per-package scan of the same tree). Consumers: refresh the duplicate-literals baseline (it only shrinks) to clear the stale groups. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- **Behaviour change:** `fail_open_handlers` `silent_default_return` no longer flags a reasoned fallback: a handler that catches only `sqlite3.OperationalError` around a read through `execute`/`fetchone`/`fetchall` (a local table or install that is not there). A broader `sqlite3.Error` and a try that makes no SQLite read stay flagged. (Correction 2026-11-07, audit 41-F3: this entry first also listed a single-value parse guard, `try: return int(x) except ValueError: return default`. Commit 70f2152 re-flagged those on purpose, as the 2026-11-04 per-key decision says, and `tests/test_fail_open_handlers.py::test_an_unparseable_value_that_returns_none_is_flagged` pins it: a parse guard is still reported.) On `autopsia` the sqlite exemption clears 8 baseline keys (scopes), not 13; the 5 value-parse keys stay. Consumers: those baseline entries no longer match and the gate reports them as stale; refresh the baseline (it only shrinks) to clear them. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.

### Gate false positives 2026-11-05

- `default_via_or`: a `getattr(obj, name, False)` flag is a boolean operand; a fallback that re-reads another field of the same receiver (`row.get("parsed") or safe_json_load(row.get("response"))`) is an alternative read; a string-valued getattr default and a literal-prefixed string concatenation are text fallbacks. **Behaviour change:** the glossum findings at `example_validation.py:518`, `translation_validation_log.py:153`, `_task_scorers.py:59,177 (_validator.py)`, `db_retry.py:243`, `_consolidate.py:168` disappear. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- `async_primitive_reinit_per_call`: a local bound to an entry of a module-level cache (`locks = _LOOP_LOCKS.setdefault(loop, {})`) is module-backed, so storing a freshly built lock into it persists the lock. **Behaviour change:** `glossum/core/loop_locks.py:36` disappears. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- `possibly_dead_import`: a name spelled as a string anywhere in the corpus counts as consumed, so a facade export listed in a contract checked with hasattr() is not dead. **Behaviour change:** `glossum/storage/orm_models/__init__.py:32` (PG_UUID) disappears. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- `broad_except_swallow`: a swallow inside a logging handler's `emit(self, record)` is the logging.Handler contract (emit must not raise), so it is not reported. **Behaviour change:** `glossum/llm/benchmark_mode.py:175` disappears. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- `resource_handle_safety`: a handle assigned to a name that the module closes with `atexit.register(name.close)` is not reported, as the process owns it until exit. **Behaviour change:** `glossum/scripts/_full_phase1_all_rounds.py:123` disappears. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- `resource_handle_safety`: an `async with aiofiles.open(...)` block counts as a context manager (`ast.AsyncWith`). **Behaviour change:** the 3 aiofiles findings in glossum (`frequency_importer.py:294,452`, `kaikki_importer/__init__.py:355`) disappear. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- New gate `cuda_kernel_pointer_types` (additive): a `__global__` function with a `double*` parameter and no `{REAL}` placeholder among its parameters (hard, `cuda-bare-double-pointer`), the same for `float*` (advisory, `include_advisory`), and a `"float" if X.dtype == ... else "double"` kernel-type probe whose `X` is never a launch argument by name (hard, `cuda-type-probe-not-launched`). A float32 buffer bound to a `double*` is read past its end; the context is poisoned and a later thrust call aborts the interpreter. Marker `// dtype-ok: <reason>` in the kernel string (or `# dtype-ok:` on the probe line); baseline supported. Found in mlframe: the `row_argmax` kernel read its float32 operands as double.
- Gate defects from audit 2026-11-04 step 8 (`audits/2026-11-04/37_step8_gate_defects.md`):
  **Behaviour change:** `assert_installed_matches_ci_pin` takes `pin_repo` instead of `repo`. The config layer filled any parameter named `repo` with the repo root, so the gate crashed (`'WindowsPath' object has no attribute 'rsplit'`). A `[tool.py_ci_shared.gates.ci_pin_version_skew] repo = ...` entry must be renamed to `pin_repo`.
  `env_flag_parsing` judges only boolean flags: a path, number, URL, host, credential or secret read is not reported, and a comparison counts only against a spelling of on/off.
  `secret_assertion_operands` treats `os.environ.get("NAME")` with a non-secret literal name as harmless, like the subscript and `getenv` forms.
  `validation_errors_echo_input` does not judge validators of a `BaseSettings` class (not a request path).
  `assert_modules_resolve_to_checkout` puts the checkout's own package first on `sys.path` (a worktree under an editable install of the main checkout no longer fails). What to do: rename a `repo = ...` key under `gates.ci_pin_version_skew` to `pin_repo`; for the gates named on the following lines, which report fewer findings, refresh their baselines.
- Gate defects of audit 2026-11-04, round 37, group 3 (concurrency and SQL), 37-F15..F18 and 37-F33:
  **Behaviour change (fewer findings):** `ddl_lock_safety` reads a `--   ALTER ...` paste-ready command only in the file's leading comment header; a commented-out statement below the first SQL statement is comment text and is no longer a finding.
  **Behaviour change (fewer findings):** `lock_held_across_io` no longer counts a cross-process file lock (`FileLock`, `portalocker`, `fcntl`, `claim_lock`, `try_claim_lock`, `*_file_lock`) as a thread lock; I/O under it is not a stall of other threads.
  **Behaviour change (more findings):** `check_then_act_outside_lock` treats a `with self._guard():` as holding a lock when `_guard` is a module function that takes a lock, so a test and a write under it are judged as one lock.
  `hash_key_determinism` does not report a `json.dumps` whose text is sent on the wire (a send, write or request call, or a `data`/`content`/`body` keyword): its digest names the exact bytes archived.
  `verified_then_reopened` does not treat a size or length check as verification, and accepts a reopen marked `# reopen-ok: <reason>`. What to do: for the fewer-findings gates above refresh their baselines; for `check_then_act_outside_lock` (more findings) fix each new finding or baseline it.
- Leftovers of audit 2026-11-04 (30, 33, 34, 35):
  `tests/test_mutation_speed.py` runs on a stand-in for pytest and the warm worker (17 tests, about 30 s instead of about 12 minutes); two real sweeps stay as `slow` tests that run on CI (`CI` is set) or with `PY_CI_RUN_SLOW=1`.
  `near_duplicate_function_body` generates candidate pairs from a prefix of each function's rarest shingles; the pairs, and so the findings, are identical (compared on py-ci-shared and pyutilz source).
  New internal `_core.open_audit` (`count_opens`, `python -m py_ci_shared._core.open_audit`) counts file opens per gate; `tests/test_open_audit.py` caps opens per file for the shared readers.
  **Behaviour change (fewer findings):** `unread_function_params` no longer reports a knob in a no-op override (`return self`/`return`/`return None` only) of a class that has a base class.
  `polars_null_equality` (advisory) also reports `pl.lit(None)` comparisons, `is_in([None, ...])` and `frame['a'] == frame['b']` on a visibly polars frame. Additive.
  New reusable workflow `gates.yml` (`py-ci-shared run-all` for the repo's enabled gates), off unless the caller passes `enabled: true`. Additive.
  `Canary.tokens` for 25 more gates (multi-shape teeth) and eleven more test files banned from `assert any(substring)`. Test-only. What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.
- `find_surviving_mutants` pays less fixed cost per sweep (audit 2026-11-04, 30-F1..F9). Default: the unmutated primary tests run once, in the warm worker, instead of cold and then warm (and once per extra `jobs` partition); the wider net's baseline runs only when a survivor needs it (`single_baseline=False` restores the old order); the checkpoint stores each mutant's killer file and line, and a resumed or partitioned sweep leads with the killers already learned. Opt-in: `timeout_factor`, `confirm_in_worker` / `cold_confirm_every`, `coverage_prune` (line map from one coverage run; mutants on unexecuted statements skip the primary run), `copy_ignore_patterns`, `ignore_addopts`. Additive; verdicts are unchanged. `HARNESS_VERSION` moves to 33.

### New gates from audit 32, 2026-11-04

- `njit_fastmath_nan` (opt-in gate): an `@njit`/`@jit`/`@vectorize` kernel compiled with NaN/inf-assuming `fastmath` (`True`, or a flag set with `nnan`/`ninf`/`fast`, literal or module constant) whose own body tests or produces NaN/inf. Marker `# fastmath-nan-ok: <reason>`. Additive.
- `ordinal_rank_scatter` (opt-in gate): `ranks[argsort(x)] = arange(n)` rank construction (tied values split by input order, NaN ranked highest) in a function with no tie vocabulary. Marker `# ordinal-rank-ok: <reason>`. Additive.
- `group_blind_split` (opt-in gate): a function with a groups-like parameter that builds KFold/ShuffleSplit/train_test_split without it (the `if groups is None` fallback branch is exempt). Marker `# group-blind-ok: <reason>`, config `allowed={path::function: reason}`. Additive.
- `oof_buffer_zero_init` (opt-in gate): an `oof`/`holdout` buffer built with `np.zeros`/`np.empty`/`np.ones` and filled per fold from a caller-supplied or non-partition splitter (locally built KFold/StratifiedKFold loops and coverage-checked buffers are exempt). Marker `# oof-zero-ok: <reason>`. Additive.
- `ml_api_contracts` (opt-in gate, three rules): `best_iteration` used as a tree count without `+ 1`, `argmax(...) == y_true` with no class mapping, and an sklearn estimator `__init__` assigning `self.<param>` something other than the bare parameter. Marker `# ml-api-ok: <reason>`. Additive.
- `njit_unsupported_calls` (opt-in gate): `typing.cast`, `np.median`/`np.nanmedian`, `warnings.warn` and logger calls inside `@njit`/`@jit`/`@vectorize`/`torch.jit.script` bodies; table replaceable (`unsupported=`) and extensible (`extra=`). Marker `# njit-ok: <reason>`. Additive.
- `truncating_discretisation` (opt-in gate): `if <distinct count of y> <= k: y = y.astype(int)` without an integrality check (round/floor/issubdtype), which collapses a fractional target to one class. Marker `# truncating-ok: <reason>`. Additive.
- `unseeded_rng_fallback` (opt-in gate, intended blocking): a function calling `np.random.default_rng()`, `RandomState()`, `random.Random()` or `np.random.seed()`/`random.seed()` with no seed (or `None`), i.e. a `rng=None` fallback to OS entropy. Marker `# rng-entropy-ok: <reason>`, config `allowed={path::function: reason}`, `allowed_functions` patterns, `exclude` path fragments. Additive.
- `caller_frame_mutation` (opt-in gate, ADVISORY: warns with `CallerFrameMutationWarning` by default, `advisory=False` fails or ratchets against a baseline): a function that mutates a frame-named parameter (`X`, `df`, `data`, `frame`, `X_*`, `*_df`) in place (`X[col] = ...`, `.loc[...] =`, `del X[col]`, `X.columns =`, `inplace=True`) without rebinding it to a copy. Exempt by function name (`inplace`, `in_place`, `mutate`) or docstring (`in place`, `mutates`, `modifies`). Marker `# frame-mutation-ok: <reason>`, config `allowed`, `frame_params`, `exclude`. Additive.
- `loop_invariant_cast` gains an opt-in second rule set (`heavy=True`, rule `loop-invariant-heavy-call`): `np.argsort/sort/unique/lexsort/quantile/percentile/median/bincount/cumsum/corrcoef` and `scipy.stats.rankdata` (plus the `x.argsort()`-style methods) inside a loop body whose every operand, positional and keyword, is loop-invariant (no call in an operand, no operand name rebound or mutated in the loop, not under an `if`/`elif`/ternary that reads a loop-variant name). Marker `# loop-invariant-ok`; `heavy_funcs=` replaces the table. The default (`heavy=False`) is unchanged. Additive.
- `numeric_edge_matrix` (library): `assert_edge_contract(fn, expect=..., twin=...)` runs a metric or kernel over empty, one-row, constant, single-class, all-NaN, some-NaN, inf, ties, float32-extreme, subnormal and zero-weight inputs, forbids ZeroDivisionError/IndexError/RuntimeWarning, requires NaN or ValueError on empty and all-NaN input, and compares a CPU/GPU twin; `assert_population_covered` fails when a public function is neither covered nor skipped with a reason. numpy is imported lazily. Additive.
- `target_leak_canary` (library): `assert_no_train_target_leak(make_transformer)` fails when a feature builder correlates with an independent noise target on its own training rows; `assert_oof_scores_at_chance` is the stacker variant (training-row AUC of out-of-fold scores on noise labels). Additive.
- `cache_key_sensitivity` (library): `assert_key_sensitive(key_fn, base, sensitive, insensitive)` requires the key to move with every result-changing argument, stay put for the insensitive ones, be deterministic, and every parameter of the key function to be declared one way or the other. Additive.
- `estimator_invariants` (library): `assert_column_order_invariant`, `assert_n_jobs_invariant` and `assert_frame_type_parity` fit estimators from a factory and compare outputs across column order, worker count and frame type. Additive.
- `find_surviving_mutants(..., checkpoint_path=...)` records every judged mutant to a JSON-lines file as its verdict lands, keyed by the sweep's fingerprint. A sweep killed midway resumes from it: the mutants already judged are not run again, and their survivors, coverage gaps and budget are replayed onto the current objects. Additive: without `checkpoint_path` nothing changes. `HARNESS_VERSION` moves to 32.
- `mutation_teeth` logs each surviving mutant at WARNING as its verdict lands, not only when the sweep ends, so a sweep that runs for hours can be read while it runs.
  Additive: verdicts, the returned `MutationRun` and the cache key are unchanged, and the sweep prints nothing new on a clean run. `HARNESS_VERSION` moves to 31, so a cached
  verdict computed by version 30 is recomputed once.

### Gate defects 2026-11-04

Step 8 consumer reports (`audits/2026-11-04/37_step8_gate_defects.md`). Each entry is a false positive or a missing marker; the gate now honours the marker the consumer already wrote.
- **Behaviour change:** the text corpora behind `skip_as_pass` and `comment_repo_paths` (and every gate built on `read_text_corpus`) skip a binary file (a NUL in its first 8000 bytes: an image, an archive, a profile) instead of reporting it as unreadable text. Undecodable text is still an unreadable finding. New helper `_core.read_text_if_not_binary`. What to do: nothing; refresh a baseline that listed a binary file as unreadable.
- `skip_as_pass` flags a `SKIPPED` marker only when the printed message begins with that word; a warning that merely contains "skipped" and exits 0 is not a finding.
- `machine_specific_paths` no longer reads a sed expression such as `s://.*::` as a `db-url`: the user part of a DSN excludes `*`, `\`, `^`, `$`, brackets and braces, and the password part excludes `*` and `\`. A real DSN with an inline password is still a finding.
- `fail_open_handlers` `silent_default_return` does not fire when the handler returns the bound exception or a part of it (`return exc.sqlstate`): that hands back the failure's own data.
- `sentinel_or_fallback` honours `# falsy-ok: <reason>` on a conditional expression (`x.seed if x.seed else DEFAULT`) as its docstring promises, not only on an `or` chain.
- **Behaviour change:** `import_cycles` exempts a cycle when a member module's first line carries `# audit-exempt: import_cycle -- <reason>` (the reason is required, as for every `audit-exempt` marker). What to do: refresh the gate's baseline with its refresh command so the entries that no longer fire are pruned (a stale entry fails by default); nothing else.

### Gate quality 2026-11-04

Audit 33 (`audits/2026-11-04/33_existing_gate_quality.md`). Every change makes a gate stricter or removes a false positive; the entries that can turn a green consumer red are marked.
- `ImportAliases.from_tree(tree, scoped=True)` is an opt-in scope-aware mode: an import binds only the scope it is written in, a parameter or non-import rebind shadows it (the name resolves to `None`), and `p = pickle` / `L = pickle.loads` resolve one hop. The default is unchanged for the other ~57 users. `unsafe_deserialization`, `naive_utcnow`, `stdlib_json_ban`, `hardcoded_seed_in_library`, `swallowed_exceptions` and `module_reload_safety` use it, and `naive_utcnow` exempts `arrow`/`pendulum` only when really imported.
  **Behaviour change:** those six gates now report a use that a stray function-local or later import of the same short name used to hide; fix the site or add the gate's marker. What to do: fix the site or add the gate's marker, as stated.
- **Behaviour change:** the text-ratchet gates (`skip_as_pass`, `wallclock_test_waits`, `git_child_env`, `guard_without_fixture`) report a file that is not valid UTF-8 as `<rel>: unreadable` instead of skipping it, and number identical lines in one file (`key`, `key #2`, `key #3`) instead of collapsing them to one key. Refresh the baselines once so accepted duplicates are recorded. What to do: refresh the four gates' baselines once.
- `phantom_markdown_links`, `comment_repo_paths` and `docs_inventory_parity` compare path case exactly (`_core.exists_exact_case`): a wrong-case link that passed on Windows/macOS now fails everywhere. **Behaviour change** for Windows/macOS consumers only. What to do: rename a link or path whose case differs from the file on disk (Windows/macOS consumers only; everyone else already failed).
- **Behaviour change:** `swallowed_exceptions` judges `with contextlib.suppress(Exception|OSError|...)` like the equivalent silent handler, and no longer exempts every handler in a `finally`, `close`, `__exit__` or `__aexit__` (only release-type calls, `__del__` and `emit` stay exempt). What to do: fix each new finding, or record it in the baseline with the gate's refresh command.
- **Behaviour change:** `unsafe_deserialization` requires the earlier hash/verify call to concern the loaded value (an unrelated `sha256` no longer counts), reports `pandas.read_pickle`, `pickle.Unpickler(fh).load()`, `marshal`, `shelve.open`, `jsonpickle.decode`, ruamel `typ='unsafe'`, keras `safe_mode=False`, a non-literal `torch.load(weights_only=...)`, and loads in class bodies and lambdas. What to do: fix each new finding, or record it in the baseline with the gate's refresh command.
- **Behaviour change:** `rollback_then_continue` treats only a constant / empty literal / no-argument constructor assignment as an accumulator reset (`msg = str(e)` and `n = n + 1` no longer exempt) and sees `*rollback*` helper calls. `ci_workflow_timeout_gate` rejects `timeout-minutes` of 0, a negative, a non-integer, 360 or more, or more than `max_minutes` (default 120). What to do: fix each new finding, or record it in the baseline with the gate's refresh command.
- **Behaviour change:** `fail_open_handlers` (`extend/add/insert/+=/setitem/yield` admissions, flag-then-return), `hardcoded_seed_in_library` (module constants, folded expressions, `rs`/`rng_seed` parameters, `**{"random_state": 7}`, lambdas; the fall-through after `if seed is not None: return` is the default), `wallclock_test_waits` (ast mode resolves imports, `asyncio`/`trio`/`anyio` sleeps, Dart without `const`), `machine_specific_paths` (DSNs of any scheme, folded concatenation, bytes, `.env`/`.json`/`.sh`/`.ps1` files), `latched_availability_flags` (`HAVE`/`USE`/`OK`/`GPU`-style names, cached falsy probes), `sentinel_or_fallback` and `hardcoded_token_ceilings` (assignments, once-bound constants, `2**12`, camelCase, `max_new_tokens`/`num_predict`), `discarded_model_copy` (dropped result, tuple targets, `dataclasses.replace`, module scope), `env_flag_parsing` (two-step reads, walrus, `bool()`, aliases), `predictable_tmp_path` (variables, f-strings, `/tmp` literals), `ddl_lock_safety` (`ADD PRIMARY KEY/UNIQUE`, `SET NOT NULL`, `SET LOCAL` ends at COMMIT), `skip_as_pass` (bare `exit`, `sys.exit()`, `SystemExit(0)`, `tools/`, `.github/`), `lock_held_across_io` (cursor round trips, `write_text`, `asyncio.sleep`, mutex names), `no_xfail_to_defer` (an unconditional skip needs a tracked reason), `epsilon_padded_denominators`, `hash_fed_by_array_copy` and `gpu_timing_sync` all report shapes they missed; refresh the affected baselines. What to do: fix each new finding, or record it in the baseline with the gate's refresh command.
- Fewer false positives: `naive_utcnow` (a parameter named `arrow`), `identity_comparisons` (a name rebound to a non-string), `workflow_runner_labels` (a label in `run:`/`name:` text), `env_flag_parsing` (backend selectors and `or "default"`), `gpu_timing_sync` (`.cpu()`/`.item()` end a timed region), `line_has_marker` (the opt-out must be in the real comment, not a string literal; **Behaviour change**: a line that relied on a `# marker` inside a string now reports). What to do: refresh the affected baselines; move a gate marker out of a string literal into a real comment.
- `vacuous_loop_assertions` counts unittest `self.assert*`/`self.fail` as checks and floors. Canary teeth: `Canary(tokens=(...))` requires EVERY seeded shape to be named; `swallowed_exceptions` and `unsafe_deserialization` canaries now seed one site per shape.

### Speed and self meta-tests, 2026-11-04

- Scan speed, output unchanged: the code-audit scanners walk through one memoised walk (`_core.node_index.walk` now caches any subtree, `code_audit._base.walk_nodes` / `child_nodes`) and one parse cache (`_safe_parse` is `_core.source.parse_file`); a pyutilz/src scan takes about 35 percent less wall time and found the same findings. `_core.source.read_bytes_cached` serves repeated reads of an unchanged file from memory (5.8x fewer opens in a gate-suite pattern). A shrink-only test keeps raw `ast.walk` out of `code_audit/`.
- **Behaviour change (more files parsed):** the code-audit scanners now decode source as the interpreter does (BOM, PEP 263 cookie), so a BOM-prefixed file that they used to skip as unparsable is scanned. A consumer may see new findings in such files; fix them or baseline them. What to do: fix or baseline the new findings.
- `budget = "warn"` now also prints a BUDGET summary line, a GitHub warning annotation per gate over budget and a job-summary list; the exit code is unchanged.
- `py-ci-shared tool <module>`: a `main` returning anything but `None` or an int exits 2 with a message instead of 0; a `KeyError` raised inside a gate keeps its traceback instead of exiting 2.
- `config_drift_check` covers every consumer of `configs/consumers.toml` (private ones with `CONSUMER_READ_TOKEN`), and a consumer without `[tool.ruff]` / `[tool.mypy]` is no longer reported as diverging on it.
- `_consumers checkout --fail-on-skipped-private`; the scheduled consumer-pins job uses it (manual runs can set `allow-skipped-private`).
- `adoption_matrix` counts pre-commit hook ids and gate names listed in `.py` files, and prints ranked gaps, unadopted modules, Python consumers without a gate runner and reusable workflows a consumer does not call (`ranked_gaps`, `is_python_repo`, `has_gate_runner`).
- `lint-blocking.yml` reports tools its inputs skip (interrogate, deptry, zizmor); `self-ci.yml` has non-blocking Windows legs for Python 3.9 and 3.13.
- New self meta-tests: `tests/test_self_api_hygiene.py` (annotations, docstrings, `__all__`, library `print`, import-time calls, shrink-only baselines) and an exemption-validity check in `tests/test_gate_teeth.py`.

### New gates from audit 31, 2026-11-04

- `duplicate_test_body` (`assert_no_duplicate_test_bodies`): two `test*` functions in one file/class with identical body, decorators and signature (opt-in, default off).
- `definition_after_entry_guard` (`assert_definition_after_entry_guard`): a module-level def/class below a `__main__` entry guard whose body calls a module name (NameError only when run as a script).
- `verified_then_reopened` (`assert_verified_then_reopened`): a function verifies a file by path (sidecar/hash) and then opens the same path again to load it (TOCTOU).
- `state_before_work` (`assert_state_before_work`): a schedule stamp (`last_/next_ full|sweep|run|scan|cycle|refresh` = clock) or progress counter (`processed|written|...` `+=`) written in the statement just before the call it gates (configurable regexes, restore-in-except exemption).
- `systemexit_in_library` (`assert_no_systemexit_in_library`): `sys.exit`/`os._exit`/`raise SystemExit` inside a function of a module with no `__main__` guard, or of a function imported by name elsewhere; entry names, opt-in `exit*` params, `# exit-ok: reason` and test files are exempt.
- `optional_collaborator_wired` (`assert_optional_collaborator_wired`): a `*_memo`/`*_cache`/`*_fn` parameter defaulting to `None` that every non-test call site omits or passes as literal `None` (positional and keyword binding, `self` skipped, ambiguous names and `*args` calls treated as wired).
- `cli_flag_spelling` (`assert_cli_flag_spelling`): one flag stem registered as `--a-b` in some `add_argument` calls and `--a_b` in others; a call listing both spellings is the accepted alias.

## 1.23.7

- `release_guard` and `code_audit`: `find_surviving_mutants` / `assert_revert_fails_tests` refuse an absolute path; the `code_audit` gate honours in-place `audit-exempt` markers before the baseline comparison. No consumer action.

## 1.23.6

- Dash plugin entry points are read on Python 3.9; several audit scanners are faster with the same findings. No consumer action.

## 1.23.5

- Behaviour change: an `audit-exempt` marker needs a reason of at least 20 characters, and the source-text gate honours a justified per-line marker. What to do: lengthen any shorter reason, or nothing.

## 1.23.4

- `redundant_test_fit` reads a test file's text outside the loop; no finding changes. No consumer action.

## 1.23.3

### New gates from audit 32, 2026-11-04

- `contract_ledger` gained five helpers for contract ratchets: `assert_documents_identical` / `document_diff` / `canonical_json` (a committed JSON document, for example an OpenAPI fixture, must equal the live one in full; the failure lists each added, removed and changed path, so a new property on an existing schema is named instead of passing), `promise_message_ids` (catalogue messages containing a promise word as a whole word), `missing_test_references` (ledger rows that name a test that does not exist, resolved by parsing the file), and `value_mismatches` (a ledger's expected values against what the code emitted). Additive.
- **Behaviour change (moved, no shim):** the code-audit CLI (`python -m py_ci_shared.code_audit`, module `py_ci_shared.code_audit.cli`) and the field/text agreement record checker (`py_ci_shared.code_audit.field_text_agreement`) moved here from pyutilz, which no longer re-exports them. Import them from their new paths. The CLI's `--format json` output now comes from the standard library `json` with 2-space indent, sorted keys and unescaped non-ASCII, so its bytes can differ from the former `pyutilz.core.jsonlib` output while carrying the same data. What to do: import from the new paths; compare `--format json` output by its data, not its bytes.
- **Behaviour change (fewer findings):** `source_text_claims` stopped flagging four shapes that are not claims about source text. (1) A name the assertion
  itself uses as a mapping (`x["key"]`, `x.get(...)`, `.items()`, `.keys()`, `.values()`): a string has none of those, so it holds parsed data. (2) A file whose path
  literal ends in a data suffix, now including `.xml`, `.tsv`, `.xsd`, `.svg`, `.obo`, `.owl`, `.rdf`, `.ttl`, `.fasta`, `.pdf`, `.gz`, `.parquet`, `.pkl`, however the path
  is built (`Path(__file__).parent / "fixtures" / "x.xml"`). (3) `loads` / `load` / `safe_load` from a module named for a data format, so a project's own
  `from pkg import _json as json` counts as a deserialiser. (4) `f(...) == expected`, where `expected` is read text and the call neither reads nor takes it: a golden-file test
  measures the function. Substring, regex and integer-index checks on source text, a reader on the call side and a text method of the value are flagged as before.
  A consumer's `source_text_assertion` baseline may now list entries that no longer fire: refresh it (it only shrinks). What to do: refresh the `source_text_assertion` baseline.
- The `additive_epsilon_denominator` scanner honours `# audit-exempt: additive_epsilon_denominator -- <reason>` on the division's line, like the
  other scanners. Before, the marker was silently ignored for this check, so a pad that cannot matter could only be hidden by rewriting the
  expression. Additive: a line without the marker (and a reason) is flagged as before.
- **Behaviour change:** the code-audit detectors and their registry now live in `py_ci_shared.code_audit`. The
  `code_audit_meta` gate runs them from here, so a consumer's gate results follow the py-ci-shared pin instead of the
  pyutilz pin. The rules are the same code (copied byte for byte, then modernised to `collections.abc` and built-in
  generics). pyutilz keeps `pyutilz.dev.code_audit.*` as aliases, so existing imports still work. To keep the old
  behaviour while you move, pin py-ci-shared to the release that carries this and rebuild the code-audit baselines once. What to do: after bumping the pin, rebuild the code-audit baselines once.
- `stale_comment_age.assert_no_stale_todos` takes `allow_unparsed` (default `True`: an unreadable file is still scanned with a lossy decode,
  as before; `False` reports it as a problem and checks nothing in it) and `min_files` (default `0`: a scan that read fewer files than the floor
  reports it). `test_partition_reachability.assert_partitions_reachable` takes `allow_unparsed` (default `False`: an unreadable runner or spec
  file fails with its name, as it always did; `True` skips it) and `min_files` (default `0`). Defaults keep every existing call's behaviour.
- `repo_hygiene.assert_repo_hygiene` takes `min_files` (default `0`): a pass that read fewer text files than the floor reports it. Pass it to opt in.
- `gate_contract.NEVER_PARSES` and `NO_CORPUS` name the corpus entries that cannot take `allow_unparsed` or a floor, each with its reason.

## 1.23.2

- New library `contract_ledger` (`src/py_ci_shared/contract_ledger.py`): the shared mechanism behind the 2026-10-21 contract ratchets in
  autopsia. A committed JSON ledger lists every value a contract surface can emit (a response literal, an HTTP status and its
  Retry-After behaviour, a file that stores user text); `ledger_gaps` and `ledger_entry_problems` report the values with no entry or a
  malformed one; `assert_fixture_fresh` fails a stale committed fixture; `store_writers` runs a probe and lists every file it created or grew.
  Additive: no existing gate changes.

## 1.23.1

- Behaviour change: `.github/actions/install-pyutilz` without a `pyutilz-ref` input installs the pyutilz commit the calling repository's own `pyproject.toml` pins, not py-ci-shared's pin. A repository with no pin, or with two different pins, now fails with a message; set the input to the commit you mean. What to do: set `pyutilz-ref` when the repository has no pin or two pins.
- Behaviour change: the eight lint tools `lint-blocking.yml` runs (actionlint-py, zizmor, codespell, yamllint, bandit, vulture, interrogate, deptry) now default to the exact versions in `tool_versions.py` when a consumer leaves its `*-version` input empty, instead of the newest PyPI release at run time. A consumer that wants a different version sets the input. Each version is at least two weeks old at the time it is chosen. What to do: set the tool's `*-version` input when you need another version.
- Behaviour change: `phantom_code_references` no longer reports nine classes of false positive (Python protocol names, standard vocabulary
  codes, errno constants, external data file names, one-character symbols, names the repo spells out as strings, bare `self.x` attributes,
  `table.column` pairs spelled in SQL). On the autopsia tree 901 findings become 494. A consumer baseline recorded against the old scanner
  now has entries that no longer fire: rebuild it from the new scanner (`PYTHONPATH=. python tests/test_meta/<test>.py`), do not hand-edit it. What to do: rebuild the baseline with the new scanner, as stated.

## 1.23.0

- Security audit of 2026-10-20 (`audits/implemented/2026-10-20/`, 39 findings, all dispositioned in `audits/TRACKER.md`). The consumer-visible changes:
  - **Behaviour change:** a `[tool.py_ci_shared]` corpus entry that resolves outside the repository root (an absolute path, or `..`) is now a `ConfigError`.
    Move the file inside the repository or drop the entry; a gate used to read it silently.
  - **Behaviour change:** `iter_files` skips symlinks. A tracked link to a file outside the checkout used to be read as a corpus file; a gate that counted
    such links will see fewer files.
  - **Behaviour change:** `load_consumers` rejects a `name` or `repo` that holds a separator, a `.`/`..` component, `?` or `#`.
  - **Behaviour change:** `mypy_gate` fails when mypy runs longer than 30 minutes, `black_filtered_apply` raises after 10 minutes, and the warn-only runners
    (`advisory_warn`, `bandit_warn`, `format_warn`, `vulture_warn`) report `skipped` after 10 minutes (15 for pip-audit), instead of hanging the hook.
  - **Behaviour change:** ruff, bandit, vulture, pip-audit and black run as `python -I -m <tool>`, so `PYTHONPATH`, the user site and the working directory are
    not on their `sys.path`. mypy is left as it was: a repository-local mypy plugin must be importable from the working directory.
  - `env_example_round_trip` and `corpus_drift` no longer print a committed value or the text of an exception; they name the field and the exception type.
  - `release.yml` keeps no credential in `.git/config` (the token reaches only the tag push), and the rollback job runs only from `master`.
  - The gate cache moved from the shared temp directory to `~/.cache/py_ci_shared/gate_cache`; `api_floor` keeps vermin's output per file digest in
    `~/.cache/py_ci_shared/vermin` (a warm run on this repository: 0.8 s, was 17 s).
  - `env_write_restore` accepts `# env-write-ok: <reason>` on a deliberate write.
  - Four regexes that backtracked on crafted input (the Dart empty-catch body was exponential) are linear. What to do: move or drop an out-of-root corpus entry; fix a malformed `name` or `repo` in consumers.toml; expect `skipped` after the new timeouts; a repository-local plugin of ruff, black, bandit or vulture must be a regular install (they no longer see `PYTHONPATH`).
- The test suite runs on the machine's spare cores by default: `tests/conftest.py` passes `worker_budget.available_workers()` to pytest-xdist when it is installed
  (`pytest-xdist` is now in the `dev` extra). `PY_CI_WORKERS=1` gives one worker. The CPU share (rounded half up) is then capped so each worker has 4 GiB of
  free memory, never below one: a worker that starts without it pages, and the next worker's DLL loads fail with an error that names no memory.
  The memory per worker is set per repository: 4 GiB by default, 2 GiB for this suite (`available_workers(ram_per_worker_bytes=...)`).
- The tests that start a Postgres server (`xdist_group("postgres")`) run on one worker under xdist, so the session has one server, not one per worker. The
  mode is added to the arguments the workers start from (see the `pytest_cmdline_main` note in `tests/conftest.py`). Tests that need an isolated schema take
  a `fresh_database()` on the session server (`py_ci_shared.embedded_postgres`). The lifecycle test (`test_a_real_server_starts...`) keeps its own start.
- Fixed: `tests/conftest.py` called `bound_randomly_reseeders()` without the session config, so the skip for a session without pytest-randomly never ran
  there and every pytest start imported thinc, torch and cupy (about 7 s). Every nested pytest run of `test_scaffold` paid that three times: 137 s to 51 s.
- New: `tests/test_pytest_startup_is_light.py` starts a real pytest without pytest-randomly and fails if thinc, torch or cupy get imported (the bug the next entry fixes).
- `test_run_hands_the_command_its_dsn` checks the handoff with a stand-in DSN instead of starting a server (26 s to under 1 s).
- Fixed: a Postgres server whose test process was killed (a crashed xdist worker, a timeout) outlived it. `embedded_postgres` now stops and deletes the
  data directories of dead owners at the next start (`owner.pid`); live owners are left alone. `psutil` is in the dev extra.
- Fixed: the mutation worker turned a KeyboardInterrupt in a request into an error reply and went on serving; an interrupt now ends the worker.
- `mutation_teeth` is under the 1000-line budget: the per-mutant verdict (`_judge`, `_primary_verdict`, `_check_unmutated`, `_group_twins`, `_wider_net`, `_module_names`,
  `PathArg`) moved to `_mutation_sweep.py`; `mutation_teeth` re-exports what tests and callers use. Harness version 17.
- `exc.line or 1` in 25 modules now maps only a missing line to 1 (`exc.line if exc.line is not None else 1`); a line 0 is no longer rewritten.
- Refactor: the mutation sweep's per-mutant verdict is split into helpers (`_judge`, `_primary_verdict`, `_check_unmutated`, `_group_twins`, `_sweep_in_sandbox`),
  clearing two C901 findings. Decisions and budget accounting are unchanged; the harness version is 16 because its tracked files changed.
- `embedded_postgres` logs a warning when psutil is missing, so the reaper's no-op is visible.
- `stale_comment_age`: `warn_days=0` is a zero-day window, no longer rewritten to 7 (a sentinel `or` that the self-audit reports as P1).
- Handlers that substitute a fallback value log it at WARNING (27 self-audit findings): `_mutation_worker`, `cli`, `closed_audit_rounds`, `commit_metadata`, `consumer_import_census`, `dart_scanners`, `epsilon_padded_denominators`, `hash_fed_by_array_copy`, `mutation_teeth`, `required_check_contexts`, `workflow_runner_labels`, `_ci_install_parts`, `adoption_matrix`, `corpus_drift`, `git_dependency_pins`, `offline_suite_without_credentials`, `phantom_code_references`, `resource_leak_checks`, `schema_snapshot_parity`, `sibling_floor_skew`, `baseline_trend`, `required_check_contexts`. Unreadable-file fallbacks that are deliberately best-effort carry a `# best-effort:` reason.
- Registry: `_mutation_sweep` is declared internal to mutation_teeth.
- Gate results are cached on disk: a PASSED result is not re-run while nothing in the repository changed (the key is the gate, its arguments, the package version and a digest of the tree; FAILED, refresh and network gates always run; `PY_CI_SHARED_NO_CACHE=1` turns it off). The repeat of the package's own gates: 33 s to 12 s.
- `stale_source_citations` on the mlframe tree: 192 s to 57 s with the same findings. The token list of a file is computed once (three passes read it), files
  without a `.py:` text are not tokenized (no citation pattern can match them), statement spans, docstring lines and split source lines are computed once per tree.
- Self gate: `comment_repo_paths` runs on this repository (roots `tests/`, `.github/`; code and config files only). Its roots now accept the path form that config tables produce. About 50 illustrative or stale path references in docstrings and comments were reworded.
- Fixed: `test_cwd_sys_path_and_warnings` depended on `warnings.simplefilter("ignore")` changing the filters, which it does not when the session already ignores
  warnings (`pytest -W ignore`); the probe now installs a filter no caller has.

## 1.22.13

- New opt-in gate `import_time_global_side_effects`: a module-level statement (outside `if __name__ == "__main__":` and any function) that changes
  process-global state for everything imported after it: `logging.disable`, `basicConfig(force=True)`, root-logger handler/level surgery, a blanket
  `warnings` ignore, assignment to `sys.stdout`/`stderr`/`stdin`, `os.chdir`, `locale.setlocale`, `signal.signal`. `imported_by="tests"` limits the
  check to modules a test imports (the precise form for a scripts directory). Found when a test importing a CLI script dropped every INFO/WARNING
  record in all xdist workers (78 failures in the Glossum backend).
- Fixed: `guard_population` on Windows under Python 3.9 sliced `Path.parents` while finding Git's bash, which 3.9 cannot, so every guard
  raised `TypeError`. Found by running 3.9 on Windows locally (self-ci runs 3.9 on Linux only).

## 1.22.12

`lock_held_across_io` honours a reviewed marker: a call that must stay under a cross-process file lock carries
`# lock-io-ok: <reason>` on its own line, with a non-empty reason. A marker without a reason does not suppress the finding.

Four new gates for concurrency and test-quality defects, and one new rule in `fail_open_handlers`: `lock_held_across_io`,
`check_then_act_outside_lock`, `no_source_text_tests` and `shared_mutable_placeholder`.

Behaviour change: `fail_open_handlers` has a fifth rule, `silent_default_return`, an `except` handler whose whole body is one
`return` and that logs nothing. A gate already on `@v1` that scans a file with such a handler now reports it. What to do: log
the failure at WARNING (or raise), or mark the `except` line `# best-effort: <reason>` when the fallback cannot change a result,
then refresh the baseline if the handler is accepted.

Behaviour change: `code_audit_meta.assert_no_new_code_audit_findings` fails when a pyutilz code-audit scanner raises, instead
of counting the crashed scanner as "no findings" (it calls `pyutilz.dev.code_audit.registry.run_all_checked`). What to do: fix
or exclude the scanner the failure names. With a pyutilz older than `run_all_checked` the gate warns and keeps the old
behaviour; upgrade pyutilz (the `[dev]` extra and `install-pyutilz` now pin `ec8f2bd`) to get the check.

- New gate `comment_repo_paths`: a comment (`#` in shell/YAML/TOML/INI/Dockerfile/`#!` scripts, `//` in Dart/JS/TS,
  Python comments and docstrings) that names a path under `tool/`, `tools/`, `scripts/`, `.githooks/` or
  `.github/scripts/` must name a file or directory that exists under the repo root. Glob and template tokens and
  past-tense lines ("renamed", "removed", "no longer"...) are skipped; an unparsable `.py` is reported. Opt-in.
- New gate `nginx_location_headers`: a `server`/`location`/`if` block with its own `add_header` must repeat every header
  an enclosing block sets, since nginx then drops the inherited set; an `include` where headers matter is reported
  unless `resolve_includes=True` reads it; `required=` names headers every `server`/`location` must end up with.
  Unbalanced braces are an unparsed file, not a pass; `.conf.template` files with `${VAR}` parse. Opt-in.
  `exempt={selector: reason}` exempts a `location` (selector exactly as written) from the dropped-header and `required`
  checks; it must then carry `required_in_exempt`. An empty reason or a selector matching no location is a finding.
- New gate `validation_errors_echo_input`: a pydantic validator (`field_validator`/`validator`/`model_validator`/
  `root_validator`), or a helper it passes the value to, that raises `ValueError`/`TypeError`/`AssertionError`/
  `PydanticCustomError` (or asserts) with a message reaching the validated value (`len(value)` and the field name are
  fine), and a `RequestValidationError` handler that returns `exc.errors()` without dropping `input` for every error. Both
  put the rejected value into the 422 detail that clients log (autopsia, 2026-10-15). Keys are `path::function::shape`;
  shrink-only baseline. Opt-in.
- `phantom_code_references.count_claim_mismatches` also counts a bullet list naming one thing per item
  (`#   NAME - text`, `# - NAME: text`, `// * NAME - text`) under a claim line ending in `:`, and accepts any
  "<number> <word(s)>:" claim ("Two substitutions:") for such a list. Numbered lists are counted as before.

**Behaviour change**: `phantom_code_references` (`find_phantom_code_references`, `count_claim_mismatches`) now reads `#`
lines of `.sh`/`.bash`/`.zsh`/`.yaml`/`.yml`/`.toml`/`.cfg`/`.ini`/`.conf`/`.template` files, `Dockerfile*` and
extensionless `#!` scripts as comments (before, only `//`/`*` lines of non-Python files were read), and a bullet list
under a count claim can now disagree with it. A consumer that passes such files can see new findings. What to do: fix
the comment (a backticked name that does not exist, or a count that does not match its list), or keep those files out
of the `files` you pass.

`dart_scanners.scan_tappable_semantics` can tell two real tap-target exemptions from a missing `MinTapTargetBox`. Both are
checked, so neither lets an ordinary button opt out.

- `target_wrappers=[...]` (keyword argument): project widgets or `Widget name(...)` helpers that guarantee a compact WCAG 2.5.8
  AA target. A tappable inside one counts as wrapped only when the wrapper's own definition, found in the scanned files, sets
  both `minWidth` and `minHeight` to at least 24 (or to a `minTapTarget` constant). A named wrapper that is missing, or that
  does not constrain both axes, is a finding of its own.
- `// tap-target: inline-text - <reason>` on the comment lines directly above a tappable: WCAG 2.5.8's inline-target exemption.
  It holds only when the tappable's `child:` holds text alone (`Text`, `RichText`, `TextSpan`, semantics and text styling). A
  marker with no reason, or on a tappable whose child holds any other widget (`Icon`, `Padding`, `Container`...), is reported
  as an invalid exemption. The marker does not touch the role rule.

Nothing changes for a consumer that passes no `target_wrappers` and writes no marker. The source-text helpers moved to the
private `_dart_source` module and are re-imported by `dart_scanners`.

## 1.22.10

Regression fix in the opt-in `wallclock_test_waits` gate. 1.22.9 scanned a file under `test`/`tests` only when its name was
`test_*.py`, `*_test.py` or `*_test.dart`, so helpers there (`tests/conftest.py`, `tests/support/*.py`, `test/support/*.dart`,
`test/helpers.dart`) were skipped and a real `time.sleep(` or `Future.delayed(const Duration(milliseconds` in them was missed.
Now every `.py` and `.dart` file inside a `test`/`tests` directory is scanned. Outside one nothing is scanned, so exploratory
scripts stay out. The comment-line and docstring exclusions are unchanged.

Behaviour change (opt-in gate only): a wall-clock wait in a test helper is now a finding. What to do: if the gate is enabled and
it reports a helper's wait, remove the wait or record it in `tool/meta/baselines/wallclock_test_waits.json` with a note.

## 1.22.9

Two false-positive fixes in opt-in ratchet gates. Both gates are opt-in (`[tool.py_ci_shared] enable = [...]`), so a consumer
that has not enabled them sees no change.

- `guard_without_fixture`: a `tool/check*` guard named by a CI workflow (`.github/**/*.yml`, `*.yaml`) or a git hook (`.githooks/*`)
  is covered, not reported. Before, only `test/` and `tests/` counted, so a guard run only by CI was flagged. A guard named nowhere
  is still reported.
- `wallclock_test_waits`: only a `test_*.py`, `*_test.py` or `*_test.dart` file inside a `test`/`tests` directory is scanned, so a
  `test_*.py` exploratory script outside one is no longer a finding. A line whose stripped text starts with `#` is a comment, not a
  wait, and a line inside a Python module, class or function docstring is not a wait either. Dart files get no docstring check.

Behaviour change (opt-in gates only): both gates report fewer findings. An accepted baseline entry that no longer fires is reported as
stale and does not fail; prune it with the gate's refresh command. What to do: nothing, unless you enabled one of these gates and want
the stale entries removed.

- **Behaviour change** `git_child_env` (Dart): the call body was read from the closing quote of `'git'`, not from the call's `(`, so it
  ended at the first nested call's `)` or, with none, held no arguments at all; a scrubbed `environment:` map literal was reported as "passes no
  environment:". The body is now the whole argument list. A scrubbed `environment:` now also needs `includeParentEnvironment: false`: Dart
  merges `environment:` into the parent's environment otherwise, so the hook's `GIT_DIR` reaches the child anyway. Over noema_app,
  polyvocab_app and flutter_app_core this adds no finding. What to do: pass `includeParentEnvironment: false` next to the scrubbed map.
- **Behaviour change** `dart_scanners.scan_tappable_semantics` finds a spinner's labelling `Semantics(label:)`, a GestureDetector's
  announcing `Semantics(button: true / checked: / ...)` and a tappable's `MinTapTargetBox` by walking out through the widget's ENCLOSING calls
  (bracket nesting over string-masked source) instead of a fixed 400/600-character window. A label far above on the widget's own ancestor now
  counts (noema_app leaf_controls, polyvocab_app landing_navbar); a `Semantics` that is a closed SIBLING above the widget no longer does.
  `scan_hardcoded_ui_strings` skips a `label:` literal whose innermost enclosing call is in `non_ui_label_calls` (default `("retryTransient",)`,
  a retry log label that is never rendered). Over noema_app, polyvocab_app and flutter_app_core this removes three false positives and adds
  none. What to do: regenerate the `tappable-semantics` and `hardcoded-ui-strings` baselines so the entries that no longer fire drop out.
- `uncalled_functions` gains named exemption categories, declared once for every consumer: `CATEGORIES` (PUBLIC_API, FRAMEWORK_HOOK,
  PLUGIN_HOOK, SUPERSEDED, RETAINED_KERNEL, OPT_IN_SLOW, OFFLINE_HELPER, TEST_UTILITY, each with its meaning), an `Exemption(category, reason)`
  per name passed as `exempt=`, and `reexported_public_api(files, root)`, which lists what a package `__init__` re-exports (`from x import f` and
  `__all__`). `assert_no_new_uncalled_function(..., public_api_from_exports=True)` exempts those names as PUBLIC_API without a hand list.
  An exemption with an unknown category or an empty reason fails the gate. `ignore` keeps working for bare names. Additive: no consumer's
  green gate turns red.

## 1.22.8

- Five new **opt-in** ratchet gates, none in the default set: a repo enables each by name in `[tool.py_ci_shared] enable`, and
  only NEW violations fail; existing ones are recorded in the repo's `tool/meta/baselines/<gate>.json` with a note each.
  `skip_as_pass` (a tool/scripts/.githooks script that prints SKIPPED and exits 0), `wallclock_test_waits` (`Future.delayed` of a
  `Duration`, `time.sleep` inside a test), `guard_without_fixture` (a `tool/check*` guard no test names), `git_child_env` (a test's git
  spawn that does not scrub `GIT_*` from its environment) and `dup_baseline_percent_key` (a duplicate-body pair listed twice because only
  its similarity percentage moved). Enabling them in a consumer that already has violations needs its baseline first.

## 1.22.7

- New gate `emitted_vocabulary_literals` (`assert_emitted_vocabulary_literals`, `EmitSite`): every value a backend passes to a closed-vocabulary
  field at its emit sites (a callee name plus the keyword and/or positional slots) is a member of the vocabulary it publishes, and every published
  member is emitted somewhere (a class default of that field counts). Arguments resolve statically: literals, both arms of a conditional, module- and
  class-level string constants (also imported, absolute or relative), locals and tuples unpacked from a same-module function's returns. An argument
  it cannot resolve is a finding unless its source text is listed in `pass_through`. Generalized from Autopsia's `test_emitted_vocabulary_literals`
  (a `rebased` kind reached a client's screen untranslated); over Autopsia's tree with that test's two configurations it reports nothing, and one
  planted literal at a `ModeratorDisclosureOut(kind=...)` site is reported along with the published member it displaced.
- `version_tag_currency.find_lock_pin_problems` / `assert_lock_agrees_with_pin`: a Flutter app's `pubspec.yaml` git pin of a package, its
  `pubspec.lock` and the package's remote name one commit (the lock's `ref` is the pinned ref; its `resolved-ref` is what that ref names on the
  remote today, via `git ls-remote`, with an annotated tag peeled). The build honours the lock, so a ref moved without `flutter pub get`, or a tag
  re-pointed after it, ships the old code under a green check. An unreachable remote raises `VersionCheckError` rather than passing;
  `check_remote=False` checks the first half offline. Generalized from noema_app's `tool/check-core-pin-agrees.sh`.

## 1.22.6

No notes recorded for this release.

## 1.22.5

- `corpus-drift.yml` installs the `sql` extra, so `statement_columns_exist_in_ddl` runs in the nightly corpus scan instead of raising ImportError for sqlglot.

## 1.22.4

- `lint-advisory.yml` gains `pip-audit-ignore-vulns`: advisory ids pip-audit skips (`--ignore-vuln` each), for risks a repo has accepted and written
  down. The list is the baseline, so a vulnerability that is not in it still appears in the report instead of being buried among the known ones.
- New gate `free_text_in_get_route` (`assert_free_text_in_get_route`): a FastAPI/Starlette `@x.get("/path")` route must not take free text in its path or its query string.
  A parameter counts as free text when it is a `str` named like one (`term`, `query`, `q`, `text`, `search`, `condition`, `complaint`, `chief_complaint`, `symptoms`,
  `description`, `note`, `comment`, `message`, `prompt`, `question`; configurable) or carries `Query`/`Path(max_length>=100)` unless its name says it is an identifier.
  A URL is written to every access log, proxy and browser history, so text a clinician or customer typed belongs in a POST body. Run over seven codebases it reported
  nothing in five and seven routes in one backend (three clinical lookups, three vocabulary typeaheads and a reviewer name); a route that must stay GET goes in the baseline.

## 1.22.3

- `.github/scripts/release_guard.py prepare X.Y.Z [--write | --check]` brings every place that names a release (pyproject, `__version__`, the README install tag and gate catalogue, the reusable workflows' default ref, the `since` of modules not yet published) to one version before the tag is pushed; two tags (v1.22.0, v1.22.2) failed the Release run's `verify` job for want of it.

## 1.22.2

- `lint-advisory.yml` gains `pip-audit-uv-lock` (and `pip-audit-skip-packages`): it exports the calling repo's `uv.lock` and audits the exact locked versions
  with `--no-deps --disable-pip`. Without it the job resolved the project itself and failed whenever a dependency was git-sourced (mlframe's `pyutilz`), so the
  scan ran on nothing; against mlframe's lock it audited 366 dependencies and reported 31 advisories in 10 packages.
- **Behaviour change**: `module_reload_safety.find_unpaired_reloads` no longer counts a second `importlib.reload` as a restore, whether in an
  `addfinalizer` callable or in a `finally`. Reloading again mints a third set of class objects instead of putting the originals back, so a
  model pickled afterwards carries them by value (dill `_create_type`) and a restricted loader refuses it; mlframe's `lgb_shim` test did exactly
  this and failed two unrelated round-trip tests in a shared worker. What to do: take `saved = dict(module.__dict__)` before the reload and write
  it back with `module.__dict__.update(saved)` (clear first if names were added), or restore through a fixture that does.
- Thirteen new gates from the mlframe audit of 2026-10-04, each with canaries and a suppression comment that needs a reason:
  `cancellation_prone_moments` (variance, skewness and kurtosis from raw power sums, which cancels on large-offset data),
  `unsafe_deserialization` (a `find_class` that allows whole modules or gadget modules, `torch.load` without `weights_only`, `np.load(allow_pickle=True)`,
  unverified pickle and joblib loads, unsafe `yaml.load`), `unread_function_params` (`sample_weight`, `seed`, `n_jobs` and similar accepted and never read),
  `hardcoded_seed_in_library` (an int literal seed in a function that has its own `random_state` or `seed`), `constant_fallback_cache_key` (a digest or key
  builder that returns a constant from an `except`, so distinct inputs collide), `ci_default_branch_never_cancelled` (`cancel-in-progress` that can be true on a
  push to the default branch), `ci_install_covers_entry_imports` (a workflow that installs fewer extras than its entry module imports; plus
  `assert_entry_imports_without_extras`), `optional_imports_guarded` (a module-level import of a distribution that only an extra declares),
  `single_shot_timing_assertion` (a speedup or ceiling asserted from one measurement per side, or a skip placed after the timing), `cuda_kernel_integer_width`
  (`long` in a CUDA kernel source, 32 bits under Windows NVRTC), `id_keyed_cache_validates_identity` (a cache keyed by `id(obj)` that never checks identity),
  `persisted_negative_probe` (a failed hardware probe written to disk as a negative verdict). New library module `pytest_known_gap` (`known_gap(reason,
  gap_closed)`: xfail while a gap is open, fail when it closes).
- **Behaviour change**: `no_xfail_to_defer` follows `known_gap(...)` calls (from `py_ci_shared.pytest_known_gap` or the modules named in
  `known_gap_modules`, default `tests._known_gap`): the reason is judged like a `pytest.xfail` reason, and an unguarded call whose `gap_closed` is a falsy
  literal (a gap that can never close, so can never fail) is a finding. What to do: give each `known_gap` reason a tracked issue or an external component, and
  make `gap_closed` a measured condition.
- New opt-in gate `env_write_restore` (`assert_env_write_restore(root, baseline_path=...)`): a test function that writes `os.environ` (assignment, `del`, `update`/`setdefault`/`pop`, `os.putenv`) and never restores it leaks the setting into every later test in the process, so the victim is a different innocent test each run and passes alone (mlframe: three `MLFRAME_*` strict-GPU flags set directly made a bit-identity test fail 4 runs in 5). The import-time half stays in `import_side_effects`. A write is accepted inside `patch.dict` / `monkeypatch.context`, in a function with a `try` whose `finally` writes the environment, in a yield-fixture that writes again after the yield, in a `setUp` whose class tears it down, with `addfinalizer`/`addCleanup`, or in a function named as a restorer. Findings are keyed `rule::path::function: statement` (no line numbers) and ride the ratchet `Baseline`; seed a first baseline with `grow=True`.

## 1.22.1

No notes recorded for this release.

## 1.22.0

- **Behaviour change**: `sql_verifier_coverage` now recognises a statement written `(` + a `--` comment + the keyword (a parenthesised subquery constant with a leading comment); it was invisible to the gate, so a verifier list could omit it unnoticed. What to do: list each newly found name in `STATEMENTS`, or exclude it with a reason.
- New opt-in gate `psycopg2_param_arity` (`assert_psycopg2_param_arity(root)`): a `cur.execute(sql, params)` whose statement resolves to text (a literal, a `+` chain, a module-level constant) and whose parameters are a literal tuple, list or dict must give one value per `%s` and a key for every `%(name)s`. `?`/`$1` statements (DuckDB, sqlite3) are skipped.
- New opt-in gate `module_state_test_reset` (`assert_module_state_test_reset(root, tests_root)`): a module-level dict/list/set that a function mutates and that no test file mentions has no test-side reset, so one test's entries leak into the next.
- `sql_verify` gains the helpers every project's verifier used to copy: `normalise_psycopg2_idioms` (`VALUES %s`, `IN %s`, `{name}` templates, a leading `SET`, `REFRESH`), `to_positional` and `without_session_prefix`.
- **Behaviour change** (audit 2026-10-03): `sql_verify` no longer reads the `%s` inside a doubled `%%` as a placeholder (`ILIKE '%%suspended%%'` was prepared with an invented parameter and failed with `could not determine data type of parameter $2`). What to do: nothing; a statement that failed only because of this now passes.
- New opt-in gate `script_entry_points` (`assert_script_entry_points(root, script_dirs, probe_dirs=...)`) for packages of flat top-level scripts:
  an entry point (`if __name__ == "__main__":`) that a sibling imports by bare name, at any depth, must register itself with
  `sys.modules.setdefault("<name>", sys.modules["__main__"])` (otherwise the import executes the file a second time with its own globals);
  scripts and probes must not put the working directory on `sys.path`; two script directories must not define the same module name.
  `double_execution_findings(...)` is the opt-in behavioural half: one subprocess per exposed entry point loads it as `__main__` without its work
  block and asserts `import_module(name)` returns the same object (timeout, and a skip table in which every skip carries a reason).
- New opt-in gate `ci_pin_version_skew` (`assert_installed_matches_ci_pin`, `find_pin_skew_findings`): compares the `# vX.Y.Z` comment on the py-ci-shared SHA
  pins in a consumer's workflows with the installed `py_ci_shared.__version__`. Installed older than a pin is a finding; installed newer is one unless
  `tolerate_ahead=True`; a SHA pin without a version comment, mixed pins across workflows and (with `known_releases`) a pin more than `max_lag` releases behind are
  reported too. Offline: it cannot check that a SHA is the commit its comment names.
- New opt-in gate `statement_real_engine_coverage`: every SQL statement constant a package defines (found by `sql_verifier_coverage.sql_constants`) must be referenced by name from
  a test of the real-engine tier, which the caller defines with `engine_test_dirs` and/or `engine_markers`; one level of `import ... as` alias is followed. A statement without
  one is a finding, ratcheted by a shrink-only baseline of `module.NAME -> reason`. `sql_constants` gained an optional `use_git`.
- New gate `ddl_lock_safety` (`assert_ddl_files_lock_safe`, `find_ddl_lock_findings`): hand-applied `.sql` files that change a live table must bound the lock wait (`SET [LOCAL] lock_timeout` before the first `ALTER TABLE`; `0` and `DEFAULT` do not count), add `CHECK`/`FOREIGN KEY` constraints `NOT VALID`, build indexes `CONCURRENTLY` (and never inside an explicit `BEGIN` block), and not rewrite the table (volatile `ADD COLUMN ... DEFAULT`, `serial`, `GENERATED ... STORED`, `ALTER COLUMN ... TYPE`) unless the file says `-- rewrite-ok: <reason>`. A paste-ready `--   command` comment header counts as a command. Small tables are allowed through a caller-supplied `tiny_tables` mapping with a reason each. Opt-in: nothing calls it until a consumer's test does, so it cannot turn a green consumer red; a baseline lets a repo adopt it over the files it already has.
- New opt-in gate `statement_columns_exist_in_ddl` (`assert_statement_columns_exist_in_ddl`, `find_unknown_statement_columns`, `statement_column_report`;
  needs the `sql` extra): every column a module-level SQL constant names (`INSERT INTO t (cols)`, `ON CONFLICT (cols)` and `DO UPDATE SET`,
  `UPDATE t SET c`, `EXCLUDED.c`, `alias.c` bound through FROM/JOIN to a table) must exist in the tables the project's DDL files define
  (`CREATE TABLE`, `ADD`/`DROP`/`RENAME COLUMN`, `DROP`/`RENAME TABLE`), read offline. It is the offline half of the 2026-10-04 CORR-26 incident, a column
  named in code before its additive migration was applied. A statement the gate cannot read (f-string field, `{name}` field, unparsable) or that
  touches no table the DDL defines is NOT CHECKED and counted in the report, never clean; baseline-able and shrink-only because a project is
  legitimately ahead of its DDL for a window. `sql_verifier_coverage` gained `statement_constants` (the constants with their text); its own behaviour
  is unchanged.
- **Behaviour change** (audit 2026-10-03, SQL-26): `sql_verifier_coverage` reads more of what a package sends. A constant built with `+`
  (`_CTE + "SELECT ..."`, resolving module-level names bound to strings; an operand the module does not bind leaves the statement seen by
  its literal), one that starts `REFRESH`, and one led by a session setting (`SET LOCAL TimeZone = 'UTC'; INSERT ...`) are now SQL
  constants, so a verifier whose `STATEMENTS` list omits them fails the "not checked" direction, and a list that names them no longer fails the
  "constant that no longer exists" direction. What to do: list each newly found name in `STATEMENTS`, or exclude it with a reason, and make the
  verifier PREPARE it (a `REFRESH` through a read of the view, a `SET` prefix stripped first). On the audit's two consumers this found
  seven statements in `production_scrapers` and four in `realtime_applications` that no list had ever carried.
- The pytest plugin accepts the `[tool.py_ci_shared.secret_shapes]` table that `tracked_secret_shapes` documents as its config; it used to reject it as
  an unknown key and fail the collection of every test in a repo that followed the documentation.
- `resource_leak_guard` no longer reports a connection the test already closed: a socket in FIN_WAIT1/2, TIME_WAIT, CLOSING or LAST_ACK stays
  listed until the peer finishes the teardown (seconds, against a remote database), so every test that closed its connection properly failed at teardown.
- New gate `schema_snapshot_parity`: a `schema.sql` that promises to provision a database from scratch is applied twice on a private
  throwaway Postgres (`embedded_postgres`) and its catalogue compared with a committed, versioned production snapshot: tables and
  columns missing, types (timezone-ness included), nullability, generated/identity, extras (allowances need a reason, stale ones are
  findings), optionally index names. No server means NOT CHECKED, loudly, never a pass. `refresh` writes the snapshot through a
  read-only DSN named by an environment variable.

## 1.21.1

New gate `connection_liveness_kwargs` (`assert_every_connection_has_liveness_kwargs`): every call that opens a network database
connection (`psycopg2.connect`, the psycopg2 pools, `psycopg`, `psycopg_pool`) must set the four TCP keepalive keywords, literally, through a
shared `**KEEPALIVES` mapping the scan can read, or in a DSN literal; a tunnel that drops silently otherwise leaves the client waiting for the
two-hour OS timer. The mapping is also exported as `connection_liveness_kwargs.KEEPALIVES`.
New gate `tracked_secret_shapes`: tracked (index) files holding a string of a secret shape the consumer lists in
`[tool.py_ci_shared.secret_shapes]`, with a pre-commit entry point (`python -m py_ci_shared.tracked_secret_shapes`); the matched
text is never printed and no baseline is accepted.

Git hooks for this repository: a `.pre-commit-config.yaml` (ruff, filtered black, actionlint, secret scan, mypy and the self-gate
tests on push) so a push can no longer fail the self-gates that CI enforces. `tests/test_release_version.py` scratch
repositories no longer inherit the hook's `GIT_*` variables.

New gate `destructive_tests_throwaway_only` (`assert_destructive_tests_are_throwaway_only`): a test file that writes SQL
(INSERT/UPDATE/DELETE/TRUNCATE/DROP/ALTER/CREATE in a string literal) and reaches a database (a connect call, a `real_database` or
`integration` mark, or a DSN read) must take its DSN from a throwaway accessor, never `live_dsn` or a `DATABASE_*` variable, and every
pre-commit hook or workflow step naming it must start `python -m py_ci_shared.embedded_postgres run`. Test roots may be several packages
with the configs at the repository root; a reasoned per-file allowlist covers rollback-only tests. `embedded_postgres` gains
`require_loopback_dsn` and `throwaway_dsn_from_env`, which refuse a non-loopback, hostless or unparseable DSN with
`NotAThrowawayServerError` without echoing it.
New gate `unresolved_module_attributes` (`assert_no_unresolved_module_attributes`): an attribute read on an imported first-party module
(`import m; m.NAME`, `import a.b as x`, `from pkg import submodule`) must name something the module defines. The sibling of
`unresolved_imports`, which sees only `from X import Y`. Targets are parsed, never imported; `resolve_roots` lists the directories
where bare module names are found. Modules with a `__getattr__`, a `__class__` swap, `globals()[...] =` or `exec` are skipped and reported.
New gate `cross_package_private_names`: a package must not import or reach an underscore-private NAME inside another package's
module when the modules are imported by bare name (`from show_top_jobs import _get_dsn`, `import top_jobs_query as tq; tq._X`).
It follows aliases and `from pkg import module as x`, skips `if TYPE_CHECKING:` blocks, names the public alias when one exists,
lists a module name found in several packages as skipped (never as a pass), and takes an `allowed` map with mandatory reasons
that may only shrink. `private_imports` only sees underscore MODULES.
New gate `unexecuted_function_bodies`: reads the coverage.py JSON report of the UNIT run (`pytest --cov=pkg --cov-report=json`) and
reports every function or method whose body statements have no executed line (a function every test stubs, as `outcome_column_exists`
was), as a shrink-only ratchet; a missing, empty, stale or mismatching report is an error. CLI: `python -m py_ci_shared.unexecuted_function_bodies`.

## 1.21.0

Eight checks from the 2026-10-03 Upwork dashboard audit, each proven on the real defect it is named for:

- New gates `stub_signature_parity` (a monkeypatched or `mock.patch`ed stub must accept every parameter of the callable it
  replaces; static scan, plus the opt-in run-time plugin `stub_signature_guard`) and `wrapper_protocol_parity` (a wrapper that
  copies some of a protocol's attributes, e.g. `cache_clear`, from its inner callable must set all the inner one has, e.g.
  `refresh`; plus the run-time `protocol_attributes.assert_satisfies_protocol`).
- New gate `secret_assertion_operands`, and the opt-in pytest plugins `secret_safe_test_output` (credentials redacted from
  every report, `os.environ` restored) and `offline_suite_without_credentials` (credential variables and `.env` loading
  blanked for every test without the `real_database` marker). Plugins are switched on in `[tool.py_ci_shared]`
  (`PLUGIN_KEYS`: `resource_leak_guard`, `stub_signature_guard`, `secret_safe_test_output`, `offline_suite_without_credentials`)
  or by `-p py_ci_shared.<name>`. Three of this repo's own tests that printed the whole environment on failure fold to a bool.
- New gate `constant_relations`: a TOML registry of declared relations between numeric constants and config defaults across
  packages, evaluated by a walked `ast` grammar (no eval); an unresolvable reference fails.
- `sql_verify` is now a gate: `FragmentMatrix` / `assert_fragment_matrix` build every fragment of a dict into every template and
  fail on a statement that does not parse, keeps an unfilled `{slot}`, or names a table alias out of scope where it lands.
  New extras `sql` (sqlglot) and `pglast`.
- New gates `connect_error_echo` (an `except` around a database connect or DSN resolve must not format the exception into
  output: libpq echoes the connection string) and `drifted_duplicate_literals` (one set of numbers restated in several
  modules of a package; baseline entries need a reason).

## 1.20.0

- `import_side_effects`: an import-time `os.environ` write is reported by key and value length, never by value. A
  module that loads a `.env` at import made a failing gate print every DSN and API key in full.
- **Behaviour change** (audit 2026-10-03 remainders, N-19, WF-11): a baseline that exists but cannot be read is
  reported as "baseline X is unreadable (...); fix or delete it" by every refresh, never as "does not exist" (the core
  `Baseline` refresh, `mutation_teeth`, `function_length`, `ignore_ratchet`, `import_side_effects`, `audit_wave_filenames`,
  `fail_open_handlers`, `loc_budget`, `phantom_code_references`, `vacuous_loop_assertions`); the file is left as it is.
  Floors where a gate passed on nothing: `phantom_code_references.assert_no_phantom_code_references`,
  `doc_identifier_parity.assert_doc_identifiers_exist` and `timezone_honest.assert_timezone_honest` take `min_files=1`;
  `test_partition_reachability` fails a runner path that holds no runner text and names an unparsable tags file.
  `effect_assertion_parity` reports an unparsable `test_*.py` that `build_import_map` had dropped. `gate_integrity` names
  an unparsable pre-commit or workflow file (it raised a bare yaml error), and `pytest_addopts_path_runs` no longer
  reports the clean files' runs when another test file is unparsable.
- `local_copy_report` also judges every `conftest.py` by content (`CONFTEST_SIGNATURES`: a hand-rolled autouse stream
  guard is a copy of `resource_leak_checks`); `include_conftest=False` turns it off (audit 2026-10-03 G-7).
- `stale_comment_age`: a code-shaped comment in an AST analyser that names a call shape the file matches by a string
  literal (`# self.stats.setdefault("k", 0)` above `attr == "setdefault"`) is a label, not commented-out code; and
  `python -m py_ci_shared.stale_comment_age --stale-warning-summary REPO ...` prints per-repo counts of comments going
  stale plus a `stale-comment early warnings: N` total for a job that checks consumers out (audit 2026-10-03 G-12).
- **Behaviour change** (audit 2026-10-03, G-3): `optional_truthiness` also follows optional numbers carried on `self`
  (`self.x`, `getattr(self, "x")`, a local bound from either) and one hop of argument forwarding, for budget-like
  names (`BOUND_NAMES`). On by default (`follow_attributes=True`); mlframe master gets 7 new findings (three zero-budget
  bugs plus the sites 1256fff4d fixes). Fix them with `is not None`, or pass `follow_attributes=False` while you do.
- New gates (audit 2026-10-03 G-1, G-2, G-4, G-5): `hook_attestation` (a `commit-msg` trailer and a pushed-range check
  for commits that skipped the hooks), `sibling_floor_skew` (a sibling floor in `pyproject.toml` above the revision CI
  installs), `api_floor` (vermin against `requires-python`, guard-aware; `pip install py-ci-shared[api]`) and
  `committed_line_endings` (bare CR, mixed and CRLF line ends in the committed blobs).
- **Behaviour change** (audit 2026-10-03, new code): gates added since v1.17.0 got stricter where they failed open.
  `function_complexity` fails on an unparsable file and refuses a refresh while one exists (`allow_unparsed=True` to
  tolerate it; its entries are then kept), as `complexity_ratchet` did; both name an unreadable baseline. `adoption_matrix`
  with `--resolve-in` fails a pin to a tag or SHA that does not exist (`unresolvable-pin`). `corpus_drift compare` fails
  when a repo of last night's snapshot is missing tonight (`repo-gone`) and when a finder errors from its first night.
  `standard_stream_restore` now judges only RESTORES of a saved stream (through `import sys as x` and `setattr` too),
  guarded only by an identity check that encloses or precedes the restore: CLI-wide `sys.stdout = TextIOWrapper(...)`
  is no longer reported, and `allow` accepts `path::function`. `nondiscriminating_shapes` raises on an unknown
  `extra_shapes` slug and no longer lets `exists`/`supported` on a computed name or a trivial companion assert hide a
  late skip or a median round-trip. `config_getattr_default_parity` raises `TypeError` for a non-dataclass in
  `dataclass_classes`. `ci_install_covers_conftest` reads setuptools dynamic dependencies, requires `pytest_plugins`
  and `-p` plugins, reports a tox/nox/`make test` job as unevaluated, and no longer lets the interpreter running it
  choose the rule (an import with no table mapping is `ci-install-unmapped` everywhere). Re-run the gates after
  upgrading and fix, allow or acknowledge what they name.
- **Behaviour change** (audit 2026-10-03, core): `[tool.py_ci_shared]` is validated more strictly. A string `enable`,
  a gate enabled twice (dashes and underscores count alike), a non-numeric or non-positive `budget_s`, a non-string
  `entry`/`module` and a glob that matches no file are configuration errors (exit 2) where they used to run wrongly or
  crash. Fix the table the message names.
- **Behaviour change**: inside a git work tree, a failed or timed-out `git ls-files` now fails the gate (`CorpusError`)
  instead of silently walking the directory, ignored files and submodules included. `PY_CI_SHARED_GIT_TIMEOUT_S`
  raises the 120 s git timeout. Every git call goes through one runner (`_core.git`).
- **Behaviour change**: the pytest plugin stops with a usage error when the nearest `pyproject.toml` has a
  `[tool.py_ci_shared]` table but pytest's rootdir is another directory (the gates used to vanish from the run), and
  when `--py-ci-gates=on` finds no table. Pass `--rootdir`.
- **Behaviour change**: a baseline count that is not a whole number >= 1 is a `BaselineError` naming the file.
- `resource_leak_guard` now catches env leaks in the first test of a session without psutil and, on Python 3.9, in
  tests that import a stdlib module; the header says when psutil is missing. `version_tag_currency` no longer takes
  tag `10.2.3` for version `0.2.3`, and counts only releases of the pin's own spelling as "behind". The CLI escapes
  characters the console cannot print instead of crashing, and `run naive-utcnow` finds `naive_utcnow`.
- **Behaviour change** (audit 2026-10-03, gaps G-6..G-14): `resource_leak_guard` also checks `streams`, `cwd`,
  `sys_path` and `warnings` (module `resource_leak_checks`); a test that leaves `sys.stdout` swapped, the working
  directory changed, `sys.path` edited or a warning filter added now errors at teardown. Restore it in the test, or
  allow it (`stream:<name>`, `cwd`, `sys_path:<glob>`, `warnings`), or narrow `leak_guard_checks`. New gates
  `vendored_internal_imports`, `consumer_import_census`, `external_fact_tables`, `commit_metadata` (forbidden trailers
  configurable, none by default), `closed_audit_rounds`, `workflow_runner_labels` (`--fix`), and the
  `required_check_contexts` CLI. `assert_no_stale_todos` warns by default 7 days before a comment goes stale
  (`warn_days=0` restores the old silence; the advisory never fails a run).

- New gate `ci_install_covers_conftest`: a workflow job that runs pytest must install every third-party package its
  `conftest.py` files import at collection (module level and session hooks), read statically from the job's pip/uv
  installs, `-r` files, `pyproject.toml` extras, `uv.lock`, local composite actions and shell scripts, with
  `sys.version_info` guards and `python_version` markers evaluated per matrix Python. It flags pyutilz's
  `numba-coverage.yml` before e6db9af (no py-ci-shared for `tests/conftest.py`), the class behind three collection
  failures in four days.
- New CLI `ci_health` and daily workflow `ci-health.yml`: for every repo in `configs/consumers.toml`, how many days each
  GitHub Actions workflow on its CI branch (and its scheduled runs) has been continuously red, counted from the first
  failure after the last success; cancelled and skipped runs do not count. A workflow red for more than
  `--max-red-days` (default 2) fails the job. A run GitHub refused to start because the account's payment failed or
  its spending limit was hit is reported as `billing`, apart from code failures, and never fails it. Private repos
  need `CONSUMER_READ_TOKEN`, else they are skipped with a warning, as in `consumer-pins.yml`.
- `consumer-pins.yml` runs `adoption_matrix --allow-behind 2`: a consumer's fixed pin may lag the latest release by up
  to 2 tags before the daily job fails (with the default 0, every release turned every consumer red until it bumped).
- `stale_comment_age`: opt-in early warning. `assert_no_stale_todos(..., warn_days=7)` emits one `UserWarning` per TODO
  or commented-out call that crosses `max_age_days` within the next 7 days, naming `file:line` and the date it goes
  stale, and returns those lines; it never fails on them. `find_comments_going_stale` returns the same list.
  `warn_days=0` (the default) changes nothing for existing callers. Both functions and `find_stale_comments` take
  `now=` to freeze the clock.

- **Behaviour change** (reusable workflows): `ruff-blocking.yml`, `lint-advisory.yml` and `black-filtered.yml` no
  longer fall back to master when `py-ci-shared-ref` cannot be fetched; they retry three times and fail. Pass a ref
  that exists. New input `force-remote-fetch` (self-ci only).
- **Behaviour change** (`lint-advisory.yml`): pip-audit audits the calling project (`.`), or the files in the new
  `pip-audit-requirements` input; before, it audited its own tool environment and never the project.
- **Behaviour change** (`ci_health`): a billing-refused run no longer relabels an older code-failure streak as
  `billing`; such workflows are now red. `--only` with an unknown name exits 2. Per-request timeouts, `--deadline`
  (600 s), `--jobs` (8) and per-consumer progress on stderr.
- `release.yml`: refuses a tag that is not the newest release of its major, requires self-ci green for the tagged
  commit, runs the whole suite, is re-runnable, and has a `rollback-to` dispatch (CLAUDE.md "Rolling back a release").

## 1.19.0

- `unresolved_imports` resolves `from X import *` exactly instead of treating the star-importing module as unknowable: the exported set is X's literal `__all__` (else its public names), followed through chains. A name a facade built on `from .core import *` does not carry (mlframe: `from mlframe.metrics import show_plots_unless_agg`, which raised ImportError at run time) is now reported. A star from outside the parsed roots, or from a module with `__getattr__`/`globals()` tricks, stays unjudged.
- `nondiscriminating_shapes`: two false positives removed. `late-skip` no longer flags the write-the-baseline-on-first-run skip (`if not BASELINE.exists(): write(); pytest.skip(...)`, used by dozens of meta-gates): an `.exists()` check is a filesystem-state probe, not the data deciding. `median-roundtrip` now fires only when the median is the test's SOLE verdict; a median canary next to `assert_allclose` or another assert is a precondition, not the pass/fail criterion.
- `nondiscriminating_shapes`: the environment-probe vocabulary of `late-skip` also recognises `supported` (`not callbacks_supported()`), `vram` and `major`/`minor` (a compute-capability or version tuple). Whole identifier parts only, so `majority_share` and `n_supporters` stay data and are still flagged.
- New gate `standard_stream_restore`: code that swaps `sys.stdout`/`sys.stderr` restores them only while its own stream is
  still installed, so a nested swap cannot put back a stream somebody else has already replaced.
- `corpus_drift.finders()` imports every gate module; a gate whose third-party dependency is missing now raises
  `MissingDependencyError` naming each module and package (`snapshot` exits 2 and writes nothing) instead of dying with a bare
  `ModuleNotFoundError`. The nightly workflow installs pytest, `config-drift-check.yml` installs the package (it printed
  `No module named 'py_ci_shared'` on every run while showing green, because the pipe through `tee` hid the exit code and
  the step had no pipefail), and a workflow test requires every job that runs `python -m py_ci_shared.*` to install it first.
- `unresolved_imports.ModuleIndex` indexes one file per helper call (the complexity ratchet had flagged `__init__`).

## 1.18.0

- `uncalled_functions` follows import aliases across files (a re-export module `from ._impl import _h as h`, loaded by a
  consumer as `from pkg.shared import h as _probe`), and a name a function imports locally stays the imported function
  even when an `except ImportError: f = None` fallback also assigns it. Both were reported as dead code.
- `content_hash_version_bump_gate` keys its history by `str(version)`: an int version constant crashed the re-pin in
  `json.dump(sort_keys=True)` and never matched the rule that refuses reusing an old version for new content.
- **Gates walk each tree once.** `_core.nodes_of(tree, *types)` returns a tree's nodes of those types in `ast.walk` order from one
  cached walk, and `_core.tree_memo` keeps any per-tree derived value; both live as long as the parse cache. `ImportAliases.from_tree`,
  `unresolved_imports` and `marker_runner_coverage` use them, and every gate walks with `_core.walk` (the `ast.walk` order, about 1.5x
  faster). On mlframe's meta suite: the marker check 70 s -> 29 s for the first marker and 5.5 s for each further one, the import check
  143 s -> 34 s. Mutation harness version 14.
- `effect_assertion_parity`, `vacuous_loop_assertions`, `inert_patch_targets` and `unread_init_params` read their node types
  through `nodes_of`; `vacuous_loop_assertions` builds its per-function maps only for functions with an assert-only loop, and
  `inert_patch_targets` skips the per-function `global` walk in modules that declare none. On mlframe: 50 -> 20 s, 31 -> 15 s,
  21 -> 14 s, 17 -> 13 s; findings unchanged.
- **A refresh only shrinks a baseline.** It drops entries that no longer fire and lowers counts; adding an entry,
  raising a count or seeding a missing baseline with findings fails and names them unless growth is opted into
  (`--py-ci-refresh-grow`, `PY_CI_SHARED_REFRESH_ALLOW_GROW=1`, `py-ci-shared refresh --grow`, `grow=True`).
- **New gate `complexity_ratchet`.** No new function over ruff's C901 limit, and the ones over it may not grow; the
  number is ruff's mccabe count computed from the AST (identical to ruff on every function in this repo).
- **`source_text_claims` judges arbitrary file reads.** Text read from a path it cannot place is a claim when an
  assertion takes a substring's position in it or searches it for a code-like literal; a `return` of a content
  check over source, and an `assert` over a name bound to one, are claims too.
- `adoption_matrix --resolve-in` counts how many releases each fixed pin is behind and fails a stale one (`--allow-behind N`).
- `py-ci-shared new-gate <name>` scaffolds a gate: module on `_core`, failing test skeleton, canary, registry entry, README row.
- `corpus_drift` counts every corpus-bindable finder over real consumer repos and fails a night whose counts jump, drop to zero or start to error.
- Scheduled workflows: `consumer-pins.yml` (daily adoption matrix over the consumers in `configs/consumers.toml`) and `corpus-drift.yml` (nightly).
- `function_complexity` keeps its API and baseline format but measures through `complexity_ratchet` and refreshes shrink-only.
- This repo's full-suite CI run enforces coverage `fail_under = 89`.

## 1.17.0

Stricter by default. Every item below can turn a green consumer run red on upgrade, each for a defect that was
being passed silently. The [README](README.md#baselines-refresh-and-what-now-fails) lists the affected gates.

- **A missing baseline fails.** A baselined gate no longer seeds its baseline on first run and passes; it fails
  and names its refresh command. Refresh once with `pytest --py-ci-refresh=<gate>`,
  `PY_CI_SHARED_REFRESH=<gate>` or `py-ci-shared refresh <gate>`. A refresh never writes after a failed floor or an
  unparsable file, and a `NEEDS-JUSTIFICATION` note fails until someone writes the reason.
- **An unparsable or unreadable file is a finding.** AST gates read sources the way the interpreter does (BOM,
  PEP 263 cookie) and report a file they cannot parse instead of skipping it. `allow_unparsed=True` exists where
  that is expected.
- **An empty scan fails.** File floors count parsed files; a missing root raises. Gates that had no floor now take
  `min_files=1` (`module_reload_safety`, `vacuous_loop_assertions`, `config_call_site_parity`, `unresolved_imports`,
  `phantom_markdown_links`, `pytest_markers`, `env_flag_parsing`).
- `git_dependency_pins` parses the TOML and checks every dependency string (single-line arrays, extras, groups,
  build requires); invalid TOML fails. A requirements file is read as pip reads it (comments, continuations,
  `-r`/`-c` includes, `-e` and bare `git+` lines). `prompt_field_parity.string_literals` is strict by default, and the
  `llm_call_archive_gate` finders raise on unparsable files.
- The package ships `py.typed`, and `tool_versions.BLACK_VERSION` names the black `black-filtered.yml` runs.
  `lint-blocking.yml` takes `working-directory`, `codespell-toml`, `bandit-config` and `bandit-exclude`, so it can
  lint a monorepo subproject.
- **orjson is no longer a dependency**: baselines go through the stdlib `json` module (`_core.load_json` /
  `dump_json`), with the on-disk format unchanged.
- **Refresh works under pytest-xdist.** Refresh requests travel through the `PY_CI_SHARED_REFRESH` environment
  variable, which workers inherit, instead of `sys.argv`, which they do not.
- **Some baseline and allowlist keys changed** (`alembic_concurrently`, `dart_scanners`, `marker_runner_coverage`,
  `value_bearing_asserts`, `db_transaction_completeness`, `fail_open_handlers`, `discarded_model_copy`,
  `gate_integrity`, `machine_specific_paths`, whose keys now carry a digest of the flagged path instead of the path):
  refresh or rewrite those once.
- `mutation_teeth` fails on a scope with zero mutants unless `allow_empty=True` (`HARNESS_VERSION` 11);
  `teeth_sweep` reports unrunnable cases as `ERRORED`; `worktree_hygiene` never calls staged or ignored work
  `REMOVABLE`.

New:

- `[tool.py_ci_shared]` in a consumer's `pyproject.toml` enables gates with their arguments. The package now
  ships a pytest plugin (`pytest11` entry point `py_ci_shared`) that turns each into a test item, times it
  against its runtime budget and adds `--py-ci-refresh`. A repo without the table sees no change.
- The `py-ci-shared` command: `run`, `run-all`, `refresh`, `list`, `config-path`, `tool`.
- `py_ci_shared.registry` lists every module; the README gate catalogue is generated from it.
- The ruff configs ship as package data (`py-ci-shared config-path ruff-base`).
- `adoption_matrix` reports, across consumer repos, where each pins py-ci-shared (and whether the pins agree or
  move), which modules each runs, and where a gate skips itself when the package is missing.
- Pre-commit hooks for `run-all`, `pinned_tool_versions`, `mypy_gate` and `worktree_hygiene`.
- New gates: `atomic_write_staging`, `clock_day_boundary`, `coverage_config_parity`, `hash_key_determinism`,
  `import_cycles`, `local_copy_report`, `no_xfail_to_defer`, `numba_seed_range`, `pickle_state_completeness`
  (static, plus the runtime `assert_pickle_round_trips`), `plotly_annotation_loop`, `polars_null_equality` (advisory),
  `pytest_addopts_path_runs`, `reiterated_iterable_params`, `rollback_then_continue`, `sentinel_or_fallback`,
  `stale_source_citations`, `stdlib_json_ban` (opt-in), `swallowed_exceptions`, and the opt-in pytest plugin
  `resource_leak_guard` (`resource_leak_guard = true` in `[tool.py_ci_shared]`).
- `dart_scanners` takes over the eight Dart scans the Flutter repos copied (file size, empty catch, source-text tests, import/export cycles, assertion-free tests, timed dismissal, double error reports, unused test seams) plus `dart_files_under`/`dart_reader`/`package_name`; `arb_checks.find_dead_keys` also counts `l10n .key` split across lines and `?.key` calls.

Release and CI:

- The package version is the release version (it was `0.1.0` through `v1.16.1`). `release.yml` checks the tag
  against it, then moves `v1` to the new tag.
- The reusable workflows fetch configs, `RUFF_VERSION` and the package at their own release
  (`py-ci-shared-ref` input), not at master. They declare `permissions: contents: read`, and lint-advisory's
  tools are installed at exact versions.
- `install-pyutilz` defaults to a pinned pyutilz commit instead of the branch tip.
- This repo's CI tests Python 3.9 to 3.13, installs the dev extra without a fallback, measures coverage and runs
  its own gates on itself with `py-ci-shared run-all`.

### Gate false negatives 2026-11-07 (audit 40)

- **Behaviour change:** `systemexit_in_library` `entry_names` default is anchored. It was an unanchored substring search, so `get_domain_dsn`, `client_dsn`, `remaining_budget` and `decline_request` were exempt as entries. Now only `main`, `cli`, `run_cli`, `parse_args`, `entry`, `entrypoint` (leading underscores allowed) and `main_*`/`cli_*` are exempt. What to do: a real entry point with another name goes in `entry_names=` or gets `# exit-ok: <reason>`.
- **Behaviour change:** `swallowed_exceptions` also judges the `OSError` subclasses (`ConnectionError` family, `TimeoutError`, `BrokenPipeError`, `BlockingIOError`, `InterruptedError`, `socket.error`/`timeout`/`gaierror`, `os.error`, `select.error`), a module-level tuple constant (`ERRS = (OSError, ...)`; `except ERRS`), and `suppress(*errs)` (an unresolvable starred argument counts as broad). What to do: handle the failure, or mark `# swallow-ok: <reason>`; the baseline refresh accepts existing sites.
- **Behaviour change:** `hardcoded_seed_in_library` also sees the keywords `random_seed`, `rng`, `rand_state`, `seed_value`, a local name assigned once to an int (`s = 42; default_rng(s)`), and the seeders `SeedSequence`, `PCG64`/`MT19937`/`Philox`/`SFC64`, `.manual_seed()`, `tf.random.set_seed`, `keras.utils.set_random_seed`, `transformers.set_seed`, `seed_everything`. What to do: forward the function's own seed, or mark `# seed-ok: <reason>`.
- **Behaviour change:** `swallowed_exceptions`: a `try` body is a fallback (exempt) only when no call follows its first `return`; `if hit: return x` then `p.write_text(...)` is now reported. `check_then_act_outside_lock` also treats `del d[k]`, `d.pop/popitem/update(...)` and `cls._d` as acts (pyutilz: 1 -> 17 findings). `unsafe_deserialization` reports an `Unpickler` subclass without `find_class`, a verify call that does not run on every path to the load, and `np.load(allow_pickle=<variable>)`. `predictable_tmp_path` exempts only when a per-user value flows into the path (an unused `os.getuid()` no longer exempts), and reports `.format()` paths and `tempfile.mktemp()`. `rollback_then_continue` sees writes through the rolled-back object (`s.add(i)`, `repo.save(i)`, `insert_row(conn, i)`, `cur.execute(sql, params)`). `systemexit_in_library` resolves `import sys as _sys` and `import mod; mod.fn()`. `env_flag_parsing` adds `bool(int(env))`, `"X" in os.environ` and f-string keys; `module_reload_safety` adds `sys.modules.clear()`, `sys.modules[k] = None`, `getattr(importlib, "reload")`; `naive_utcnow` sees `getattr(x, "utcnow")`. What to do: fix the site, mark the gate's `-ok` marker with a reason, or refresh the baseline.
- `check_then_act_outside_lock` (fewer findings, follow-up to the entry above; pyutilz src 8 -> 0): `d.pop(k, default)` is idempotent and no longer an act; a removal under an `if` inside a lock block whose earlier check was also under a lock is not paired with it (the lock-table refcount pattern); a helper named `*_unlocked`/`*_locked` or documented "caller holds the lock" is not judged. An unlocked test followed by a locked removal is still reported.
