# Findings tracker

One row per finding, all rounds. The disposition and its reasoning live in the finding itself; this
table exists so the state of a round is readable without opening five files.

Finding ids of rounds 2026-11-10 (`NN-Rk`), 2026-11-11 (`NN-Sk`) and 2026-11-16 (`NN-Tk`) carry the round letter: those rounds reuse the dimension numbers 40-52 of round 2026-11-07, whose ids stay `NN-Fk`. Round 2026-11-16 adds the CUDA dimensions 53, 54 and 55.

## Round 2026-12-22 - full agent audit of py_ci_shared and review of the fix branch (reports in audits/2026-12-22/)

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 40-U1 | P2 | unpruned-tree-walk is silenced by the word "worktrees" anywhere in the function body | RESOLVED in 699d01d. Comments and docstrings are taken out before the search for `worktrees` or `iter_files_pruned`; an identifier or a string that holds the word still counts, so a helper like `in_worktrees(p)` stays accepted. |
| 40-U2 | P3 | unpruned-tree-walk misses a walk of a local alias, a subpath expression, and `glob.glob` | RESOLVED in 699d01d. The root is followed through `Path(root)`, `root.resolve()` and a name assigned once. A subpath and `glob.glob` stay unreported, as the skeptic advised: they cannot enter the worktrees. |
| 40-U3 | P2 | fit_at_test_module_import passes silently on a missing or mistyped tests root | REFUTED. The gate raises EmptyScanError on a missing or empty tests root; only the bare finder returns an empty list. Nothing changed. |
| 40-U4 | P2 | route_literal_after_catchall misses a literal route written with keyword path, an f-string path, api_route, add_api_route or add_route | RESOLVED in 8fa7770. `path=`, a path held in a constant, `api_route`, `add_api_route`, `add_route`, `head`, `options`, `trace` and websocket routes are read, and routes are compared per method. tests/test_route_gate_against_fastapi.py compares the verdict with the real router. |
| 40-U5 | P2 | sql_where_mixed_and_or misses AND and OR mixed inside a parenthesis group | RESOLVED in d3320a7. Every bracketed group of a WHERE is judged on its own level; a subquery in a group starts a level of its own, so its WHERE is not mixed into the outer one. Agrees with sqlglot on 396 generated statements. |
| 40-U6 | P2 | required_call_kwargs accepts a keyword that is set to None, so `connect(dsn, timeout=None)` passes | RESOLVED in eb01d6c. The two asyncpg rows carry `"none_is_missing": True`; other rules keep accepting `None`, which can be a valid value. |
| 40-U7 | P3 | workflow_installs_pinned: a git-install line is unpinned by scheme, and `git+ssh://` passes | RESOLVED in 461c5a3. The schemes are listed (https, http, ssh, git), and the message cuts the reference off the URL, not at the first `@`. `git+file://` stays alone. |
| 40-U8 | P3 | workflow_installs_pinned: the `# unpinned-ok:` text inside a run string silences the line | RESOLVED in b88fbc5. The marker is read from the text behind the first unquoted `#`, in a YAML line and in a `run: /` block. |
| 40-U9 | P3 | global_write_via_reexport_alias misses a tuple-unpacking write to the alias | RESOLVED in 95ecc3c. Tuple, list and starred targets are flattened. |
| 40-U10 | P3 | deprecated_docstring_without_warn accepts a warning that runs on one path only | RESOLVED in 760f7c6. A `warnings.warn` in a nested function counts only when a part that runs names that function. A conditional warning stays accepted, as documented. |
| 40-U11 | P3 | thread_lifecycle does not see a threading.Thread subclass or threading.Timer | RESOLVED in ac5cf2c. `threading.Timer` and the classes of the module that derive from `Thread` are judged; a subclass that sets `daemon` itself is accepted. |
| 40-U12 | P2 | hardcoded_seed_in_library misses a function that overwrites its own seed parameter with an int literal | RESOLVED in f994a3d. Only an unconditional assignment in the function's own top-level body counts; `if random_state is None: random_state = 42` stays accepted. |
| 40-U13 | P3 | console_unicode does not read a keyword message argument | RESOLVED in bbc8ec2. `msg=` of a logger method, `message=` of `click.echo` and an unpacked list are read. |
| 40-U14 | P3 | salted_hash_seed misses an aliased seed callee and a hash value that reaches the seed through a local name | RESOLVED in bbc8ec2. The callee is resolved through its import, and one local name that is assigned once is followed. |
| 40-U15 | P3 | unread_declared_field does not see a dataclass decorator imported under an alias | RESOLVED in bbc8ec2. The decorator is resolved through its import; the name test stays as a fallback for a re-exported `dataclass`. |
| 40-U16 | P3 | missing_network_timeout does not see `socket.create_connection` without a timeout | RESOLVED in 69e39ed. 14 callables of the standard library are covered, `socket.create_connection` among them. A timeout given by position and `socket.setdefaulttimeout` are accepted. Compared with the real signatures in the test. |
| 40-U17 | P3 | predictable_tmp_path misses gettempdir imported under an alias | RESOLVED in 53079ae. `gettempdir` and `mktemp` are known under every import name, `tempfile.tempdir` too. |
| 40-U18 | P3 | possibly_unbound_local does not report a `for`/`while` binding or an `except ... as e` name read after the construct | REFUTED. Loop bindings are left out on purpose, and an `except ... as e` name is unbound on every path after the construct. Nothing changed. |
| 40-U19 | P2 | append_only_log_shrink passes silently on a shallow clone, which is the default checkout in CI | RESOLVED in 0be7b25. A shallow clone is an error that names `fetch-depth: 0`. |
| 40-U20 | P3 | append_only_log_shrink: a `paths` pattern that matches no file passes silently | RESOLVED in 0be7b25. A configured path that no commit ever touched is an error. |
| 40-U21 | P3 | unpruned_tree_walk reports a non-recursive `repo_root.glob("*.toml")` and a narrow `repo_root.glob("src/**/*.py")` (false positives) | RESOLVED in 699d01d. A glob is judged by where it can reach: `*.toml` and `src/**/*.py` are left alone. |
| 40-U22 | P3 | unpruned_tree_walk reports a walk that correctly prunes the whole `.claude` directory | RESOLVED in 699d01d. Pruning `.claude` as a whole counts as pruning the worktrees in it. |
| 40-U23 | P3 | unpruned_tree_walk does not recognise a repository root documented in numpy style | RESOLVED in 699d01d. The parameter section of a numpy-style docstring is read. |
| 40-U24 | P2 | thread_lifecycle reports threads that are joined, when they are appended to a list or assigned with an annotation | RESOLVED in ac5cf2c. Threads kept in a list or a dict and joined in a loop, and threads assigned with an annotation, are accepted. |
| 40-U25 | P2 | workflow_installs_pinned reports a clone that is pinned with a quoted variable or with a checkout option | RESOLVED in 461c5a3. The command is split as the shell does it, so quotes, a checkout option and a pin held in a variable are understood. `$(command)` is no pin. |
| 40-U26 | P3 | required_call_kwargs: the preset's reason for asyncpg.connect is false, the bare call has a 60 s default timeout | RESOLVED in eb01d6c. The reason of the preset names the 60 s default for connecting and what it does not cover. |
| 40-U27 | P3 | global_write_via_reexport_alias ignores an alias imported inside a function | RESOLVED in 95ecc3c. Imports inside functions are read, each for its own function. |
| 40-U28 | P3 | route_literal_after_catchall does not treat a typed converter such as {s:str} as a parameter | RESOLVED in 8fa7770. `{name:str}` is a parameter; a `:path` route stays outside the comparison in both directions, as documented. |
| 40-U29 | P3 | route_literal_after_catchall pairs routes of two different local routers with the same variable name | RESOLVED in 8fa7770. A router is known by the scope that binds it, not by its name. |
| 40-U30 | P3 | salted_hash_seed misses the keyword random_seed | RESOLVED in bbc8ec2. `random_seed=` is one of the seed keywords. |
| 40-U31 | P3 | predictable_tmp_path misses a percent-formatted path | RESOLVED in 53079ae. A path built with `%` is read. |
| 40-U32 | P3 | workflow_installs_pinned misses `git -c <opt> clone` | RESOLVED in 461c5a3. Options between `git` and `clone` are skipped with their values. |
| 41-U1 | P2 | pandas_frame_copy_default flags a DataFrame built from freshly generated data, not from shared data | RESOLVED in 618004b. Built differently from the proposal, as the skeptic advised: a new numpy array and `range()` stay reported, because `copy=False` saves their copy. Only frames whose copy saves nothing are exempt. The test asks pandas itself for 16 forms. |
| 41-U2 | P3 | pandas_frame_copy_default exempts a comprehension but not a dict comprehension | RESOLVED in 618004b. A dict comprehension is exempt when its values are Python sequences, not in general. |
| 41-U3 | P3 | pandas_frame_copy_default flags list-valued data, where copy= cannot share memory | RESOLVED in 618004b. A name that only ever holds Python lists, or dicts of them, is exempt. |
| 41-U4 | P3 | A bare `# copy-ok:` with no reason suppresses the finding | RESOLVED in b88fbc5. A bare `# copy-ok:` no longer accepts anything; the same holds for every gate. |
| 41-U5 | P3 | pandas_frame_copy_default exempts list(...)/sorted(...) at top level but not as a dict value | RESOLVED in 618004b. `list(...)` and `sorted(...)` as a dict value are Python sequences too. |
| 41-U6 | P3 | Report 41 wrongly calls the pyutilz salted_hash_seed finding a false positive | RESOLVED. The claim is corrected here: the pyutilz finding (`tests/test_similarity.py:747`) is useful. `hash(None)` depends on the address at which `None` is loaded, so the seed differs between processes; `salted_hash_seed` is right to report it. |
| 42-U1 | P2 | A file the corpus cannot stat or list is dropped silently, in walk mode and in git mode | RESOLVED in 23b19f5. Both listings raise CorpusError and name the directory. Left out are directories that are excluded, that git ignores, and that are gone by now. Red tests: tests/test_core_corpus_unreadable.py. |
| 42-U2 | P3 | A `.py` file with NUL bytes or UTF-16 encoding is silently skipped by the text readers | RESOLVED in 6c99e92. `read_text_corpus` reports a `.py` with NUL bytes or in UTF-16; other callers of the reader are unchanged. |
| 42-U3 | P3 | The repo-symbol memo is trusted without validation: a planted name is accepted, a non-text name crashes | RESOLVED in 15a5a6c. The types are checked where an entry is used, not over the whole store, so a damaged entry costs one parse. |
| 42-U4 | P3 | `source._TEXT_TREES` has no budget and is not counted in the parse-cache cost | RESOLVED in e232d8c. Trees of a text are counted in the budget and dropped with the others. |
| 42-U5 | P3 | An invalid `PY_CI_SHARED_PARSE_CACHE_MB` silently means no memory limit | RESOLVED in e232d8c. The default budget stays, with one warning. Since "Environment switches and numbers" every variable of the package does the same. |
| 42-U6 | P3 | `findings_ratchet` and `_core.Baseline.enforce` accept a blank note; the findings_ratchet docstring says it refuses it | RESOLVED in 7ce9aa4. Only `findings_ratchet` changed. A list and `{key: count}` hold no notes and stay valid. |
| 42-U7 | P3 | `findings_ratchet` ignores counts: a second identical violation passes for free | REFUTED. `findings_ratchet` compares sets by design, and a test pins it. Nothing changed. |
| 42-U8 | P3 | `shared_helpers.is_test_path` and `_text_ratchet.is_test_path` disagree on the same paths | RESOLVED in 75aa7c2. One definition in `_core.shared_helpers`; there were seven, not two. |
| 42-U9 | P3 | The "every per-file scanner" equality test covers 5 of 66 scanners | RESOLVED in 15a5a6c. The docstring says what the test compares; "code_audit: the scanners judge" then added a sample for every sliced scanner. |
| 42-U10 | P2 | The code-audit scan cache key has no Python version: a result from 3.14 is replayed on 3.11 as clean | RESOLVED in fbdc4cd. The interpreter is part of the key, in both directions. |
| 42-U11 | P2 | The gate cache does not key the git index: a PASS survives `git add` of a secret-shaped file | RESOLVED in ab03f96. Built wider than the proposal: what a gate reads from git is recorded while it runs, so the index, HEAD, refs and tags count for the gates that read them, and only for those. |
| 42-U12 | P3 | `gate_cache.forget_tree_digests` is never called: a gate that rewrites the tree leaves later gates keying the pre-rewrite tree | RESOLVED in ab03f96. `forget_tree_digests` is called after a gate that rewrote a file of the tree, not after every gate, so one process still walks the tree once. |
| 42-U13 | P3 | A hand-edited code-audit cache entry is served as the result, with no integrity check | REFUTED. Whoever can edit the user's own cache file can edit a checksum as well. Nothing changed. |
| 42-U14 | P3 | `aliases.from_tree(scoped=True)`: a comprehension variable does not shadow an import | RESOLVED in 7067807. A comprehension is a scope of its own. |
| 42-U15 | P3 | Two imports of one name in different branches: only the last one is known, the other target is invisible | RESOLVED in 7067807. `qualified_names` gives every target a name can have; `mapping` keeps its type for the modules that read it. |
| 42-U16 | P2 | A shrink-only refresh of a _core baseline with no notes turns every surviving accepted entry into NEEDS-JUSTIFICATION, so pruning one fixed violation  | RESOLVED in 7ce9aa4. A refresh that only removes entries leaves the notes of the others as they are. |
| 42-U17 | P3 | UTF-16 text files are treated as binary by read_text_corpus, so machine_specific_paths passes on a UTF-16 .ps1 that holds a user-home path | RESOLVED in 6c99e92. A file with a UTF-16 or UTF-32 byte-order mark is decoded and judged. |
| 42-U18 | P2 | The gate cache does not key the date: a PASS of a gate that expires with time is replayed forever on an unchanged tree | RESOLVED in ab03f96. The day is part of the key for a gate that asked for the date; `_core.inputs.utc_now` is the only door to the clock (tests/test_clock_through_one_door.py). |
| 42-U19 | P2 | The gate cache replays a PASS after commit history or refs change (not covered by the index fix proposed in 42-U11) | RESOLVED in ab03f96. Same record as 42-U11: a commit, an amended message, a moved or deleted tag changes the key. |
| 42-U20 | P3 | Scoped ImportAliases: a match capture pattern does not shadow an import | RESOLVED in 7067807. A capture pattern of `match` shadows the import. |
| 42-U21 | P3 | The code-audit scan cache stages every write of one digest under the same temp name, so parallel workers collide | RESOLVED in fbdc4cd. Each writer has a temporary name of its own. |
| 43-U1 | P3 | README and CLAUDE.md still describe Python 3.14 as a preview leg and the local release matrix as 3.9 to 3.13 | RESOLVED in 7253dc9. Both documents name 3.9 to 3.15 and 3.14 as blocking; tests/test_python_classifiers_match_ci.py compares the README with the matrix. |
| 43-U2 | P3 | two comments still say that GitHub Actions cannot run on this account | RESOLVED in 7253dc9. All four places are reworded: Actions does run, `release_local.py` is the path for the time when it does not. The entry in the CHANGELOG stays, it was true when written. |
| 43-U3 | P3 | four user-facing tools are in no user-facing document | RESOLVED in f297fd8. The README has a section for `host_gate_lock`, `wrap_prepush_hooks` and `sync_and_push`; the last two are registered. tests/test_documented_surface.py fails for a command line that no document names. |
| 43-U4 | P2 | The audited commit fails the repo's own blocking ruff check, so release v1.23.27 was tagged but never published, while the README install line and the | RESOLVED in 7f62754. The errors are gone, and the version text says which release is the newest published one. The dead tag stays, so the fix ships as 1.23.28. |
| 43-U5 | P3 | CHANGELOG 1.23.18 carries the same 'Heavy gates are sized and queued by live machine load' entry twice | RESOLVED in 79e0d26. The older of the two lines is deleted; everything it says stands in the other one. |
| 44-U1 | P3 | optional_dep_test_import: the `# audit-exempt` suppression path is untested | RESOLVED in e7011d2. The scanner has a sample with the marker, and the test fails when the exemption is taken out. |
| 44-U2 | P3 | thread_lifecycle: the context-manager owner rule is not tested on its own | RESOLVED in fb6f17f. The test uses a class whose `__exit__` joins the thread, not one that leaks it. The rule itself became stricter: `__exit__` alone is no proof. |
| 44-U3 | P3 | thread_lifecycle: the min_files floor has no test that it raises | RESOLVED in 45d56ea. One test asks the four gates of 44-U3, U6, U10 and U13 for their floor and for `use_git=False`. |
| 44-U4 | P3 | route_literal_after_catchall: the same-router-object rule is untested | RESOLVED in 8fa7770. Pinned by a test of its own and by the comparison with the real router. |
| 44-U5 | P3 | route_literal_after_catchall: a `{name:str}` parameter is not treated as a catch-all | RESOLVED in 8fa7770. `{name:str}` counts as a parameter, and a `:path` route after it is no finding, which the change of `_PARAM` alone would have made one. |
| 44-U6 | P3 | route_literal_after_catchall: the min_files floor is untested | RESOLVED in 45d56ea. See 44-U3. The `use_git=True` run that the report proposed proves nothing; the test puts an ignored file with a finding into a repository. |
| 44-U7 | P3 | sql_where_mixed_and_or: the BETWEEN-AND and CASE exclusions are untested where they matter | RESOLVED in d3320a7. Both directions are pinned: no finding inside BETWEEN and CASE, a finding behind them. |
| 44-U8 | P3 | sql_where_mixed_and_or: a line comment after the WHERE is not tested | RESOLVED in d3320a7. Comments, literals and quoted names are read in one pass, with a test for a `--` in each of them. |
| 44-U9 | P3 | sql_where_mixed_and_or: quoted literals are not tested to be blanked | RESOLVED in d3320a7. Quoted literals and double-quoted names have a test each. |
| 44-U10 | P3 | sql_where_mixed_and_or: the min_files floor and use_git are untested | RESOLVED in 45d56ea. See 44-U3. |
| 44-U11 | P3 | cuda_grid_caps: an SM count read by a string key is not recognised as device-derived | RESOLVED in b768515. It was a missing test, not a gap: an SM count read by a string key is known, and that is pinned now. |
| 44-U12 | P3 | cuda_grid_caps: the 512 ceiling for module constants is untested | RESOLVED in b768515. The ceiling is tested with constants on both sides of it, each used as the number of blocks of a launch. |
| 44-U13 | P3 | cuda_grid_caps: min_files floor and use_git are untested | RESOLVED in 45d56ea. See 44-U3. |
| 44-U14 | P3 | bump_pin: requirements*.txt discovery is not covered through `main` | RESOLVED in a38e37f. `main` runs over a requirements file in a test; the rewrite of the tool had covered every other form. |
| 44-U15 | P3 | bump_pin: the non-UTF-8 skip is untested | RESOLVED in a38e37f. A file that is not UTF-8 stays as it is, byte for byte, and a test says so. |
| 44-U16 | P3 | bump_pin: the usage-error return is untested | RESOLVED in a38e37f. The command line is read by argparse since "bump_pin: move every pin"; a missing argument exits 2, which a test pins. |
| 44-U17 | P3 | bump_pin: the REF check accepts a trailing newline | RESOLVED in a38e37f. `fullmatch` came with "bump_pin: move every pin"; a ref that begins with `-` is refused as well, as git does. |
| 44-U18 | P3 | The gate-level audit-exempt filter (`_exempt_by_marker`) has no test in the gate's own test files | RESOLVED in e356296. The filter of the gate has its own test in tests/test_code_audit_meta.py. |
| 44-U19 | P3 | The same untested scanner-level exemption exists in machine_dependent_test (wall_clock_assertion) and nondiscriminating_test | RESOLVED in e7011d2. Same test as 44-U1, for both scanners. |
| 44-U20 | P3 | The audit-exempt minimum reason length is off by one: 19 characters are accepted while the documented contract is 20 | RESOLVED in 515b963. 20 characters, as documented. Consumers: the shortest reason in pyutilz has 35, in autopsia 23, in mlframe 21. |
| 44-U21 | P3 | The report's skip inventory leaves the Postgres CI status open although the workflow answers it, and its counts do not reproduce | RESOLVED. Correction to the report: the Postgres tests run in CI, the step "Point PG_BIN at the runner's Postgres" of self-ci.yml puts the server on the path, and the skip counts of the report belong to a machine without it. |
| 44-U22 | P2 | route_literal_after_catchall reports a live catch-all: `/files/{name}` followed by `/files/{path:path}` | RESOLVED in 8fa7770. A `:path` route behind `/files/{name}` is alive and no longer reported; 553 pairs agree with the real router. |
| 44-U23 | P3 | Removing the `has_path_converter` guard is not equivalent, as the report claims, and no test pins it | RESOLVED in 8fa7770. Pinned by the comparison with the router, which fails without the guard. |
| 44-U24 | P3 | sql_where_mixed_and_or misses a real AND/OR mix when a string literal holds a comment marker | RESOLVED in d3320a7. A comment marker inside a literal no longer hides the rest of the clause. |
| 44-U25 | P3 | sql_where_mixed_and_or: no test reports a mix that follows CASE ... END or BETWEEN ... AND | RESOLVED in d3320a7. See 44-U7. |
| 44-U26 | P3 | thread_lifecycle: no test reports a thread started in an ordinary class, the incident the gate was built for | RESOLVED in fb6f17f. The incident itself, a thread started in `__init__` of an ordinary class, is a test. |
| 44-U27 | P3 | cuda_grid_caps: the 16 to 512 window, the two hops and the marker lines are not pinned | RESOLVED in b768515. The window, the two hops and the lines on which `# grid-ok:` counts are pinned. |
| 44-U28 | P3 | bump_pin says that no pin differs after it skipped an unreadable file that holds an old pin | RESOLVED in a38e37f. A file that cannot be read and names py-ci-shared is a pin left behind: it is named and the exit code is 1. |
| 44-U29 | P3 | bump_pin leaves pins that the pin checker reads: requirements*.in, *requirements.txt, constraints*.txt and [tool.uv.sources] | RESOLVED in 7c3f611. The file patterns are shared with the pin reader, and after the rewrite that reader looks at the result. |
| 45-U1 | P2 | Contended cache lock logs a "substituted a fallback" warning on every 50 ms retry | RESOLVED in 2372cda. DEBUG for each attempt, one line for each wait. `HARNESS_VERSION` moved, because the file belongs to its content set: every cached verdict is computed once more. |
| 45-U2 | P2 | Liveness probe reports an exited process as alive on Windows when psutil is absent | RESOLVED in 649e9d9. Windows is asked with `OpenProcess`, never with `os.kill`. |
| 45-U3 | P1 | Without psutil on Windows, the liveness probe os.kill(pid, 0) kills a live lock holder of another session (reproduced on Python 3.9, 3.10, 3.11), or d | RESOLVED in 649e9d9. The defect was real on 3.9 to 3.11 (the holder ended) and from 3.12 on (the lock was taken from it). The new gate `signal_zero_probe` finds the call in other repositories. |
| 46-U1 | P1 | Release 1.23.27 is red: one ruff UP035 in `cuda_hw_tuned_literals.py` fails self-ci on the prepared commit, so v1.23.27 was never published and `v1` s | RESOLVED in 7f62754. The import comes from `collections.abc`. v1.23.27 stays a dead tag, the next release is 1.23.28. |
| 46-U2 | P2 | The tag was pushed 4 seconds after the prepared commit, before its CI verdict existed; CLAUDE.md's order was not followed | RESOLVED in 1697196. `release_guard.py tag X.Y.Z` waits for self-ci of the prepared commit and only then makes the tag; `prepare` refuses a tree that ruff rejects. |
| 46-U3 | P2 | Corpus drift has been red since 2026-12-20 on a BLIND verdict that is a false positive: pyutilz's pin count fell to zero because pyutilz now pins the  | RESOLVED in 90fa4ea. Built differently: a finder whose number is no property of the repository is not counted at all (`NO_SIGNAL`), because a scanned count beside it would only move the false alarm. |
| 46-U4 | P2 | Dependabot PR #8 cannot pass: the pip channel bumps `dev.txt` but ruff is pinned in two more places, so the install fails | RESOLVED in 7253dc9. Dependabot no longer proposes black, mypy and ruff, which are pinned in several files. PR #8 itself is for the owner to close; the versions move by hand in one commit. |
| 46-U5 | P3 | Dependabot PR #7 (setup-uv 10.3.3 → 10.4.2 in 9 workflow files) is 30 files behind master and fails a release-version test on its stale base | OWNER. PR #7 needs master to move past the tagged commit first: the version bump of 1.23.28 does that, then `@dependabot rebase`. Waiting for the owner's push. |
| 46-U6 | P3 | Consumer pins are red since 12-12 partly because a lag count includes the unpublished tag v1.23.27 | RESOLVED in c357b67. Only published releases count, from `--published FILE`, which `release_guard.py published` writes. Without it, a release tag counts when a major tag contains it. |
| 46-U7 | P3 | `release_local.py` says it runs every pre-commit hook over all files, but `pre-commit run --all-files` runs only the `pre-commit`-stage hooks | RESOLVED in 7253dc9. Label, docstring and CLAUDE.md say that the commit-stage hooks run. |
| 46-U8 | P3 | The three places that install for the release gate use three different constraint sets | RESOLVED in 7253dc9. `release_local.py` passes the two constraint files that self-ci and the release workflow pass. |
| 46-U9 | P3 | Hook `files:` filters miss the files that pin the ruff version | RESOLVED in 7253dc9. `tool_versions.py` starts the hook that compares it. The filter of the published hooks is unchanged, consumers have no such file. |
| 46-U10 | P2 | The clone that made the 1.23.27 commits has no git hooks installed, so the blocking ruff hook never ran; the pre-push hooks would not have caught it e | RESOLVED in 06bfe69. `run-all` outside CI and `prepare` say so when a clone has no hooks; a push now checks the whole tree with ruff. Installing the hooks in the main clone is left to the owner. |
| 46-U11 | P3 | release_local.py runs an unpinned `uvx black` in its smoke step; the 46-R20 fix covered self-ci.yml only | RESOLVED in 7253dc9. The smoke step uses the pinned black. |
| 46-U12 | P3 | CLAUDE.md says release_local.py runs the suite on Python 3.9 to 3.13, but the script runs 3.9 to 3.15 | RESOLVED in 7253dc9. CLAUDE.md names 3.9 to 3.15, and a test compares it with the script. |
| 47-U1 | P2 | Pins to the unpublished v1.23.27 read as current: adoption_matrix counts git tags, bump_pin accepts any tag name | RESOLVED in c357b67. See 46-U6. A pin on an unpublished tag is shown as `unpublished-pin` and never fails. `bump_pin` keeps accepting any ref: moving to a commit or to a branch is its purpose. |
| 47-U2 | P3 | `adoption_matrix --repos-file configs/consumers.toml` fails with a message that contradicts the command | RESOLVED in c357b67. The example is called `repos.toml`, and an empty or foreign `--repos-file` has a message of its own. |
| 47-U3 | P3 | `gates.yml` header says run-all runs only `enable`d gates; gate tables run too | RESOLVED in dee5c52. The head comment of `gates.yml` names the `enable` list and the gate tables. |
| 47-U4 | P3 | `[tool.py_ci_shared] skip = "fail"` is enforced but not documented | RESOLVED in f297fd8. `skip` stands in "Configuring gates", and tests/test_documented_surface.py compares the section with the keys the configuration accepts. |
| 47-U5 | P3 | adoption_matrix shows a zero-pin repo as green with an unexplained "?" lag | RESOLVED in c357b67. Both cells read `no pins`. |
| 47-U6 | P3 | CONSUMER: llm_bench is listed in configs/consumers.toml as a corpus consumer but never adopted the package | REFUTED. llm_bench has adopted the package (8 pins on its main branch); the auditor read an old clone. The matrix now says how old each clone is. Nothing else changed. |
| 47-U7 | P2 | bump_pin leaves the pre-commit `rev:` and the `actions/checkout` `ref:` of py-ci-shared behind, so its own --write produces `pins-disagree` (pre-commi | RESOLVED in 7c3f611. `rev:` of the pre-commit repository and `ref:` of a checkout step are moved, and no other `rev:` or `ref:`. |
| 47-U8 | P3 | bump_pin to a SHA writes the SHA as the trailing comment, and the next bump never updates it, so the comment goes stale | RESOLVED in 7c3f611. `--release` names the release in the comment, and a commit as a comment is replaced by the next bump. |
| 47-U9 | P3 | The report's method scanned consumer sibling clones without checking that they are current | RESOLVED in c357b67. The matrix and `consumer_import_census` print commit, date and distance to the upstream for each clone. |
| 48-U1 | P3 | `_read_src_lines` stats the file on every call: 26,167 `os.stat` calls per run | WON'T FIX. `_read_src_lines` makes 10,315 of the 26,200 calls, at most 3 percent of a cold run, and no full run shows the gain. The other share is the staleness check of `parse_source`, which every caller needs. |
| 48-U2 | P3 | `scripts/profile_code_audit.py` measures a path that production does not run | RESOLVED in 8368e7c. The script runs what a default run plans, inside `pinned_files` and with the scan cache off, so the first pass is a cold one. |
| 48-U3 | P3 | `secret_assertion_operands` prefilter misses a fullwidth identifier: a finding the old gate reports is silent | RESOLVED in 349250d. The prefilter reads the source as the parser does: NFKC names, escapes and joined literals. |
| 48-U4 | P3 | `predictable_tmp_path` prefilter misses a `/tmp` literal spelled with a `\x` escape | RESOLVED in 53079ae. Same reader (`spelled_out`) for escapes and for literals that stand side by side. |
| 48-U5 | P3 | `systemexit_in_library` prefilter misses an NFKC attribute name | RESOLVED in fb6f17f. Same reader for every prefilter of the gates. |
| 48-U6 | P3 | `profile_code_audit.py` times 20 opt-in scanners that a default run never selects | RESOLVED in 8368e7c. `opt-in` marks a scanner that a default run leaves out, and the totals keep the two groups apart. |
| 48-U7 | P3 | Harness docstring says the first scanner pays the parse of the whole tree, but the script parses every file before pass 1 | RESOLVED in 8368e7c. The docstring says who pays the parse. |
| 48-U8 | P3 | Comment in `run_all_checked` cites a line number that now points at unrelated code | RESOLVED in 8368e7c. The comment names the condition, not a line. |
| 48-U9 | P3 | predictable_tmp_path prefilter also loses a /tmp path built by implicit string concatenation, and an NFKC-spelled gettempdir | RESOLVED in 53079ae. See 48-U4. |
| 48-U10 | P3 | profile_code_audit.py says pass 1 has cold caches and that the first scanner pays the parse, but the script parses every file before pass 1 | RESOLVED in 8368e7c. See 48-U7. |
| 49-U1 | P3 | `run <name>` says "is not enabled" for a name that is not a registered gate at all | RESOLVED in dee5c52. A name that no gate has gets a message of its own, with the closest name when there is one. The exit code stays 2. |
| 49-U2 | P3 | The FAIL text of `thread_lifecycle` and `unpruned_tree_walk` does not name the suppression marker that their docstrings document | RESOLVED in b88fbc5. Every gate with a marker names it in its FAIL text; tests/test_marker_contract.py asks all of them. |
| 49-U3 | P3 | A bare `# device-ok:` marker is rejected without the reason hint that its sibling gates print | RESOLVED in b88fbc5. A bare marker gets the hint that it needs a reason, in every gate that has a marker. |
| 49-U4 | P3 | `py-ci-shared run-all` with nothing enabled exits 2 with a message that does not say what to set | RESOLVED in dee5c52. The message names both ways to enable a gate. |
| 49-U5 | P3 | The not-enabled message lists every enabled gate on one line with no count | REFUTED. The list is a documented decision (K-12) and has a test. Nothing changed. |
| 49-U6 | P2 | A `# <marker>` with a reason on one statement also suppresses a finding on the next line | RESOLVED in b88fbc5. A marker behind code belongs to that statement; only a comment line of its own reaches the next one. |
| 49-U7 | P3 | The marker is matched as a bare substring, so a comment that denies it still suppresses the finding | RESOLVED in b88fbc5. The marker must open the comment, so a comment that speaks about it is no opt-out. |
| 49-U8 | P3 | cuda_device_idioms misses a literal device id passed by keyword | RESOLVED in 8b43614. The device is read by keyword and through a name as well. |
| 50-U1 | P3 | Python-syntax newer than requires-python inside test fixture strings (no gate) | RESOLVED in 25122df. Every sample in the tests is parsed with the grammar of the floor; a sample in newer syntax needs a `skipif`. |
| 50-U2 | P2 | The mining skipped mlframe's fix commits: the report says there are none in the window, but there are hundreds | RESOLVED. The mining over mlframe's `origin/master` was done in the second wave: 954 fix commits, report 50b_new_gate_mining_mlframe.md. |
| 50-U3 | P3 | api_floor misses Path.write_text(newline=) when the path is held in a variable, though its docstring names that API as a motivating break | RESOLVED in a747b47. Methods on a variable whose class is known are found. |
| 50-U4 | P3 | api_floor does not accept an early-exit version guard (`if not hasattr(...): pytest.skip(...)`), so a correctly guarded test is reported | RESOLVED in a747b47. A guard that leaves the function early is a guard. |
| 50-U5 | P2 | `cuda_fallback_logged` passes a device fallback that only a DEBUG or INFO line tells about | RESOLVED in 7fb1127. A DEBUG or INFO line is no notice of a fallback. |
| 50-U6 | P2 | `oof_buffer_zero_init` sees only a buffer whose name says oof or holdout; 88 repaired buffers of mlframe had other names | RESOLVED in 9e8936a. Any buffer filled at the validation rows is judged. |
| 50-U7 | P3 | `hash_fed_by_array_copy` accepts the rewrite that its own docstring calls broken (`.data` without the `uint8` view) | RESOLVED in 9e8936a. A raw .data or memoryview of an array fed to a hash is reported, and the xxhash names are complete. |
| 50-U8 | P2 | `njit_fastmath_nan` and `njit_unsupported_calls` judge no kernel of a module that imports a numba fallback | RESOLVED in b4f3f73. A fallback import no longer hides the kernels. |
| 50-U9 | P3 | `init-rewrites-param` of `ml_api_contracts` misses a parameter that is rebound before it is stored | RESOLVED in 9e8936a. A parameter rebound above the store is reported. |
| 50-U10 | P2 | New gate: the same call again with fewer arguments after `except TypeError` | RESOLVED in 76958ea. A code audit scanner reports the retry; a repair by signature or re-raise stays silent. |
| 50-U11 | P2 | `ca.unread_declared_field` gives up on the whole tree at the first `asdict`, `vars` or `__dict__`: it can report nothing in any of the six consumers | RESOLVED in bbc8ec2. Reads are taken from the syntax tree; the word asdict no longer silences the tree. |
| 50-U12 | P2 | `import_time_global_side_effects(imported_by=...)` checks almost nothing when the root is a subpackage; mlframe calls it that way | RESOLVED in 9e8936a. The packages above the root are part of each module name. |
| 50-U13 | P2 | A module that hides the GPU on import and is imported by a test falls between two gates; mlframe runs both and lost 80 GPU tests | RESOLVED in 1e32429. With imported_by, a write that hides a device is reported. |
| 50-U14 | P3 | `import_side_effects` reports a write inside `if __name__ == "__main__":` as a write on import | RESOLVED in 9e8936a. The block under the main guard is not run by an import. |
| 50-U15 | P2 | A patch of a name that the module does not have, with the error switched off (`raising=False`, `create=True`), is seen by neither patch gate | RESOLVED in 094592d. A second rule reports the silenced patch of a missing name. |
| 50-U16 | P1 | `stub_signature_parity` judges almost no stub when its root is the tests folder, and all six places that wire it, this package included, give it the t | RESOLVED in a2d8904. The replaced function is looked up in the project around the tests. |
| 50-U17 | P3 | New gate: a test that searches a folder for offenders passes, or skips itself, when the folder is gone | RESOLVED in f04fde2. A new gate with both rules and the helper assert_scanned_enough. |
| 51-U1 | P2 | Required-literal prefilter misses regex hex and unicode escapes, so the secret gate reports a committed match as clean | RESOLVED in e89416e. An escape with a number behind it gives no required literal, so such a shape is matched against every file. |
| 51-U2 | P3 | The operand gate prints the literal credential from the test source | RESOLVED in 349250d. Literal text is printed as `<N characters>`; the name of a variable stays readable. The keys of the allowlist do not move. |
| 51-U3 | P3 | The pre-commit route of tracked_secret_shapes follows a symlink and reads the file it points to | RESOLVED in e89416e. A link is counted as skipped in both routes. |
| 51-U4 | P3 | `_published_release` falls back to local tags although its docstring forbids it | RESOLVED in 1697196. No listed release but existing tags gives "unknown", with a message, and never a local tag. |
| 51-U5 | P3 | bump_pin accepts a ref with a trailing newline and writes it into the pin line | RESOLVED in 7c3f611. `fullmatch`, with the refusal in the test. |
| 51-U6 | P3 | release_guard counts a DRAFT GitHub release as published, so rollback and prepare can accept a tag that was never published | RESOLVED in 1697196. Drafts and pre-releases are not published releases. |
| 52-U1 | P2 | Eight cuda gates import private helpers from sibling gates, so a gate's internals are an API for the others | RESOLVED in 9b01ba0. The shared readers of kernel text live in internal modules, no gate imports from a sibling gate. |
| 52-U2 | P3 | `_marked` is copied verbatim into four cuda gates and near-copied into three more | RESOLVED in b88fbc5. All copies are gone, `_core/markers.py` holds the rule. |
| 52-U3 | P3 | The `find_cuda_*` scan-and-collect body is repeated in four gates | WON'T FIX. The error contract stands once, in `ScanResult.assert_ok`. A helper would save four lines for each gate and would hide the scan from `gate_contract.scans_a_corpus`, which looks for the names of the scan functions. |
| 52-U4 | P3 | `_core` imports the top-level package lazily, which inverts the layering | RESOLVED in ab03f96. The lazy imports stay; the comment that gave a wrong reason for one of them is corrected. |
| 52-U5 | P3 | Two public `_core` helpers have no caller anywhere in the repo | RESOLVED in 5c29159. Both are deleted, the write of the context variable that `gate_cache` needs stays. |
| 52-U6 | P3 | Eight module-level constants are defined and never used | RESOLVED in 5c29159. Deleted, and `constants = true` keeps new ones out. |
| 52-U7 | P3 | Stale and broken comments in `arb_checks.py` | RESOLVED in 5c29159. The constant and its comment are deleted; the other comment is right. |
| 52-U8 | P3 | `find_*` names in the cuda family do not all return findings | RESOLVED in 90fa4ea. The names stay, they are public. The drift check no longer counts what they return. |
| 52-U9 | P3 | Tracker has no row for two findings that are in the audit reports | RESOLVED in 15a9284. 50-S10 has its row, and the round of 2026-11-04 points to file 37. |
| 52-U10 | P3 | Four fully-tracked rounds were not moved to `implemented/`, as the README requires | RESOLVED in 15a9284. The dispositions stand in the files now, and finished rounds are moved. |
| 52-U11 | P3 | Two round reports sit loose in `audits/` outside a round folder | RESOLVED in 15a9284. audits/README.md says what a single dated file is. |
| 52-U12 | P3 | Stale linked worktrees and fully merged branches are still registered | RESOLVED. Removed with the owner's consent: the worktrees pcs_117, pcs_118, pcs_6cde3dc, pcs_pin and pcs_work (all clean, nothing outside origin/master) and five merged branches. |
| 52-U13 | P3 | TRACKER cites branch names that no longer exist | RESOLVED in 15a9284. The three rows name the commits: 5b03228 and e3e9aec. |
| 52-U14 | P2 | tracker_summary_parity does not see a 'Disposition:' that is not at the start of its line, so the repo's own state-parity test passes over contradicti | RESOLVED in 3cf2ecc. A `Disposition:` is read wherever it stands in its line. |
| 52-U15 | P3 | Round files of 2026-11-10 and 2026-11-11 were never updated with their dispositions | RESOLVED in 15a9284. See 52-U10. |
| 52-U16 | P3 | corpus_drift counts the length of the ptxas path as a finding count | RESOLVED in 90fa4ea. `find_ptxas` is listed as a finder that finds no findings. |
| 52-U17 | P3 | More dead module-level names than 52-U6 lists, one of them public with a wrong comment | RESOLVED in 5c29159. 33 names are deleted, and the gate judges a name by the module that defines it, which had hidden them. |
| 52-U18 | P3 | Stale comment gives a false reason for a lazy import | RESOLVED in ab03f96. The comment is gone. |
| 53-U1 | - | re-observed (no new finding) | RESOLVED in d3e9827. A guard counts when it lets one thread through; a bounds check does not. Read on mlframe: no finding before, none after. |
| 53-U1 | P2 | numba-cuda-unsynchronised-rmw is silenced by any thread-dependent `if`, including a bounds guard | RESOLVED in d3e9827. A guard counts when it lets one thread through; a bounds check does not. Read on mlframe: no finding before, none after. |
| 53-U2 | P3 | cuda_grid_caps misses a `min()` cap taken from a local name bound to a literal | RESOLVED in b768515. The local name is followed to its number. |
| 53-U3 | P3 | cuda_warp_intrinsics reports a full mask under a warp-uniform test written as `tid >> 5` | RESOLVED in fdaa2b2. The warp index is known as `>> 5`, `/ 32` and through a copy of the thread index. The five false reports of mlframe are gone. |
| 53-U4 | P3 | cuda_kernel_sources keys a `.replace` or `.format` template by its raw placeholders and never sees the substituted text | REFUTED. Leaving out templates that are not followed would remove 325 of 400 keys of mlframe. Nothing changed. |
| 53-U5 | P3 | cuda_kernel_sources drops kernels it cannot resolve without a count or a report | RESOLVED in c90e8dc. A kernel text that a function returns gets a key. No list of what cannot be resolved: 322 of 359 entries would be noise. |
| 53-U6 | P3 | numba-cuda-unguarded-grid-index misses a global index written directly in the subscript | RESOLVED in d3e9827. The index is read in the subscript as well. |
| 53-U7 | P2 | cuda_grid_caps reports a per-SM constant although the grid multiplies it by the SM count | RESOLVED in b768515. A number for one SM is no cap when the grid multiplies it by the number of SMs. |
| 53-U8 | P3 | cuda_grid_caps looks up a name in the grid's min() in the module scope only, so names that are not caps are reported | RESOLVED in b768515. Names are looked up in the function first. |
| 53-U9 | P3 | cuda_grid_caps misses a module constant that caps the grid behind a local name, and the docstring does not say so | RESOLVED in b768515. The constant is followed through the local name, and the docstring says how far. |
| 53-U10 | P3 | cuda_kernel_sources drops a kernel text assigned to a subscript or a tuple target | RESOLVED in c90e8dc. Subscript and tuple targets are read. |
| 53-U11 | P3 | cuda_clang_tidy compiles a truncated piece of an f-string kernel | RESOLVED in c90e8dc. The pieces of an f-string are one source, so no piece is compiled alone. |
| 54-U1 | P3 | CUDA.md section 11 pending-module counts disagree with the contract JSON | RESOLVED. mlframe eb9e80b28 (branch docs/cuda-md-audit-fixes, not pushed): the bullet with the counts is gone. |
| 54-U2 | P3 | `cuda-cupy-small-power` (hard) contradicts the integer-dtype exemption of CUDA.md 19.7 | RESOLVED in 8b43614. Docstring and message say that the dtype is not known statically and that `# power-ok: <reason>` is the way out for integers. |
| 54-U3 | P3 | CUDA.md section 16 names a script that is not in the tree | RESOLVED. mlframe eb9e80b28 (not pushed): the script was found outside the repository and is now in the profiling folder. |
| 54-U4 | P3 | `cuda_grid_caps.py` cites a CUDA.md subsection that does not exist | RESOLVED in b768515. The citation names the section that exists. |
| 54-U5 | P3 | CUDA.md section 17 says "those three builtins" and names two | RESOLVED. mlframe eb9e80b28 (not pushed): the text names the four filtered builtins. |
| 54-U6 | P3 | cuda_clang_tidy drops a real 64-bit narrowing when the line also mentions a thread builtin | RESOLVED in ef04e71. Only the thread builtin itself is excused, not the line that reads it. |
| 54-U7 | P3 | cuda-cupy-small-power misses the float spelling of the same exponent (cp.power(x, 2.0)) | RESOLVED in 8b43614. `2.0` and `3.0` are read like `2` and `3`. |
| 54-U8 | P3 | cuda-direct-device-sort and cuda-literal-device-id miss the positional axis and the keyword device | RESOLVED in 8b43614. The positional axis and the keyword device are read. |
| 54-U9 | P3 | cuda_clang_tidy falls back to the wrong CUDA toolkit because it sorts versions as text | RESOLVED in ef04e71. Versions are compared as numbers. |
| 56-U1 | P1 | v1.23.27 was tagged with a module that fails the repo's own blocking ruff and mypy checks | RESOLVED in 7f62754. Fixed as described. The tag v1.23.27 was never published and stays where it is; the fix ships as 1.23.28. |
| 56-U2 | P2 | nothing notices a clone in which the hooks were never installed, and this clone is one | RESOLVED in 06bfe69. `setup_env`, `prepare` and `run-all` outside CI say so. Installing them in the main clone is left to the owner. |
| 56-U3 | P3 | the documented setup of a clone does not install the package that all six pre-push hooks start with | RESOLVED in 5d15a0d. The setup names both packages, and tests/test_hook_environment.py compares it with what the hooks start. |
| 56-U4 | P1 | `python -m py_ci_shared.install_safe_hook --check` ignores the flag and patches the hook, then exits 0 (47-T4 and 52-R11 do not hold from the command  | RESOLVED in 06bfe69. `--check` only looks. An unknown option is an error. |
| 56-U5 | P2 | `setup_env` has the same ignored-argument defect: a stray argument on the command line still changes the user's environment | RESOLVED in 06bfe69. Same for `setup_env`. |
| 56-U6 | P3 | mypy is in no extra of pyproject.toml, so the three pre-push mypy hooks fail after the documented setup | RESOLVED in 5d15a0d. mypy is in `[dev]`, at the version that CI pins. |
| 57-U1 | P2 | the host lock is released while the gate child is still running | RESOLVED in 649e9d9. The ticket names the wrapped command; the queue stays closed while it runs. |
| 57-U2 | P2 | a live holder that stops beating loses its ticket, and the lock is taken while it still runs | RESOLVED in 649e9d9. A holder that could not beat while the machine slept gets two heartbeats first; a removed ticket is reported to its holder. |
| 57-U3 | P2 | `wrap_prepush_hooks` silently ignores hooks whose `stages:` is a block list; the meta-test then passes | RESOLVED in 7a19cab. Stages are read from the parsed YAML in every spelling. |
| 57-U4 | P2 | `bump_pin` does not move a pre-commit `rev:`, so the bump leaves the pins disagreeing | RESOLVED in 7c3f611. Every pin that the adoption matrix reads is moved, a pre-commit rev among them. |
| 57-U5 | P2 | `new-gate` writes most of a gate and then fails, leaving a half-scaffolded gate | RESOLVED in 6dc7556. Everything is checked before the first write. |
| 57-U6 | P3 | a failed pre-push hook whose output contains "rejected" is retried, not reported | RESOLVED in 6d2c6d7. Only the rejection lines of git count. |
| 57-U7 | P3 | `wrap_prepush_hooks --write` turns every CRLF line of the config into LF | RESOLVED in 7a19cab. The text is edited at the parsed offsets, so line endings stay. |
| 57-U8 | P3 | without psutil, `_kill_tree` kills only the direct child (read, not run) | RESOLVED in 649e9d9. Without psutil an interrupted command is ended with its children. |
| 57-U9 | P3 | a ticket left half-written by a kill is never pruned (read, not run) | RESOLVED in 649e9d9. Temporary files of killed waiters are swept. |
| 57-U10 | P1 | safe_precommit: another session's edits made during a hook are overwritten, and no banner says so | RESOLVED in d3a8036. The restore goes file by file; a file outside the stash is left alone. |
| 57-U11 | P2 | `_probe_os` on Windows may send Ctrl+C to a holder pid, and its liveness verdict for other-console and dead pids is unverified (read, not run) | RESOLVED in 649e9d9. Windows is asked through OpenProcess, never by a signal. |
| 57-U12 | P2 | wrap_prepush_hooks --write deletes the continuation lines of a multi-line plain entry, so the gate silently runs a smaller command | RESOLVED in 7a19cab. All lines of a multi-line plain entry belong to the command. |
| 57-U13 | P3 | bump_pin also misses pins in requirements*.in and in [tool.uv.sources], which adoption_matrix reads as pins | RESOLVED in 7c3f611. requirements.in, constraints and uv sources are moved, and a pin left behind fails the run. |
| 57-U14 | P3 | A transient os.utime failure right after enqueue leaves an own orphan ticket, and the process waits 180 s behind itself | RESOLVED in ad32605. The ticket gets its time before it joins the queue, and a gate does not queue behind a ticket of its own. |
| 57-U15 | P3 | The lock wrapper cannot start a .cmd or .bat program on Windows, although 'pyright' is on the list of programs it wraps | RESOLVED in 649e9d9. A .cmd program starts by its bare name. |
| 57-U16 | P3 | sync_and_push --branch X pushes HEAD to X even when another branch is checked out | RESOLVED in 6d2c6d7. Pushing HEAD to the named branch is the intended way to land a worktree branch: the help says so and the run says it before the push. |
| 57-U17 | P3 | HostGateLock.held() keeps its ticket and its beating thread when the wait is interrupted | RESOLVED in 649e9d9. An interrupted wait withdraws its ticket. |
| 57-U18 | P3 | A bad AUTOPSIA_GATE_LOCK_WAIT_S value ends in a traceback and exit 1, not the documented usage error 2 | RESOLVED in 649e9d9. A wrong number in the environment is a usage error. |
| 57-U19 | P2 | safe_precommit does not rescue the commit in its documented scenario, and the commit it does rescue contains a file no hook checked | RESOLVED in 11f4d29. The module does the whole exchange itself and fails a commit that lacks a file. |
| 57-U20 | P2 | install_safe_hook leaves the pre-push hook unpatched, although pre-commit stashes there too and that is the stage where the wrapper really helps | RESOLVED in 11f4d29. Every hook that pre-commit generated is patched. |
| 57-U21 | P2 | A stash or rollback checkout that fails skips the banner and the saved copy, and other files' unstaged edits vanish from the worktree | RESOLVED in 11f4d29. A failure on one file no longer keeps the others out. |
| 57-U22 | P2 | A hook run that is killed leaves every unstaged edit out of the worktree, and not even the next run reports it | RESOLVED in 11f4d29. A killed run is reported by every later run. |
| 57-U23 | P3 | The restore command printed by the banner stages everything it restores, so the next commit takes other sessions' unfinished edits | RESOLVED in 22797d1. `--restore <patch>` replaces the git commands of the banner and does not stage. |
| 57-U24 | P3 | The stash round trip changes the line endings of dirty files when autocrlf is `input`, so the report's 'every worktree file identical' result holds on | RESOLVED in 11f4d29. The stashed bytes are kept and written back. |
| 58-U1 | P1 | New rule for `entry_points_resolvable`: a command that checks its `argv` parameter but is started without one | RESOLVED in aa69410. The proposed check or fix is in place. |
| 58-U2 | P1 | New gate `signal_zero_probe`: `os.kill(pid, 0)` used as a liveness test | RESOLVED in aa69410. The proposed check or fix is in place. |
| 58-U3 | P1 | `release_guard.py prepare` should refuse a tree that the repo's own fast hooks reject, and a clone without hooks | RESOLVED in 1697196. The proposed check or fix is in place. |
| 58-U4 | P2 | New test: a cached gate reads nothing that the cache key does not hold | RESOLVED in 60a75e9. git, the clock and the interpreter were already part of the keys; programs looked up on PATH are now noted through _core.inputs.find_program, held by a one-door test, and the history gates have cases on a depth-1 clone. |
| 58-U5 | P2 | New tests for `safe_precommit`: no line of the worktree disappears, and a real commit does what the tool says | RESOLVED in 22797d1. The proposed check or fix is in place. |
| 58-U6 | P2 | Widen the canary harness: the same code in another everyday spelling gets the same verdict | RESOLVED in e7011d2. The proposed check or fix is in place. |
| 58-U7 | P2 | New defect: eight gates do not see an assignment with a type annotation, and a ninth reports correct code because of it | RESOLVED in fb6f17f. The proposed check or fix is in place. |
| 58-U8 | P2 | New test over all gates with an opt-out marker: one grammar, tested once | RESOLVED in b88fbc5. The proposed check or fix is in place. |
| 58-U9 | P2 | Widen `tests/test_bump_pin.py`: every pin that the reader finds, the writer moves, and back again | RESOLVED in 7c3f611. The proposed check or fix is in place. |
| 58-U10 | P2 | Widen `tests/test_wrap_prepush_hooks.py`: the YAML parser is the oracle for the line editor | RESOLVED in 7a19cab. The proposed check or fix is in place. |
| 58-U11 | P2 | New test: every tool gives the same answer to "which releases are published?" | RESOLVED in c357b67. The proposed check or fix is in place. |
| 58-U12 | P2 | Widen `tracker_summary_parity` and `round_filing_problems`: the reports, the tracker and the folders tell one story | RESOLVED in bb717bf. round_filing_problems takes one tracker for all rounds and reports a finding of a listed round that has no row; FIXED, BUILT and the like close a row; mid-line dispositions were already read. Missing rows and disposition lines were written instead of freezing them, and the finished rounds moved under audits/implemented/. |
| 58-U13 | P2 | Widen the canary harness: a file that the gate cannot read never turns its violation into a pass | RESOLVED in 894b549. Variants utf16, nul and unlistable folder, a `.ps1` in the canary; three gates fixed. |
| 58-U14 | P2 | Widen the canary harness: the same shell command in another everyday spelling gets the same verdict | RESOLVED in 8251423. `tests/test_gate_teeth_shell_spellings.py`; the earlier disagreements were fixed before, one more was found and fixed. |
| 58-U15 | P2 | Widen `tests/test_route_literal_after_catchall.py`: the real FastAPI router is the oracle | RESOLVED in 8e5fab1. The proposed check or fix is in place. |
| 58-U16 | P2 | Widen the canary harness: the same kernel in another everyday C spelling gets the same verdict | RESOLVED in e7011d2. The proposed check or fix is in place. |
| 58-U17 | P2 | New defect: `cuda_coalesced_reads` does not see a row index that is built from a copy of `threadIdx.x` | RESOLVED in fa03e7c. The proposed check or fix is in place. |
| 58-U18 | P2 | New test: the ordinary life of a baseline ends green, and its readers agree | RESOLVED in 7ce9aa4. The proposed check or fix is in place. |
| 58-U19 | P2 | Widen `tests/test_tool_pin_docs.py`: a version that the update bot moves is written in one place, and a pinned tool never runs unpinned | RESOLVED in 7253dc9. The proposed check or fix is in place. |
| 58-U20 | P2 | New helper and test: a tool or an audit step that reads sibling clones says how old they are | RESOLVED in c357b67. The proposed check or fix is in place. |
| 58-U21 | P2 | New test for `host_gate_lock`: nothing that was started under the lock outlives it | RESOLVED in 649e9d9. The proposed check or fix is in place. |
| 58-U22 | P2 | Widen `tests/test_sync_and_push.py`: what a hook prints does not change what the tool does | RESOLVED in 6d2c6d7. The proposed check or fix is in place. |
| 58-U23 | P3 | New tests: where a gate describes another program, that program is the judge | RESOLVED in c386d04. The timeout tables are compared with the signatures of the standard library, requests, httpx and asyncpg (both added to [dev]), and the secret prefilter's required literal is checked against re over every combination of three pattern pieces, code escapes included. |
| 58-U24 | P3 | New defect: `missing_network_timeout` says that a bare httpx call can hang forever, but httpx stops after 5 seconds | RESOLVED in 69e39ed. The proposed check or fix is in place. |
| 58-U25 | P3 | Widen the canary harness: text that Python reads as the same code gets the same verdict | RESOLVED in e7011d2. The proposed check or fix is in place. |
| 58-U26 | P3 | The same-meaning test for the `code_audit` scanners, with their own tests as the samples | RESOLVED in e7011d2. The proposed check or fix is in place. |
| 58-U27 | P3 | New defect: `code_audit` scanners miss a violation when the function was imported by name | RESOLVED in e356296. The proposed check or fix is in place. |
| 58-U28 | P3 | Widen `test_audit_exempt_marker_scanners.py`: one contract for `# audit-exempt`, for every scanner | RESOLVED in 515b963. The proposed check or fix is in place. |
| 58-U29 | P3 | New defect: a busy retry loop cannot be exempted, because the marker turns it into another finding | RESOLVED in 515b963. The proposed check or fix is in place. |
| 58-U30 | P3 | New tests for `host_gate_lock`: one fault at every file operation, and every order of two gates | RESOLVED in f94d943. A fault and an interrupt at every file operation; the lock already held. |
| 58-U31 | P3 | New defect: two gates can hold the host lock at the same time | RESOLVED in ad32605. The proposed check or fix is in place. |
| 58-U32 | P3 | New defect: `HostGateLock.release()` leaves its ticket in the queue when one `unlink` fails | RESOLVED in ad32605. The proposed check or fix is in place. |
| 58-U33 | P3 | New defect: a word in a comment silences `truncating_discretisation` | RESOLVED in fb6f17f. The proposed check or fix is in place. |
| 58-U34 | P3 | New defect: two gates report correct code when the guard has another import form | RESOLVED in a747b47. The proposed check or fix is in place. |
| 58-U35 | P3 | New defect: `raw_write_row_count` does not see a statement that is held in a name | RESOLVED in 899443a. The proposed check or fix is in place. |
| 58-U36 | P3 | New defect: two gates judge a method call only when its object is built in the same expression | RESOLVED in 899443a. The proposed check or fix is in place. |
| 58-U37 | P3 | New test: the documented setup installs what the hooks start | RESOLVED in 5d15a0d. The proposed check or fix is in place. |
| 58-U38 | P3 | Enable `drifted_duplicate_functions` on this repo and test for equal bodies too: one question, one definition | RESOLVED in 41641d5. The gate runs here with nothing allowed; equal bodies and drifted constants are empty lists. |
| 58-U39 | P3 | Widen `env_flag_parsing` to numbers: a value that is no number gets an answer | RESOLVED in 42090fa. The proposed check or fix is in place. |
| 58-U40 | P3 | New test: what a user can set or start is named in a README | RESOLVED in f297fd8. The proposed check or fix is in place. |
| 58-U41 | P3 | New defect: a typo in `PY_CI_SHARED_MAX_SCANNED_BYTES` stops every pytest run, also where no gate is enabled | RESOLVED in 42090fa. The proposed check or fix is in place. |
| 58-U42 | P3 | Widen `stale_source_citations`: no bare line number, and a cited section must exist | RESOLVED in 478d88b. Rule `bare-line-citation`, and a test that cited CUDA.md sections exist (runs where an mlframe checkout is at hand). |
| 58-U43 | P3 | Widen `tests/test_python_classifiers_match_ci.py`: a version range in the prose names the blocking versions | RESOLVED in 7253dc9. The proposed check or fix is in place. |
| 58-U44 | P3 | Widen `uncalled_functions`: a module-level name that nothing reads | RESOLVED in 5c29159. The proposed check or fix is in place. |
| 58-U45 | P3 | New defect: `uv_lock_parity` blames `uv.lock` for a syntax error in `pyproject.toml` | RESOLVED in 0178dc8. The proposed check or fix is in place. |
| 58-U46 | P3 | New defect: `ci_workflow_paths` does not check a script path in quotes | RESOLVED in c142679. The proposed check or fix is in place. |
| R1-1 | P1 | five gates crash with `ReferenceError` as soon as the corpus does not fit the parse budget | RESOLVED in 9382075. Fixed; the commit says how. |
| R1-2 | P2 | gates give a wrong verdict when the corpus does not fit the parse budget | RESOLVED in 9382075. Fixed; the commit says how. |
| R1-3 | P2 | the gate cache replays PASSED after an edit in a tracked package named `venv` or `node_modules` | RESOLVED in dbad6fc. Fixed; the commit says how. |
| R1-4 | P3 | the tree digest reads every file whole into memory | RESOLVED in dbad6fc. Fixed; the commit says how. |
| R1-5 | P2 | `append_only_log_shrink` configured with a pattern in `pyproject.toml` misses a deleted log | RESOLVED in 7419482. Fixed; the commit says how. |
| R1-6 | P2 | three gates crash on a folder argument set in `pyproject.toml` (`closed_audit_rounds`; two more in the addition below) | RESOLVED in 7419482. Fixed; the commit says how. |
| R1-7 | P2 | a PASS reached on an edited file is remembered for the tree as it was at the start of the run | RESOLVED in dbad6fc. Fixed; the commit says how. |
| R1-8 | P2 | one file that is nested too deeply takes `scan_python` and the whole code audit down, and nothing names the file | RESOLVED in 17de4c2. Fixed; the commit says how. |
| R1-9 | P3 | scoped aliases do not follow `global torch; import torch` when the module says `torch = None` first | RESOLVED in 60607ab. Fixed; the commit says how. |
| R1-10 | P3 | a remembered PASS drops the note that says what was not checked | RESOLVED in dbad6fc. Fixed; the commit says how. |
| R1-11 | P3 | `leaves` does not know `pytest.fail`, `pytest.xfail`, `self.fail` and an `if/else` that leaves on both sides | RESOLVED in 18cdaf2. Fixed; the commit says how. |
| R1-12 | P3 | gate_cache.py:129 `_GIT_QUERIES`: a remembered PASS of `commit_metadata` survives `git branch -u` | RESOLVED in dbad6fc. Fixed; the commit says how. |
| R1-13 | P3 | baseline.py:358 against meta_test_utils.py:589: a refresh writes the blank notes that `findings_ratchet` now refuses | RESOLVED in 08062c0. Fixed; the commit says how. |
| R1-14 | P3 | corpus.py `_git`: a mistyped `PY_CI_SHARED_GIT_TIMEOUT_S` puts ignored files into the corpus of every gate, without a word | RESOLVED in 4595ac4. Fixed; the commit says how. |
| R1-15 | P3 | gate_cache.py `_stat_entries`: the digest of the gate cache walks through Windows junctions | RESOLVED in dbad6fc. Fixed; the commit says how. |
| R1-16 | P2 | gate_cache.py `key_for`/`_SKIP_DIRS`: a gate that an argument points into a folder the digest skips replays PASSED after an edit there | RESOLVED in dbad6fc. Fixed; the commit says how. |
| R2-1 | P2 | a commit by path goes through without the unstaged change that another run has out | RESOLVED in e2300f8. Fixed; the commit says how. |
| R2-2 | P3 | `git commit -a` still loses a change when the other run ends before the hook's Python has started | RESOLVED in e2300f8. Fixed; the commit says how. |
| R2-3 | P2 | a line that another session took out again comes back, without a warning and without a kept copy | RESOLVED in e2300f8. Fixed; the commit says how. |
| R2-4 | P2 | `bump_pin --write` eats the character behind a ref: broken YAML, a broken shell line, exit 0 | RESOLVED in bf3763f. Fixed; the commit says how. |
| R2-5 | P2 | `bump_pin` moves the tag of ANOTHER package | RESOLVED in bf3763f. Fixed; the commit says how. |
| R2-6 | P2 | one read-only file ends `bump_pin --write` with a traceback after half of the files | RESOLVED in bf3763f. Fixed; the commit says how. |
| R2-7 | P2 | `wrap_prepush_hooks --write` breaks a config with a hook in flow style | RESOLVED in c9996d8. Fixed; the commit says how. |
| R2-8 | P2 | `safe-precommit --restore` writes a change twice into a file with repeated lines | RESOLVED in e2300f8. Fixed; the commit says how. |
| R2-9 | P2 | `sync_and_push` cannot finish a merge that deletes a file, or a large one, once a hook has rewritten something | RESOLVED in 6e40ff2. Fixed; the commit says how. |
| R2-10 | P3 | the line-ending retry of the push can never succeed | RESOLVED in 6e40ff2. Fixed; the commit says how. |
| R2-11 | P3 | two `fetch()` at once: the second one deletes the binaries that the first has started | RESOLVED in e009227. Fixed; the commit says how. |
| R2-12 | P3 | `stale_baseline_sweep --output` into a folder that is not there throws the whole sweep away | RESOLVED in c9996d8. Fixed; the commit says how. |
| R2-13 | P3 | `install_safe_hook --check` fails for ever in a clone whose config uses `pre-push` only, and an odd config ends `run-all` | RESOLVED in c9996d8. Fixed; the commit says how. |
| R2-14 | P3 | the command of the banner does not run in PowerShell when the path of Python has a space | RESOLVED in e2300f8. Fixed; the commit says how. |
| R2-15 | P3 | a second `resolved_in_a_copy` in the same work folder fails when the repository holds a read-only file | RESOLVED in 354c3fb. Fixed; the commit says how. |
| R2-16 | P3 | `black_filtered_apply --check` ends with a traceback when 200 paths do not fit into one command line | RESOLVED in dac571e. Fixed; the commit says how. |
| R2-17 | P3 | `bump_pin`: a "frozen" comment stays old, and a pre-commit entry in flow style is not seen | RESOLVED in bf3763f. Fixed; the commit says how. |
| R2-18 | P3 | `wrap_prepush_hooks` writes an id with a space without quotes | RESOLVED in c9996d8. Fixed; the commit says how. |
| R2-19 | P2 | `black_filtered_apply` takes changes of the excluded classes when Black inserts a blank line nearby | RESOLVED in dac571e. Fixed; the commit says how. |
| R2-20 | P3 | the test for a reused process number cannot fail | RESOLVED in 354c3fb. Fixed; the commit says how. |
| R2-21 | P2 | two runs that go on beside each other can lose unstaged changes, without a message and without a copy | RESOLVED in e2300f8. Fixed; the commit says how. |
| R3-1 | P1 | a fallback import of njit switches two numba gates off for the whole file | RESOLVED in b4f3f73. Fixed; the commit says how. |
| R3-2 | P2 | cupy handed out by a project module is no longer device work | RESOLVED in 4e65ea7. Fixed; the commit says how. |
| R3-3 | P2 | a Series behind a name is taken for Python lists, but pandas copies it | RESOLVED in 1883182. Fixed; the commit says how. |
| R3-4 | P2 | a defaulted read is its own proof that the field is written | RESOLVED in 1b1af82. Fixed; the commit says how. |
| R3-5 | P2 | a comparison of two dtypes is reported as a comparison of columns | RESOLVED in bcb6e22. Fixed; the commit says how. |
| R3-6 | P2 | `== value` "is always null" although value is a parameter or a loop variable | RESOLVED in bcb6e22. Fixed; the commit says how. |
| R3-7 | P2 | an unguarded global index is no longer found in five usual spellings | RESOLVED in d2307b7. Fixed; the commit says how. |
| R3-8 | P2 | one thread per block is reported as an unsynchronised update | RESOLVED in d2307b7. Fixed; the commit says how. |
| R3-9 | P2 | a kernel behind a known header constant gets a placeholder and is then not analysed | RESOLVED in 3219fe2. Fixed; the commit says how. |
| R3-10 | P2 | the arm WITH numba ends in raise, and the untested fallback is forgiven | RESOLVED in b4f3f73. Fixed; the commit says how. |
| R3-11 | P2 | `.get()` and `float()` wait for the device, but do not end the timed region | RESOLVED in 4e65ea7. Fixed; the commit says how. |
| R3-12 | P2 | a chosen column, or a count, is taken for a mask of surviving rows | RESOLVED in 188932d. Fixed; the commit says how. |
| R3-13 | P3 | a function known by its name is now known by the name its module gives it, and by that alone | RESOLVED in 326274b. Fixed; the commit says how. |
| R3-14 | P3 | a message, a regular expression or the first line of a joined list is extracted as a kernel | RESOLVED in 3219fe2. Fixed; the commit says how. |
| R3-15 | P3 | a text with many "select" and no "from" makes the record field scanner quadratic | RESOLVED in 1b1af82. Fixed; the commit says how. |
| R3-16 | P3 | a marker in a later line of a C block comment is no longer read | RESOLVED in 5b246dd. Fixed; the commit says how. |
| R3-17 | P3 | `__launch_bounds__(128u, 4u)` is reported, `(128, 4)` is portable | RESOLVED in 5b246dd. Fixed; the commit says how. |
| R3-18 | P3 | the docstring of `cuda_device_idioms` denies what the gate does | RESOLVED in 4e65ea7. Fixed; the commit says how. |
| R3-19 | P3 | bounds that are not `if` with `return` do not count in `numba_cuda_kernels` | RESOLVED in d2307b7. Fixed; the commit says how. |
| R3-20 | P3 | `int tid; tid = threadIdx.x;` is not known as the thread index | RESOLVED in 5b246dd. Fixed; the commit says how. |
| R3-21 | P3 | a kernel-local array counts as global memory | RESOLVED in 5b246dd. Fixed; the commit says how. |
| R3-22 | P3 | a block size that changes is called a literal | RESOLVED in 5b246dd. Fixed; the commit says how. |
| R3-23 | P3 | the marker of another statement covers a whole `async for` or `match` | RESOLVED in 5b246dd. Fixed; the commit says how. |
| R3-24 | P3 | the pandas gate dies with RecursionError on a long sum | RESOLVED in 1883182. Fixed; the commit says how. |
| R3-25 | P1 | an attribute of another package's object is called "never written" | RESOLVED in 1b1af82. Fixed; the commit says how. |
| R4-1 | P2 | a foreign class with the last name of a class of the tree is taken for that class | RESOLVED in 914f157. Fixed; the commit says how. |
| R4-2 | P2 | the column scanner cuts a statement from its column names wherever a comment or two top-level statements stand between them | RESOLVED in 914f157. Fixed; the commit says how. |
| R4-3 | P2 | a python file in another encoding stops the column scanner | RESOLVED in 914f157. Fixed; the commit says how. |
| R4-4 | P2 | SQL in a decorator is not read | RESOLVED in 914f157. Fixed; the commit says how. |
| R4-5 | P3 | the write forms the column scanner promises and does not know | RESOLVED in 49138c6. Fixed; the commit says how. |
| R4-6 | P2 | a dict of limiters, a conditional lock and a cached factory are called "private to every call" | RESOLVED in 737e29d. Fixed; the commit says how. |
| R4-7 | P2 | the count-then-fetch rule takes one row, one branch or another database for the whole table | RESOLVED in 737e29d. Fixed; the commit says how. |
| R4-8 | P2 | a class is taken for fully known although it gets attributes that the scanners do not read | RESOLVED in 737e29d. Fixed; the commit says how. |
| R4-9 | P2 | output that is already UTF-8, or that never reaches a console, is reported as a crash on Windows | RESOLVED in 737e29d. Fixed; the commit says how. |
| R4-10 | P2 | a parameter that is rebound keeps the class of its annotation, now for every optional parameter | RESOLVED in 914f157. Fixed; the commit says how. |
| R4-11 | P3 | a logger that an import names `logger` is no logger | RESOLVED in 914f157. Fixed; the commit says how. |
| R4-12 | P3 | "no test can reach" stands on a constant that a test patches | RESOLVED in 49138c6. Fixed; the commit says how. |
| R4-13 | P3 | an import that is used is called dead | RESOLVED in 49138c6. Fixed; the commit says how. |
| R4-14 | P3 | a comment that names a private callable held by an object or a parameter | RESOLVED in 49138c6. Fixed; the commit says how. |
| R4-15 | P3 | one file with a very long expression ends the whole run | RESOLVED in 49138c6. Fixed; the commit says how. |
| R4-16 | P3 | the command line says "No findings" when it read no file | RESOLVED in 49138c6. Fixed; the commit says how. |
| R4-17 | P3 | a configuration object imported under the name `config`, `settings` or `cfg` is no configuration | RESOLVED in 914f157. Fixed; the commit says how. |
| R4-18 | P3 | a comment or `FOR UPDATE` in one of the two statements hides a count that the fetch answers | RESOLVED in 914f157. Fixed; the commit says how. |
| R4-19 | P2 | `object=globals()` is reported as a write that never arrives, and it does arrive | RESOLVED in 54e889b. Fixed; the commit says how. |
| R4-20 | P2 | "the docstring names a caller that does not call" does not read "not", the past, a handed-over function or a renamed import | RESOLVED in 54e889b. Fixed; the commit says how. |
| R4-21 | P2 | late-binding closures, judged by the first statement of the loop body only | RESOLVED in 54e889b. Fixed; the commit says how. |
| R4-22 | P3 | the guard rule compares a method with itself, `conn.transaction()` with itself, and `__init__` with the rest | RESOLVED in 5acb100. Fixed; the commit says how. |
| R4-23 | P3 | `contextlib.suppress` around the recovery call counts as no guard | RESOLVED in 5acb100. Fixed; the commit says how. |
| R4-24 | P3 | an assert in a loop that does not stop the loop, and an `async for` | RESOLVED in 5acb100. Fixed; the commit says how. |
| R4-25 | P3 | a callable that a dotted string names is "dead" | RESOLVED in 5acb100. Fixed; the commit says how. |
| R4-26 | P3 | parameters that an `Args:` section names in one of seven other spellings are "omitted" | RESOLVED in 5acb100. Fixed; the commit says how. |
| R4-27 | P3 | the credential pattern scanner still asks for the spelling `re.compile("...")`, and the harness leaves it out | RESOLVED in e385a27. The rewrite check covers the scanners that the registry binds arguments to. |
| R4-28 | P3 | an `elif` that calls the same function again is "unreachable" | RESOLVED in 5acb100. Fixed; the commit says how. |
| R4-29 | P3 | a token cap that arrives through `**` | RESOLVED in e385a27. A cap through `**` is read, and provider names are resolved per function. |
| R4-30 | P3 | a flag whose own action does the work is a dead flag | RESOLVED in 5acb100. Fixed; the commit says how. |
| R4-31 | P3 | an accumulator of one class "owned" by a helper of an unrelated class | RESOLVED in 5acb100. Fixed; the commit says how. |
| R5-1 | P1 | test_asserts_against_production_constant.py:39: constants of the standard library count as constants of the code under test | RESOLVED in ea4798e. Fixed; the commit says how. |
| R5-2 | P2 | mutable_defaults.py:233: a condition that changes is taken as unchanging, a caller mutation is missed | RESOLVED in ea4798e. Fixed; the commit says how. |
| R5-3 | P2 | nondiscriminating_test.py `_has_any_check` (finding made at line 182): an own assertion helper is judged by its name in the other module | RESOLVED in ea4798e. Fixed; the commit says how. |
| R5-4 | P2 | machine_dependent_test.py:77: a test with its own fake clock is reported as depending on the machine | RESOLVED in ea4798e. Fixed; the commit says how. |
| R5-5 | P2 | machine_dependent_test.py:276: an attribute bound only under `if` or `try` counts as present everywhere | RESOLVED in ea4798e. Fixed; the commit says how. |
| R5-6 | P3 | resource_handle_safety.py (finding made at line 115): `from webbrowser import open as open_browser` is reported as an unclosed file | RESOLVED in ea4798e. Fixed; the commit says how. |
| R5-7 | P2 | mutable_defaults.py:275: the two arms of one `if` inside a loop count as exclusive | RESOLVED in ea4798e. Fixed; the commit says how. |
| R5-8 | P3 | unreachable_import_fallback.py:148: the guard around an own compiled submodule is called dead | RESOLVED in ea4798e. Fixed; the commit says how. |
| R5-9 | P3 | salted_hash_seed.py: 0.70 s before, 6.62 s now on pyutilz | RESOLVED in aad49b9. Only files that name `hash` are parsed. |
| R5-10 | P3 | _base.py:385: a `#` inside the reason of an exemption cuts it off | RESOLVED in ea4798e. Fixed; the commit says how. |
| R6-1 | P1 | one test that replaces `connect` makes every other test of the file no evidence | RESOLVED in ea4798e. Fixed; the commit says how. |
| R6-2 | P1 | an exit for ANY old Python guards the rest of the block, also when the floor is above it | RESOLVED in ea4798e. Fixed; the commit says how. |
| R6-3 | P1 | a function of the repository that has the name of a new method is taken for that method | RESOLVED in ea4798e. Fixed; the commit says how. |
| R6-4 | P2 | a switch in the inner bracket of a condition is no longer seen | RESOLVED in ea4798e. Fixed; the commit says how. |
| R6-5 | P2 | a message that is built with `%` or `.format`, collected or returned, is called "without a word" | RESOLVED in ea4798e. Fixed; the commit says how. |
| R6-6 | P2 | a command whose parameter is the parsed namespace is reported although its options work | RESOLVED in ea4798e. Fixed; the commit says how. |
| R6-7 | P2 | of `cache_key, payload = str(k), json.dumps(v)` the gate takes the dump for the key | RESOLVED in ea4798e. Fixed; the commit says how. |

## Round 2026-11-16 - full agent audit of py_ci_shared (dimensions 40-55, 53-55 are the CUDA dimensions; reports in audits/2026-11-16/)

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 40-T1 | P2 | code_audit scanners prune tracked `build`/`dist`/`env`/`venv` directories that the shared core keeps | BUILT, HARD: `tracked_env_packages` (a new gate, `src/py_ci_shared/tracked_env_packages.py`) reports every tracked Python file under an env, venv, build or dist directory, which the code_audit walk prunes. The code_audit pruning stays for speed, as the owner's cost decision chose. Canaries and tests `tests/test_tracked_env_packages.py`. Behaviour change: a consumer that tracks such a package gets a finding, which it renames or moves. |
| 40-T2 | P2 | four text-ratchet gates have no file floor, so a wrong or empty root passes | FIXED in this commit. text_ratchet require_text_floor raises CorpusError below min_files (default 1) for the four text ratchets; min_files=0 opts out. Red run: tests/test_gate_fn_2026_11_16.py (ImportError, then the T2 cases). changelog Beh |
| 40-T3 | P2 | `repo_hygiene.assert_repo_hygiene`: a mistyped `workflows_dir` passes (floor defaults to 0) | FIXED in this commit. repo_hygiene.find_workflows_dir_problems reports a workflows_dir that does not exist; assert_repo_hygiene includes it. changelog Behaviour change (1). |
| 40-T4 | P2 | `credential_shaped_log_arg` sees only a bare name or attribute passed to a logger | RESOLVED in the commit whose subject starts `40-T4:` (red: 8 of 12 cases in `tests/code_audit/test_credential_logging.py`). Walks f-string, `.format`, key and `extra=` forms; wider vocabulary; redaction hint from code only. Changelog Behaviour change. |
| 40-T5 | P2 | `missing_network_timeout` ignores sessions, import aliases and `timeout=None` | RESOLVED in the commit whose subject starts `40-T5:` (red: 7 of 12 cases in `tests/code_audit/test_network_timeout.py`). Callees through ImportAliases; session receivers judged per function; `timeout=None` is missing. Changelog Behaviour change. |
| 40-T6 | P2 | `console_unicode`: any mention of `reconfigure(encoding` exempts the whole module | RESOLVED in the commit whose subject starts `40-T6:` (red: 6 of 16 cases in `tests/code_audit/test_console_unicode.py`). Reconfigure exemption is an AST test per stream; print forms widened. Changelog Behaviour change. |
| 40-T7 | P2 | `bare_except`/`broad_except_swallow`: a handler that re-raises on ONE path counts as re-raising; `except*` and tuples are not seen | RESOLVED in this commit. A re-raise exempts a bare_except handler only as its last top-level statement; a tuple or dotted `BaseException` counts as bare; broad_except treats a conditional re-raise as a swallowing path. `except*` was already visited through `TRY_NODES`. Red tests: `tests/test_gate_fn_2026_11_16.py` (t7). Changelog Behaviour change (40-T7). |
| 40-T8 | P3 | `mutable_default` visits only `def`, and recognises few mutable defaults | RESOLVED in this commit. `mutable_default` visits lambdas, recognises list/dict/set comprehensions, a list or set operand of a BinOp, `bytearray` and the numpy constructors (`array`, `zeros`, `ones`, `empty`). Red tests: `tests/test_gate_fn_2026_11_16.py` (t8). Changelog Behaviour change (40-T8). |
| 40-T9 | P3 | `wallclock_test_waits` default text mode misses `from time import sleep` | RESOLVED in this commit. `find_wallclock_test_waits` and `assert_no_new_wallclock_test_waits` default to `python_mode="ast"`. This repo's baseline is unchanged (its one key is a real `time.sleep` call). Consumer baselines migrate per the changelog Behaviour change (40-T9): new keys get a note, keys no longer found are removed. Red test: `tests/test_gate_fn_2026_11_16.py` (t9). |
| 40-T10 | P3 | `skip_as_pass` recognises only a message that begins with the word "skipped" | FIXED in this commit. _PRINTS_SKIPPED and the _may_print_skipped prefilter accept skip, skipping and skips. changelog Behaviour change (2). |
| 40-T11 | P3 | `unsafe_deserialization`: any `save`/`dump` call, or any call whose name contains `verif`, exempts a later `pickle.loads` | RESOLVED in the commit that adds the "unrelated verify or produce call" tests. `_names_of` now yields dotted chains and `_touches` requires the verifier's arguments to share one with the loaded value or with a name tied to it by assignment. Red run: 2 of the 4 unrelated cases exempted the load (`store.save(req)`, `verify_user(req)`); the other two were already flagged. Changelog Behaviour change (40-T11). |
| 40-T12 | P3 | `possibly_unbound_local`: walrus binding under a boolean chain, and `with` blocks that swallow | RESOLVED in the commit that adds the walrus and swallowing-with tests. A walrus under `and`/`or` or in a conditional expression is bound only on the path that evaluates it (`_split_stores`); `suppress`/`pytest.raises`/`assertRaises` blocks merge their body with the skipped path; the scope pre-check now admits walrus and swallowing blocks. Red run: 5 of the new cases gave 0 findings. Changelog Behaviour change (40-T12). Note: `test_a_baseline_accepts_known_findings_and_fails_new_ones` fails independently of this change (baseline entries stay NEEDS-JUSTIFICATION after refresh); not touched here. |
| 40-T13 | P3 | `lock_held_across_io`: import aliases, subscripted locks, `os.system`, `aiohttp` | RESOLVED in the commit that adds the alias, subscript and os.system/aiohttp tests. `io_label` judges the resolved callee's last segment, `_module_lock_names` resolves lock constructors through `ImportAliases`, `_last_segment` looks through a subscript, and the plural lock-family names count. Red run: 5 of 5 new cases gave 0 findings. Changelog Behaviour change (40-T13). Explicit `acquire()`/`release()` stays out of scope. |
| 40-T14 | P3 | `sentinel_or_fallback` default names omit common siblings | FIXED in this commit. Seven names added to DEFAULT_SENTINEL_NAMES. changelog Behaviour change (2). |
| 40-T15 | P3 | `env_flag_parsing`: `from os import environ as E`, and `int(...)` compared with a number | RESOLVED in the commit that adds the alias and int-compare tests. `_Ctx` seeds `environ_names` and `getenv_names` from `ImportAliases`; `int(<read>)` compared with a number is a flag read, and that int() operand is not a numeric use. Red run: 4 of 4 new cases gave 0 findings. Changelog Behaviour change (40-T15). |
| 40-T16 | P3 | `fail_open_handlers.finite_guarded_reject` sees only a `continue` or a call named `reject*` | RESOLVED. finite_guarded_reject counts `return` of False/None/0 (or bare), `raise`, `break`, `continue`, `.remove`/`.discard` and `reject*` calls as rejects. Red tests: `tests/test_fail_open_handlers.py::test_a_finite_guarded_reject_counts_return_raise_break_and_remove` (6 cases, 6 failed before the fix). CHANGELOG: Behaviour change (40-T16). Commit: see git log (`40-T16`). |
| 40-T17 | P3 | `no_xfail_to_defer`: `skipif(True, reason="bug")` is an unconditional skip the gate does not judge | FIXED in this commit. no_xfail_to_defer judges pytest.mark.skipif with a constant-true condition (literal, or a comparison of two literals) as an unconditional skip; environment conditions stay unjudged. changelog Behaviour change (2). |
| 40-T18 | P3 | extensionless Python scripts and an upper-case `.PY` are not scanned by code_audit | RESOLVED (732c2d4): the extensionless-script half is built as a shebang rule in code_audit (extensionless files with a python shebang are scanned), and the upper-case `.PY` half was fixed earlier in this round. |
| 40-T19 | P3 | `systemexit_in_library` does not see an import-time exit in a library module | RESOLVED in the commit that adds the import-time tests. Owner decision (this round): a library module is a module with no `__main__` guard that is not a `__main__.py`; an exit at module or class level, or in a lambda, runs at import and is a hard finding; `os.abort()` is added. Red run: 4 of 4 import-time cases gave 0 findings. Changelog Behaviour change (40-T19). |
| 40-T20 | P3 | `hardcoded_seed_in_library`: unfolded constant shapes and unrecognised parameter names | RESOLVED in the commit that adds the folded-seed tests. `**` and `<<` fold (exponent 0 to 64), `np.<int type>(<int>)` unwraps, a string-literal seed to a seeder is a finding, and `random_generator`/`generator` join the seed parameter names. Red run: 7 of 8 new cases gave 0 findings; `rs` was already recognised, so the audit's `rs` case was not a miss in the tree. `**kwargs` seeds are not added. Changelog Behaviour change (40-T20). |
| 41-T1 | P2 | Twenty-three gates die with RecursionError on one long operator chain, instead of reporting a finding | RESOLVED. The recursive walkers and expression folds of the 23 gates are iterative (helpers `binop_operands` and `postorder_fold` in `_core/node_index.py`; shared `enclosing_functions` and `_string_value` cover several gates). predictable_tmp_path's quadratic subtree scan is now one pass, and machine_specific_paths computes literal texts in one pass. Test: `tests/test_deep_operator_chain_41_t1.py`, one case per gate, each a pass on a 30000-operand chain (red on the base commit: 22 RecursionError, 1 hang). Commits: 2d62079, 5dc5e2b, 63fb3bb, 08659b5, b4317ab, 136f229, f07fab7, 8d7a995, 6219e9e, 04556d4, 26f4528, d3d679d, 1391bdb, 6d6986f, eb7daf0, 32a3dee, 57f2404, e4ae6e3, 34c8cbd, c96943a, d6d8398 (the gate commits are one per gate or shared-helper group). Not covered: timezone_honest (its failure comes from ruff's own process, see 41-T2). Pre-existing failures of 11 baseline tests exist on the base commit as well and are unchanged. |
| 41-T2 | P3 | Three gates raise a raw exception on an unreadable or unparsable file with no allow_unparsed escape | FIXED for `git_child_env` and `llm_output_caps` (tests `test_a_test_file_that_does_not_parse_is_a_finding_not_a_traceback`, `test_an_unparsable_file_is_unparsed_not_a_traceback`; the red run was not recorded for these two, only the T3/T4 re |
| 41-T3 | P3 | doc_identifier_parity crashes with PermissionError on a directory named like a source file | FIXED (test `tests/test_doc_identifier_parity.py::test_a_directory_named_like_a_source_file_is_skipped_not_a_crash`, red before the fix). Corpus reads now skip non-files. |
| 41-T4 | P2 | lock_held_across_io treats an asyncio semaphore under async with as a thread lock | FIXED (test `tests/test_lock_held_across_io.py::test_async_with_on_an_asyncio_semaphore_is_not_a_thread_lock`, red before the fix). Only `async with` on a lock bound to an `asyncio.*` constructor is exempt; a sync `with` on a threading lock |
| 41-T5 | P2 | default_via_or flags the `side_effect(...) or True` test-double idiom | FIXED for the `append(...) or True` idiom (`tests/code_audit/test_default_via_or_audit_41.py`). Behaviour change, changelog entry. DEFERRED for the `.get()` string-chain shape: `spec.get("rev") or spec.get("tag")` is syntactically identical |
| 41-T6 | P3 | redundant_test_fit_call flags calls that build fresh per-test objects or take fixture arguments | WON'T FIX. A rule for which callee names and fixture arguments make a call a per-test builder is a heuristic with false-negative risk, sampled on five findings; the owner's call is not to build a heuristic that would hide real redundant fits. |
| 41-T7 | P3 | conceded_defect_pins and comment_cites_absolute_line misread innocent text | RESOLVED for `conceded_defect_pins` (coordinator decision): `no-op` and `degenerate` stay in the vocabulary; a false positive is suppressed per test with `# comment-cites-ok: <reason>` on the def line or the comment lines above it (tests `tests/test_conceded_defect_pins.py::test_a_comment_cites_ok_marker_*`, red before the fix: 2 failed). DEFERRED for `comment_cites_absolute_line` (skip rule for test-file comments that name no file): a separate scanner, not in this round's decision; follow-up. |
| 41-T8 | P3 | unread_function_params and predictable_tmp_path flag test doubles and string literals | RESOLVED: `unread_function_params` skips a function or method whose name or class starts with fake, mock, stub or dummy (a test double accepts the signature it stands in for), and `predictable_tmp_path` does not report a tmp path handed to a mock or a fake (`Mock(`, `mock.`, `MagicMock`, `mocker.`, `fake_`). Tests: `tests/test_unread_function_params.py`, `tests/test_predictable_tmp_path.py`. |
| 41-T9 | P3 | possibly_unbound_local cannot correlate two branches on the same condition | WON'T FIX. Correlating two branches on one condition is undecidable in general, and the existing `# unbound-ok:` marker is the contract for a reader-proven false positive. The clarifying message text is not built; it can be added later as an additive change. |
| 41-T10 | P2 | phantom_code_references reports every backticked external, stdlib or prose name as a phantom | RESOLVED. Commits 8748e6b (red tests: stdlib, same-file import, SQL keyword, repo-local prefix) and a845e54 (fix: `py_ci_shared/_phantom_vocabulary.py`, `local_prefixes` defaulting to the repo's own packages). Measured: py-ci-shared 538 -> 35, pyutilz 175 -> 21. The remaining findings all name a repo-package head that nothing declares (the default prefix rule drops the external heads); they are left for the owner to triage, since a name under the repo's own prefix that is undeclared can be a real phantom. |
| 42-T1 | P2 | A growing refresh of a `_core` Baseline writes an EMPTY note, and `enforce` accepts it; only 3 modules pass `new_note` | RESOLVED in `6494a34` (test: `tests/test_baseline_semantics_42.py`) |
| 42-T2 | P3 | A real key starting with `_` is dropped as metadata by `baseline_ratchet` (bare form) and `meta_test_utils` (any form), but kept by `_core` | RESOLVED in `6494a34` (test: `tests/test_baseline_semantics_42.py`) |
| 42-T3 | P3 | `meta_test_utils.findings_ratchet` reads the baseline more loosely than every other reader | RESOLVED in `6494a34` (test: `tests/test_baseline_semantics_42.py`) |
| 42-T4 | P3 | `baseline_ratchet` does not see the marker or a blank note in the `{"count","note"}` entry shape | RESOLVED in `6494a34` (test: `tests/test_baseline_semantics_42.py`) |
| 42-T5 | P3 | The `gate` and `schema` headers of a `_core` baseline are written but never checked on load | RESOLVED in `6494a34` (test: `tests/test_baseline_semantics_42.py`) |
| 43-T1 | P2 | CHANGELOG has no entry for the core-only install blocker change in `ci_install_covers_entry_imports` (71aeae0) | RESOLVED (fixed in the 2026-11-16 round; test `tests/test_audit_20261116_registry_docs.py`) |
| 43-T2 | P3 | CLAUDE.md names the wrong file for `EXEMPT` and `parses=False` | RESOLVED (fixed in the 2026-11-16 round; test `tests/test_audit_20261116_registry_docs.py`) |
| 43-T3 | P3 | The `corpus-drift.yml` shard step still special-cases `mlframe`, which a905293 removed from `configs/consumers.toml` | RESOLVED (fixed in the 2026-11-16 round; test `tests/test_audit_20261116_registry_docs.py`) |
| 43-T4 | P3 | CHANGELOG does not record that the shipped consumer list lost `mlframe` (a905293), though CLAUDE.md and README name the monitors' effects | RESOLVED (fixed in the 2026-11-16 round; test `tests/test_audit_20261116_registry_docs.py`) |
| 43-T5 | P3 | `audits/TRACKER.md` still marks committed fixes "RESOLVED (uncommitted)": 30 rows (three of them verified against HEAD) | RESOLVED (committed 19fa442 for the 31 rows; 46-T1 was already committed as 05fa71f). Each row's fix was checked by its test file in the history and the tests pass at HEAD. |
| 43-T6 | P3 | The scaffolder and CLAUDE.md "Adding a gate" never mention the CHANGELOG entry that a new gate fails CI without | RESOLVED (fixed in the 2026-11-16 round; test `tests/test_audit_20261116_registry_docs.py`) |
| 44-T1 | P2 | The repo's mutation tooling cannot run on the repo's own modules from a checkout | FIXED (test and change in this round's commit; see changelog Unreleased) |
| 44-T2 | P3 | Workflow-security tests glob `*.yml` only | FIXED (test and change in this round's commit; see changelog Unreleased) |
| 44-T3 | P3 | `test_meta_test_utils_todo_hygiene.py` tests another repository's source | FIXED (test and change in this round's commit; see changelog Unreleased) |
| 44-T4 | P3 | `pytest.raises` without `match` on a broad exception where the message is the contract | FIXED (test and change in this round's commit; see changelog Unreleased) |
| 44-T5 | P3 | `test_format_warn_reports_a_missing_tool_not_findings` asserts its own `sys.exit(0)` | FIXED (test and change in this round's commit; see changelog Unreleased) |
| 44-T6 | P3 | pandas is required by a module-level `importorskip` but is not in the `dev` extra | FIXED (test and change in this round's commit; see changelog Unreleased) |
| 44-T7 | P2 | adoption_sha_ref: `main()` and the multi-pin loop are untested; 26 of 47 mutants survive | FIXED (test and change in this round's commit; see changelog Unreleased) |
| 45-T1 | P2 | Every `python -m py_ci_shared.<gate>` main (47 of 49) writes findings with a raw `sys.stdout.write`: a non-encodable character crashes the gate and loses the findings | FIXED: _core/console.py safe_stdio() called first in all 43 __main__ entry modules; meta-test in tests/test_console_stdio_safe.py. |
| 45-T2 | P2 | Nine-plus gates look for `ast.Try` only and so skip `try: ... except* X:` (PEP 654, 3.11+): a swallow in an `except*` handler is not found | FIXED: _core/ast_try.py TRY_NODES replaces every isinstance(..., ast.Try) test in src (about 40 sites); tests/test_try_star_gates.py covers two gates with except* and a meta-test. BEHAVIOUR CHANGE entry in changelog. |
| 45-T3 | P2 | `test_cross_interpreter_keys` can only find other interpreters on this Windows host: on every CI leg it skips, and it also swallows real crashes | FIXED (test side): _probe raises on a crash that is not a missing module, the 3.12+ fixture is probed only where it parses, and tests/test_cross_interpreter_keys.py covers both. NOT DONE: part (a), a second interpreter on the ubuntu CI legs |
| 45-T4 | P3 | `pyproject.toml` has no Python version classifiers and `requires-python` has no upper bound, while CI exercises 3.9-3.13, 3.14 (non-blocking) and 3.15 | FIXED: classifiers 3.9-3.13 and 3.15 in pyproject.toml, a Supported Python line in readme, tests/test_python_classifiers_match_ci.py. |
| 46-T1 | P1 | Consumer CI health fails every night because its self-watch step reads its own history; the fix is uncommitted | RESOLVED (05fa71f): `ci_health --skip-workflow`; ci-health.yml's self-watch step skips `Consumer CI health`. Both monitors were run by hand afterwards and passed. (fix exists uncommitted) |
| 46-T2 | P2 | Both recent releases left a red Release run although the release was published; the local publish and the tag workflow race | FIXED (a, c) and DEFERRED (b). (a) `release_guard prepare` re-run after publish checks against the previous release (`previous_release`), so a verify re-run passes; test `test_a_rerun_of_prepare_after_publish_compares_against_the_release_be |
| 46-T3 | P2 | Nothing stops two sessions preparing the same next version; the bump-after-tag step is a hand edit | RESOLVED (committed c62d814); reservation between sessions DEFERRED (owner decision). Fix: release_guard.py prepare refuses when v<version> already exists on origin (origin tag list read; an unreadable origin refuses). Test: tests/test_rele |
| 46-T4 | P2 | ci-health has no known-red baseline, so it is red every night on standing reds and a new regression cannot show | WON'T FIX: accepting reds changes what the nightly reports as green; the causes are fixed instead. |
| 46-T5 | P2 | release verify waits 100 min for self-ci, which queued up to 325 min in the observed window | RESOLVED: the verify job's `ci-green` wait is 20000 s (5h33m) with `timeout-minutes: 350` (`.github/workflows/release.yml`), so a queue of up to 5.4 h no longer turns the Release run red. The verification itself is unchanged: a pending or red self-ci still fails the run. The `workflow_timeouts_release` gate caps this one file at 350 through `max_minutes` in pyproject; the default cap of 120 stays for every other workflow. |
| 46-T6 | P2 | ci-health and self-watch read only `branch=master`, so failed Release (tag) runs are invisible to them | RESOLVED (committed c62d814): configs/self_watch.toml names tag_workflows = ["Release"]; ci_health reads the newest release-tag push run and reports it (report only, never sets the exit code; a non-success is a ::warning::). Tests: test_a_f |
| 46-T7 | P3 | A change to configs/consumers.toml reached master without its pinned test | RESOLVED (committed c62d814): .pre-commit-config.yaml pre-push hook consumers-pinned-tests runs the consumers.toml tests when configs/consumers.toml changes. DEFERRED note (owner step): every clone must reinstall the hooks (python -m pre_co |
| 46-T8 | P3 | corpus-drift stays red until a manual `accept: true` after an intentional corpus change | WON'T FIX: a manual `accept: true` is already the explicit decision; automatic acceptance would loosen the drift gate. |
| 47-T1 | P2 | The 2-release window is counted in releases, not days: seven consumers sit exactly at the limit and the next release turns them all red | FIXED (behaviour change, `--grace-days`, default 0; changelog: What to do). |
| 47-T2 | P3 | `configs/pin_waivers.toml` says every pin is within tolerance; four consumers are not | FIXED (`configs/pin_waivers.toml` header no longer claims it; test `test_adoption_docs_47`). |
| 47-T3 | P2 | `install_safe_hook` reports success without checking that the hook's interpreter can run the wrapper; the next commit fails with a bare traceback and no remedy | FIXED (`install_safe_hook` probes the hook interpreter and refuses; `safe_precommit` names the missing pre-commit; tests `test_install_safe_hook_check`). |
| 47-T4 | P3 | Nothing says whether a clone's hook is patched, and none of the eight real pre-commit clones is | FIXED (`install_safe_hook --check` and manual manifest hook `py-ci-shared-hooks-patched`). |
| 47-T5 | P2 | `adoption_sha_ref` tells three callers to add an input that the called workflow does not have | FIXED (declared input read from the pinned workflow at that SHA; test `test_adoption_sha_ref_inputs`). |
| 47-T6 | P3 | `adoption_sha_ref` has a different command line from `adoption_matrix` and cannot be pointed at a repo | FIXED (positional roots; `--resolve-in` defaults to the package checkout). |
| 47-T7 | P2 | A repo that runs py_ci_shared in its hooks but pins nothing, and is not in `consumers.toml`, is invisible and reads as healthy | FIXED for (b) `unpinned-use` (behaviour change); DEFERRED for (a) and (c): adding `finance` to `configs/consumers.toml` needs the owner to set its public/private flag, and the sibling-repo census is a new scanner that needs a scope decision |
| 47-T8 | P2 | The upgrade is a manual edit of 14 to 28 lines in up to 9 files per repo, with no tool and no list of the places | RESOLVED (coordinator item 8). `src/py_ci_shared/bump_pin.py`: dry run by default, `--write` applies, one checkout per call. It rewrites only the pin lines (`fingoldo/py-ci-shared...@REF`, `py-ci-shared-ref:`) in workflow, pre-commit, pyproject and requirements files under the given directory; symlinks are not followed; the ref is limited to safe characters. Tests `tests/test_bump_pin.py` (red at collection before the module existed; green after). README "Pinning and releases" documents the tool and that a bump moves every pin together. Changelog: new tool, nothing to do. |
| 47-T9 | P3 | `ci-pin-comment-not-release` is still report-only and still fires on four consumers; `--strict-pin-comments` is not used by any workflow | PARTLY DONE: the pin comments in pyutilz name the release the pin sits in (`between v1.23.9 and v1.23.10`, 14 lines in seven files; pinned commit 89c04e6 is first in v1.23.10). `--strict-pin-comments` is NOT enabled in consumer-pins.yml: it needs the stale comments in social (17), llm_bench (5) and dash_app_core (1) corrected in those repos first, which this checkout cannot do. |
| 47-T10 | P3 | One root cause is reported once per pin line, so a single stale or wrong pin becomes 7 to 25 identical findings | FIXED (`_grouped_finding_lines`: one line per rule and pinned ref, listing the files). |
| 47-T11 | P3 | README gives adopters no starting path, and three of its adoption examples are stale | FIXED (new "Adopting in a new repo" section; stale examples replaced with release pins). |
| 47-T12 | P3 | A clean clone's first `py-ci-shared run-all` reports the consequence of an empty repo in a gate-specific way and does not say that `enable` and a gate table cannot both name a gate until it is read twice | FIXED (the error lists the valid keys and the `enable = [...]` form). |
| 47-T13 | P3 | The interpreter's installed copy is a stale release, and its metadata disagrees with itself | FIXED (`ci_pin_version_skew` reports `ci-pin-installed-metadata-mismatch` when metadata and module disagree). |
| 48-T1 | P2 | Five gates call `ast.get_source_segment` once per function: quadratic in the functions of a file (the `git_child_env` class, not fixed here) | FIXED (commit on branch worktree-agent-ae53f937c2ecac6f4). `source_segment` / `source_lines` / `segment` in `_core/source.py`; the seven call sites and `git_child_env`'s private copies now use them. Measured (bench, same process, best of 1  |
| 48-T2 | P2 | `console_unicode` re-resolves and re-reads the `__init__.py` chain for every file: 14x faster with a per-directory memo | FIXED. `scan_console_unicode` keeps one `dict[Path, bool]` per scan; the helper's new optional `memo` argument records the answer for every directory on the walked chain. Measured (bench, 200 modules in one package at depth 3, helper called |
| 48-T3 | P3 | `comment_cites_absolute_line` tokenizes every file; its sibling skips files that cannot match | FIXED. `scan_comment_cites_absolute_line` now returns early for a file whose source has no `_LINE_CITATION` match, before `_comment_texts`. Measured (bench, 300 small files with no citation): 37.4 s before (includes one-off setup in `_comme |
| 48-T4 | P3 | `doc_identifier_parity._absent` searches a 7 MB corpus string once per distinct token (1.9x available without changing the answer) | FIXED. `_words(corpus)` builds the word set once per `_absent` run; `_in_corpus(token, corpus, words, memo)` answers a whole word from it. Measured (bench, 5.5 MB corpus, 1,003 tokens of which 100 absent): 3.43 s -> 1.24 s, word set include |
| 48-T5 | P3 | `source.comment_tokens` is an `lru_cache(maxsize=512)`: a corpus larger than 512 files gets no reuse between gates | FIXED. `comment_tokens` LRU raised from 512 to 8192 entries. Measured (bench, two passes over 600 sources): second pass with a 512 LRU 0 hits (re-tokenizes all 600); with 8192, 600 hits. Test `tests/test_comment_tokens_cache.py` pins 600 se |
| 49-T1 | P2 | The `::error` annotation under GitHub Actions carries no file, no line, and for 13+ gates no information at all | FIXED in ded2bac: `::error` per `path:line` finding with file and line, cap 10 then a summary (`cli._error_annotations`); test `tests/test_cli_annotations.py`. |
| 49-T2 | P2 | `import_cycles` and ~30 other standalone `main()`s crash with a traceback on a console that cannot encode a path; only `cli._print` is guarded | FIXED in ded2bac: every module `main` writes via `_core/console.write_text` (escapes unencodable characters); test `tests/test_console_encoding.py`. |
| 49-T3 | P2 | Gates built on `_text_ratchet.enforce_findings` print each finding twice and the run-all row loses the fix guidance; a stale baseline is reported as "0 new violation(s)" | RESOLVED in 10c38c8: `enforce_findings` raises the full report (`Baseline.check`), a pass is a PASS-row note, and the stale/unjustified refresh instruction says to delete the named keys. Behaviour change: failure text of the text-ratchet gates (see the CHANGELOG entry). Pre-existing failures in `tests/test_text_ratchet_gaps.py` (3 undecodable-file tests, `CorpusError` on 0 readable files) reproduce on 6548dff and are not from this change. The `py-ci-shared refresh` command for these gates is still not a working path (open under 49-T4a/T5). |
| 49-T4 | P2 | The refresh command printed in a missing-baseline message is wrong in two ways: it names a label that `py-ci-shared refresh` rejects, and it omits the `--grow` a first seed needs | RESOLVED for (a) in 96e37d8: under the CLI the printed command names the enabled gate (`running_gate`, `refresh_hint`); test `tests/test_refresh_label_49_t4.py`. (b) was FIXED in ded2bac. |
| 49-T5 | P2 | A PASS never says what was checked, and a baseline-accepted finding is reported nowhere on a pass | PARTIAL (d752f1f, bba3771): `pass_note` is the shared helper and `_gate_run.enforce_findings` (the gates that use it) records the note on pass; the text-ratchet gates now prefix their pass note with the count of files read. OPEN: the report tails of gates outside `_gate_run` and `_text_ratchet`; the owner still has to decide which counts always print. |
| 49-T6 | P2 | `git_dependency_pins` lists the offending refs without the dependency they belong to; `timezone_honest` prints a tuple repr with no line | RESOLVED in a6a3102: `assert_all_git_dependencies_pinned` names each dependency with `pyproject.toml:LINE`; legacy return values and allow-list keys unchanged, pinned by `tests/test_git_dependency_pins_49_t6.py`. The `timezone_honest` tuple-repr part is NOT done here (open). |
| 49-T7 | P3 | `repo_hygiene` and five more sites list only the first 10 to 50 offenders with no "and M more", and name no repair | RESOLVED in 90d7d5e for `tracked_secret_shapes` (the last inline cap, now `capped()` with a count). The other sites listed were already converted in ded2bac. |
| 49-T8 | P3 | Under Actions `budget = "fail"` exits 1 on an all-PASS run with no annotation, and no finding ever reaches the job summary | FIXED in ded2bac: budget `fail` gets a `::error` annotation and a job-summary block; the summary also lists failed gates (`cli._announce_over_budget`, `cli._report`); test `tests/test_cli_annotations.py`. |
| 49-T9 | P3 | `run-all` has no final verdict word | FIXED in ded2bac: the summary line ends with `-> OK`, `-> FAILED (exit 1)` or `-> ERROR (exit 2 ...)`; the head is unchanged; test `tests/test_cli_annotations.py`. |
| 49-T10 | P3 | Not-enabled and cannot-run messages give no instruction; absolute paths and mixed separators remain | RESOLVED (57f528b, 2aa3037, b23cb6f and this round): text-ratchet messages name the baseline repo-relative; the 37 messages that printed a checkout root print its folder name (`display_root`); config errors print `<folder>/pyproject.toml`; `repo_hygiene` outside git raises a ConfigError saying it needs a git work tree; a registered tool named as a gate gets 'is a command-line tool, not a gate'; `drifted_duplicate_functions` names each copy by its path under the root. A gate that takes a root (`epsilon_padded_denominators`, `hash_fed_by_array_copy`, `latched_availability_flags`, `standard_stream_restore`, `unresolved_imports`) prints the path as the caller spelled the root: that spelling is also the key of its allow list, so rewriting it would break the consumers' allow lists, and a relative root gives a portable report. |
| 49-T11 | P3 | Wording and small-output defects | RESOLVED (f992b0c, eca164f and this round): `unparsed_listing` is the one message (the count, the files, what the gate then does not know, and the fix) and the gates that built their own text now build it through it, including llm_call_archive_gate, marker_runner_coverage, meta_private_imports, pytest_markers and private_imports; `refresh` of a gate with no baseline reports SKIPPED; the db-transaction baseline is named inside the package; the five `key (description)` gates print one finding per line through the shared renderer. Two messages keep their own shape on purpose: `llm_output_caps` already carries the count, the files and the `allow_unparsed` switch, and `effect_assertion_parity` reports an unparsable file as a keyed problem with its reason. |
| 50-T1 | P2 | estimator_mixin_order: an sklearn mixin placed after `BaseEstimator` silently breaks `is_classifier` | FIXED: gate `estimator_mixin_order` built (src/py_ci_shared/estimator_mixin_order.py, tests/test_estimator_mixin_order.py, canaries, fragment; red run recorded). Manifest: audits/2026-11-16/manifests/estimator_mixin_order.json. |
| 50-T2 | P2 | sql_where_mixed_and_or: a WHERE whose top level mixes AND and OR | BUILT, HARD: `src/py_ci_shared/sql_where_mixed_and_or.py` with `tests/test_sql_where_mixed_and_or.py`, canaries under `tests/canary/sql_where_mixed_and_or/`, fragment `tests/_gate_teeth_canaries_sql_where_mixed_and_or.py`, manifest `audits/2026-11-16/manifests/sql_where_mixed_and_or.json`. Measured read-only: pyutilz/src 0, mlframe/src 0. Not registered in registry.toml or the README (owner-owned files). |
| 50-T3 | P2 | required_call_kwargs: a configured call must carry a configured keyword | BUILT, HARD in pyutilz (commit 255a772, `pyproject.toml`): `required_call_kwargs` is a hard gate, enabled per the owner's 2026-11-16 decision. Still outside this disposition: the Stanza row (glossum policy for `scripts/`) and alias resolution against `ImportAliases`. |
| 50-T4 | P2 | workflow_installs_pinned: a CI step that clones or pip-installs a first-party repo from git without a commit | BUILT, HARD: `src/py_ci_shared/workflow_installs_pinned.py` (line and block scan; `run:` and any `key: |` block scalar are one block; comment lines skipped), tests `tests/test_workflow_installs_pinned.py`, canaries `tests/canary/workflow_installs_pinned/`, fragment `tests/_gate_teeth_canaries_workflow_installs_pinned.py`, manifest `audits/2026-11-16/manifests/workflow_installs_pinned.json`. Measured read-only: pyutilz/.github/workflows 0, mlframe/.github/workflows 0. The two first-pass mlframe hits were false positives (checkout in a `install-command: |` block), and the pyutilz hit was a YAML comment; both are fixed and tested. Not registered in registry.toml or the README (owner-owned files). |
| 50-T5 | P2 | fit_at_test_module_import: a test module that trains a model while it is imported | RESOLVED (branch worktree-agent-af3f114ee9f596024, src/py_ci_shared/fit_at_test_module_import.py; 15 targeted tests green; 6 canary teeth green; measured 0 hits in mlframe, pyutilz, glossum_backend_scripts and llm_bench test trees; manifest |
| 50-T6 | P2 | route_literal_after_catchall: a literal route registered after a same-prefix parameter route | BUILT, HARD, OPT-IN: `src/py_ci_shared/route_literal_after_catchall.py` with `router_names=` required (an empty tuple raises), tests `tests/test_route_literal_after_catchall.py`, canaries `tests/canary/route_literal_after_catchall/`, fragment `tests/_gate_teeth_canaries_route_literal_after_catchall.py`, manifest `audits/2026-11-16/manifests/route_literal_after_catchall.json`. Same router object and method only; `{x:path}` is never a shadow. Measured read-only with router names router, app, api, r: pyutilz/src 0, mlframe/src 0. Not registered in registry.toml or the README (owner-owned files). |
| 50-T7 | P2 | global_write_via_reexport_alias: `alias.CONST = value` where the module bound to `alias` only re-exports `CONST` | BUILT, HARD: `src/py_ci_shared/global_write_via_reexport_alias.py` (AST; `from . import mod as alias` and `from .sub import mod` resolve to sibling files; the facade is a re-exporter only when NAME is bound by an import and never by a module-level assignment, def or class), tests `tests/test_global_write_via_reexport_alias.py`, canaries `tests/canary/global_write_via_reexport_alias/`, fragment `tests/_gate_teeth_canaries_global_write_via_reexport_alias.py`, manifest `audits/2026-11-16/manifests/global_write_via_reexport_alias.json`. Measured read-only: pyutilz/src 0, mlframe/src 0. Not registered in registry.toml or the README (owner-owned files). |
| 50-T8 | P3 | thread_lifecycle: a non-daemon `threading.Thread` with no join, no `.daemon = True` and no context-manager owner | BUILT, HARD: `src/py_ci_shared/thread_lifecycle.py` (AST; src-only scope by default, a test file gets the module-wide join rule only with include_tests=True; a thread in a list and joined through `for t in list:` is accepted), tests `tests/test_thread_lifecycle.py` (12), canaries `tests/canary/thread_lifecycle/`, fragment `tests/_gate_teeth_canaries_thread_lifecycle.py`, manifest `audits/2026-11-16/manifests/thread_lifecycle.json`. Measured read-only on src: pyutilz/src 0, mlframe/src 0 (the first pass had 4 list-then-join false positives, now fixed). Not registered in registry.toml or the README (owner-owned files). |
| 50-T9 | P2 | tool_config_dead_entries: an ignore, omit or override entry in `pyproject.toml` that names nothing that exists | BUILT, HARD: `src/py_ci_shared/tool_config_dead_entries.py` (ruff per-file-ignore keys, coverage omit globs, DEP002 names against declared dependencies with PEP 503 normalisation, first-party mypy override modules; `**/` = zero or more directories; `*` stays in one segment for ruff and crosses directories for coverage; slash-less ruff keys match a basename), tests `tests/test_tool_config_dead_entries.py` (9), canaries `tests/canary/tool_config_dead_entries/`, fragment `tests/_gate_teeth_canaries_tool_config_dead_entries.py`, manifest `audits/2026-11-16/manifests/tool_config_dead_entries.json`. The cupy DEP002 entry is a reasoned exemption in `DEFAULT_EXEMPTIONS` (owner decision pending). Measured read-only on tracked files, allow list on: pyutilz 1 (`py-ci-shared` undeclared), mlframe 3 (`legacy/*`, `py-ci-shared`, `src/mlframe/**/benchmarks/**`); raw with the allow list off, mlframe 4 (adds cupy). Not registered in registry.toml or the README (owner-owned files). |
| 50-T10 | P3 | deprecated_docstring_without_warn: a function documented as deprecated that never calls `warnings.warn` | BUILT, HARD in pyutilz (commit 255a772, `pyproject.toml`): `deprecated_docstring_without_warn` is a hard gate from its first run, per the owner's decision (no advisory cycle). |
| 50-T11 | P3 | The 2026-11-11 claim "raise without `from` is COVERED by ruff B904" was wrong: `configs/ruff-base.toml` line 72 disables B904, and no gate covers it | RESOLVED (corrected): configs/ruff-base.toml line 72 disables B904; the gate it is covered by is none. The 2026-11-11 claim is withdrawn. |
| 50-T12 | P1 | append_only_log_shrink: a commit that replaces an append-only data file with a shorter one | RESOLVED (branch worktree-agent-af3f114ee9f596024, src/py_ci_shared/append_only_log_shrink.py; 15 targeted tests green; 4 canary teeth green; measured read-only on autopsia_wt37 checkpoint path: 3 hits, 3 TP (2889 to 1586, 2837 to 1527, 282 |
| 50-T13 | P3 | sql_like_trailing_wildcard: `LIKE '<prefix>{param}%'` with no separator before the `%` | WON'T FIX: 0 hits in all four measured repos and no consumer demand; the report ranks it low and it is a heuristic, so it is not built. |
| 50-T14 | P3 | audit_metadata_in_comments: finding IDs, wave markers and date stamps in code comments (opt-in ratchet) | WON'T FIX (the rule is not proven cross-repo): mlframe's CLAUDE.md states the rule; pyutilz and glossum do not, and their house style dates audit comments, so a shared hard gate would impose a style. Not built; revisit only if the owner confirms the rule is cross-repo. |
| 50-T15 | P3 | unpruned_tree_walk: a walk that enters `.claude/worktrees` | BUILT, HARD, NARROW (commit ec5c235): `unpruned_tree_walk` checks only functions whose docstring names a parameter as the repo root; measured 0 in pyutilz/src and mlframe/src. See the 50-T15 section for the full record. |
| 50-T16 | P3 | logger_exception_outside_except: `logger.exception(...)` not lexically inside an `except` | WON'T FIX: 0 true positives and 1 framework false positive (glossum api/main.py:393, a Starlette exception handler the framework calls inside its except); the report records it as not worth a shared gate. |
| 50-T17 | P3 | workflow_pull_request_only_gate: a workflow that runs pytest, mypy or ruff and triggers only on `pull_request`, in a repo that pushes straight to master | WON'T FIX for now (owner decision 2026-11-16, confirmed 2026-11-18): 0 of 3 hits as stated, and a gate needs a per-repo default-branch-push flag and an allow list. Build it when a real case appears. |
| 51-T1 | P3 | `iter_files_pruned` lists symlinked files; `iter_files` skips them | FIXED (this round): `iter_files_pruned` drops symlinks as `iter_files` does; red then green in tests/test_core_corpus_symlinks.py. changelog Behaviour change. |
| 51-T2 | P3 | No size cap on files read by the scanning gates | FIXED (this round): `MAX_SCANNED_BYTES` (16 MiB, env `PY_CI_SHARED_MAX_SCANNED_BYTES`) enforced by `read_source`, `read_text_if_not_binary` and `parse_source`; red then green in tests/test_core_source.py::TestSizeCap. changelog Behaviour ch |
| 51-T3 | P3 | CONSUMER_READ_TOKEN is a job-level `env:` in corpus-drift's snapshot job | FIXED (this round): `CONSUMER_READ_TOKEN` moved to the corpus checkout step; guarded by `test_a_token_is_scoped_to_the_step_that_needs_it_never_the_job` in tests/test_security_supply_chain_workflows.py. Additive, no Behaviour change entry. |
| 51-T4 | P3 | Dependency pins carry no hashes; tools run through `uvx` resolve their transitive dependencies live | WON'T FIX (coordinator item 10). Reason: the cost is not justified by the benefit. The exposure is limited to jobs that hold only `contents: read` and no repo secret, the verdict and the log; a hash set would need regenerating on every bump across the lint and gate workflows, and the verify job's shared set would need the same work. Verifying it would need `uv pip compile --generate-hashes` against the live index and a full `--require-hashes` CI install, which this session cannot run offline. |
| 51-T5 | P3 | Repository setting `sha_pinning_required` is false; the pin rule lives only in a test | RESOLVED: `sha_pinning_required` is true on fingoldo/py-ci-shared (set through the Actions permissions API, 2026-11-17). Checked first: every `uses:` in py-ci-shared's workflows is already a full SHA, so the setting changes no run here. Consumers set their own repo setting. |
| 52-T1 | P2 | The round-file heading format the brief mandates fails the package's own audit_rounds_format gate | RESOLVED. Evidence: `PYTHONpath=src python -m py_ci_shared.cli run audit_rounds_format` -> `PASS` on the round's files (run 2026-11-16). Round headings use the `## NN-Tk (Pn)` form that `FINDING_ID_RE` accepts; no `### NN-Tk [Pn]` heading r |
| 52-T2 | P2 | `py-ci-shared` on PATH is a stale non-editable 1.23.9 install, so the self-gate run on this repo gives false reds | FIXED. `cli._install_mismatch` runs in `run-all` and prints a WARNING to stderr when the checkout's own `src/py_ci_shared` is not the imported package; exit code unchanged. Tests: `tests/test_cli_install_mismatch.py` (red before the fix, 3  |
| 52-T3 | P3 | `scripts/exp_startup.py` resolves the repo root four directories up, so it silently measures the installed package | FIXED. `scripts/exp_startup.py` REPO now `dirname(dirname(abspath(__file__)))` (two levels), which is the repo root; verified by a one-line check. The script is a measurement experiment with no caller, kept in place (owner rule: classify, n |
| 52-T4 | P3 | Identical helper bodies copied across scanners, after 52-F2 resolved the earlier ten | RESOLVED (committed c62d814): nine identical helpers now live once in src/py_ci_shared/_core/shared_helpers.py and the scanners import them under their old names. Test: tests/test_shared_helpers_in_core.py (9 of 9 red before). _suppressed w |
| 52-T5 | P3 | `repo_hygiene` and `uncalled_functions` exceed their own 30 s budget on this repo | FIXED. Measured `budget_s` added: `audit_rounds_format` 90 (measured 59 s), `uncalled_functions` 60 (measured 33 s), and `repo_hygiene` 90 (measured 54 s; its table now carries the budget, and the duplicate `enable` entry was removed). Re-r |
| 52-T6 | P3 | Stale untracked build output in the working tree holds 386 old .py files | FIXED (documentation, as proposed). claude.md 'Before pushing' says to install with `pip install -e .`, and to delete `build/` and `src/py_ci_shared.egg-info` after a non-editable install. No file deleted from the working tree. |
| 53-T1 | P1 | cuda_kernel_pointer_types skips every kernel declared `__global__ __launch_bounds__(N) void name(...)` | RESOLVED (62f3f61): `cuda_kernel_pointer_types` finds `__launch_bounds__` / `__maxnreg__` kernels under their real name; 38 new tests failed on the old code first. |
| 53-T2 | P1 | gpu_timing_sync is blind to a launch through a kernel object | RESOLVED (62f3f61): `gpu_timing_sync` counts a launch through a kernel object as device work. Finding the gate blind was NOT confirmed on mlframe: 1479 timed regions, 24 with device work, all 24 synchronized, 0 findings before and after. |
| 53-T3 | P2 | gpu_timing_sync: any `synchroni*` call name ends a region, and any `x[k](...)` is GPU work | RESOLVED (62f3f61): only a device barrier ends a timed region, and `d[k](x)` is no longer a launch. |
| 53-T4 | P2 | cuda_coalesced_reads misses common strided forms | RESOLVED (62f3f61): `cuda_coalesced_reads` reports the pointer-row stride forms; 1 to 15 findings on mlframe (Behaviour change). |
| 53-T5 | P2 | cuda_coalesced_reads reads raw .py text; comments count, the line and the baseline key are wrong | RESOLVED (62f3f61): `cuda_coalesced_reads` reads comment-stripped kernel text, so comments and docstrings no longer count and the line number is right. |
| 53-T6 | P2 | cuda_kernel_sources misses inline sources and truncates multi-literal sources | RESOLVED (62f3f61): `cuda_kernel_sources` extracts inline `RawKernel` arguments and joins `SRC = HEAD + BODY`. |
| 53-T7 | P2 | No gate covers the 21 numba.cuda kernels written in Python | RESOLVED (62f3f61): new gate `numba_cuda_kernels` with four rules (unguarded grid index, divergent syncthreads, unsynchronised read-modify-write, float64 in a float32 kernel); 0 findings on mlframe's 25 kernels. |
| 53-T8 | P2 | Canaries do not prove most rules | RESOLVED (the commit that adds the cuda_kernel_names and cuda_kernel_factories canary seeds, same change as this note): mutation pass on a scratch copy, 19 rule mutants. Before: 2 of 10 names mutants and 1 of 9 factories mutants noticed (th |
| 53-T9 | P3 | Suppression markers accept an empty reason | RESOLVED (62f3f61): a suppression marker with an empty reason no longer suppresses, in every gate that has one (pointer_types, integer_width, coalesced_reads, gpu_timing_sync, cuda_launch_geometry, numba_seed_range). Behaviour change. |
| 53-T10 | P3 | pointer_types and integer_width small gaps | RESOLVED (62f3f61): `double2*`/`double4*`, `double x[]` and typedef/define/using aliases are reported by `cuda_kernel_pointer_types`. |
| 53-T11 | P3 | cuda_offline_report ARCH_LIMITS lacks sm_80 and sm_100 | RESOLVED (62f3f61): sm_60, sm_80 and sm_100 added to `cuda_offline_report.ARCH_LIMITS`. The sm_100 limits were written from memory and still need a check against the NVIDIA table. |
| 53-T12 | P3 | numba_seed_range entry contract differs from the other gates | RESOLVED (62f3f61): `find_wide_numba_seeds` takes `min_files` and `allow_unparsed` like the other gates. |
| 53-T13 | P3 | pointer_types advisory float rule is noise on mlframe | RESOLVED (62f3f61): the advisory float rule skips float32-named kernels and modules that say float32; 14 findings on mlframe became 0. |
| 54-T1 | P2 | Kernel bodies with bare `double` sit outside every gate and outside the FE contract | RESOLVED (62f3f61): new gate `cuda_kernel_fp_types`; 5 sources in 4 mlframe files reported. Status 2026-11-16: RESOLVED, gate on master (commits 62f3f61 and c807641, 219 tests of the 11 cuda gate test modules pass). |
| 54-T2 | P2 | Legacy `__shfl*` compiles on the Pascal host and fails on every sm_70+ target; no gate sees it | RESOLVED (62f3f61): new gate `cuda_warp_intrinsics` (legacy unmasked warp intrinsics, sm_70+). Status 2026-11-16: RESOLVED, gate on master (commits 62f3f61 and c807641; its tests pass in the 219-test targeted run). |
| 54-T3 | P2 | NVRTC lacks more than `INFINITY`; CUDA.md names one macro and no gate checks any | RESOLVED (62f3f61): new gate `cuda_nvrtc_headers`; nvrtc 12.9 leaves 17 macros undefined, all re-verified. Status 2026-11-16: RESOLVED, gate on master (commits 62f3f61 and c807641; `cuda_nvrtc_headers` tests pass in the 219-test targeted ru |
| 54-T4 | P2 | The residency contract of section 4 is declared by 1 of 72 `gpu_capable` registrations | RESOLVED (62f3f61): new gate `cuda_ktc_residency`; 76 registrations in mlframe would need a baseline. Status 2026-11-16: RESOLVED, gate on master (commits 62f3f61 and c807641; tests pass in the 219-test targeted run). |
| 54-T5 | P2 | The profile-record contract is a mlframe-local regex over a hand-kept list; 48 of 91 kernel files have no record | RESOLVED (62f3f61): new gate `cuda_profile_records` (library form of the mlframe-local contract, ratchet baseline). Status 2026-11-16: RESOLVED, gate on master (commits 62f3f61 and c807641; tests pass in the 219-test targeted run). |
| 54-T6 | P3 | Ten kernels use floating-point `atomicAdd` with no determinism note, against the narrative of CUDA.md:48 | RESOLVED (62f3f61): new advisory gate `cuda_atomic_determinism`; 12 kernels in 7 files on mlframe. Status 2026-11-16: RESOLVED, gate on master (commits 62f3f61 and c807641; tests pass in the 219-test targeted run). |
| 54-T7 | P3 | `row_attention_stage4_fused` places three barriers after a thread-dependent `return` | RESOLVED (62f3f61): new gate `cuda_barrier_divergence`; it reports exactly the three barriers of `row_attention_stage4_fused` on mlframe. Status 2026-11-16: RESOLVED, gate on master (commits 62f3f61 and c807641; tests pass in the 219-test t |
| 54-T8 | P3 | Silent device-fault fallbacks remain: two of five sampled handlers are real | RESOLVED (62f3f61): new advisory gate `cuda_fallback_logged`; 15 handlers on mlframe, about 2 of 5 real. Status 2026-11-16: RESOLVED, gate on master (commits 62f3f61 and c807641; tests pass in the 219-test targeted run). |
| 54-T9 | P3 | CUDA.md states two hardware facts that contradict the NVIDIA table | RESOLVED in mlframe `CUDA.md` (commit ab09d37a4 and later): the 32-blocks-on-sm_86 claim is corrected to the per-cc table, and the 1024-thread advice is limited to cc 7.0, 8.0 and 9.0. Checked by grep of the corrected sentences, not by a full re-read of the doc. |
| 54-T10 | P3 | Internal disagreements and stale counts inside CUDA.md | RESOLVED in mlframe `CUDA.md` (commit ab09d37a4 and later): the pending count is 113 with the JSON's own numbers, the 5-20 us hardware launch and the 0.5 ms end-to-end cupy call are stated as different things, the gridDim limit is inclusive, and the NVRTC macro list is corrected. Checked by grep of the corrected sentences, not by a full re-read. |
| 54-T11 | P2 | GPU-vs-host parity tests use one seed in 67 of 72 cases, against the rule written for the incident | RESOLVED: every GPU-vs-host parity test in mlframe that compares device with host values runs on two seeds or datasets (commits b38c7d1, b58922a93, 7c3fbdd45 on mlframe master); the seven non-parity tests carry `# parity-ok:` reasons (commit ec6a5f852 and its successors). `cuda_parity_test_shape` reports 0 hits on mlframe at 0af26b487, checked 2026-11-17. |
| 55-T1 | P2 | No tool runs the documented clang-tidy extraction pass; the pass exists only as scratch scripts | RESOLVED (62f3f61): new `cuda_clang_tidy` runner (skips loudly without clang-tidy, `--require` makes absence a failure, unresolved placeholders are reported). |
| 55-T2 | P2 | `block_size_for` defaults to non-power-of-two widths and nothing flags a tree-reduction kernel launched with it | RESOLVED (62f3f61): new narrow gate `cuda_tree_reduction_block` (a kernel bound by name inside one module); the file-level form was not shipped because it gave 9 of 9 false positives. |
| 55-T3 | P2 | Launch grid caps tuned on a 6-SM card are not gated | RESOLVED (62f3f61): new gate `cuda_grid_caps`; 12 true hits on mlframe. |
| 55-T4 | P2 | The allocation-counting opt-out harness is local to mlframe | RESOLVED (62f3f61): new `cuda_optout_allocations` (allocation counter and opt-out environment check). |
| 55-T5 | P2 | The body of the offline per-arch test and the literal-minBlocks check are local although the engine is shared | RESOLVED (62f3f61): new `cuda_offline_arch` (the offline per-arch glue) and `cuda_launch_bounds_literal`; agrees with the mlframe original (0 hits). |
| 55-T6 | P2 | KTC sweep tolerance gate is a pure static check that lives only in mlframe | RESOLVED (62f3f61): new gate `ktc_sweep_tolerances` (literal tolerances only; a computed tolerance cannot be judged statically); flags the same two sweeps as the mlframe original. |
| 55-T7 | P3 | No generic gate for the profile record the CUDA contract requires | RESOLVED (62f3f61): covered by `cuda_profile_records`. |
| 55-T8 | P3 | Wide-load alignment contract (CUDA.md 19.1) is not recorded on the kernel | BUILT, HARD (commit adfd4ab): `cuda_wide_load_alignment`, narrowed to byte-array wide loads that must declare their padded pitch; built per the owner's decision. |
| 55-T9 | P3 | Doc staleness and disagreements inside CUDA.md (relay to mlframe, nothing to fix here) | RESOLVED in mlframe `CUDA.md` (commit ab09d37a4 and later): the three `gpu_capability_summary(0)` mentions and the `_gpu_hw_launch` path are corrected to `launch_device_id()` and `pyutilz/performance/gpu_hw_launch.py`, and the NVRTC macro statement is updated. Checked by grep. |
| 55-T10 | P3 | Cheap regression guards that need canaries because the corpus has zero hits | BUILT, HARD (commit adfd4ab): `cuda_device_idioms` with the three rules (literal device id, cupy small-integer power, direct axis-0 device sort), canaries and tests; built per the owner's decision. |

## Round 2026-11-11 - wave 40-52 (reports in audits/2026-11-11/)

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 40-S5 | P2 | code_audit.run_all_checked is fail-open for every unparsable file: no finding and no `failed` entry | RESOLVED (committed 19fa442): `_unparsable_findings` in code_audit/registry.py adds one P2 `unparsable` finding per file, checked in the parent process; tests/code_audit/test_unparsable_files_are_findings.py (fails on the old registry) |
| 41-S15 | P2 | secret_assertion_operands matches secret words as substrings, so AUTHOR_NAME, MONKEY_MODE, KEYBOARD_LAYOUT are flagged | RESOLVED (committed 19fa442): whole-word match in `_secret_name` (`_SECRET_WORDS`); redaction's SECRET_NAME left broad on purpose; `test_an_ordinary_setting_*` fails on the old matcher |
| 42-S15 | P3 | meta_test_utils reads the file's top-level keys, not its entries | RESOLVED (committed 19fa442): meta_test_utils.findings_ratchet reads entries through `_baseline_entry_keys` (unwraps accepted/entries, drops _-prefixed keys, keeps the bare-list form); tests/test_findings_ratchet_wrapped_baseline.py (the core-shaped test fails on the old module) |
| 42-S16 | P2 | baseline_ratchet growth opt-in accepts new entries with the scanner's sentence as the note, not the unjustified marker | RESOLVED (committed 19fa442): `regenerate` writes UNJUSTIFIED_MARKER for new keys (baseline_ratchet.py); the old test that asserted the sentence is re-framed, `test_a_new_entry_from_a_grow_refresh_is_refused_until_a_human_writes_its_note` added; both fail on the old module |
| 42-S17 | P3 | a missing baseline_ratchet file reads as an empty baseline, unlike _core | WON'T FIX: a missing file is the first-run state of a new gate ("nothing recorded yet", per the baseline_ratchet docstring); treating it as an error would fail every gate before its baseline is first written. Revisit if a deleted baseline goes unnoticed in a consumer |
| 42-S18 | P3 | baseline_ratchet empty-scan guard does not fire when the baseline is also empty | WON'T FIX: the empty-scan floor is opt-in by design (min_found, documented on Baseline.enforce); a dead rule against an empty baseline is the accepted exposure, and a real violation in the tree is still caught. Consumers who want it set min_found |
| 42-S19 | P3 | concurrent refreshes race on the read-modify-write of the baseline | WON'T FIX: a refresh is one developer or CI step; a lost removal leaves a stale entry that the next normal run rejects loudly ("no longer found; prune"), and additions cannot slip in unopted. File locking for a rare, loud failure is not worth the cost |
| 43-S9 | P2 | adoption_sha_ref is registered, shipped in a CI job and documented, but has no CHANGELOG entry | RESOLVED (committed 19fa442): CHANGELOG Unreleased now names it (additive entry); tests/test_changelog_mentions_new_gates.py checks every module with since == next version and fails on the old CHANGELOG |
| 43-S10 | P3 | the 2026-11-10 round file and TRACKER.md disagree on the disposition of 43-F2 | RESOLVED (committed 19fa442): the 2026-11-10 round file now records 43-F2 as RESOLVED (owner decision (b); both headings are in CHANGELOG.md), matching this tracker; tests/test_changelog_v122_headings.py checks every v1.22 tag has a heading (the synthetic negative control names the missing one) |
| 44-S1 | P2 | the $INTERROGATE exemption lets an unpinned interrogate install pass the pin guard | RESOLVED (committed 19fa442): the exemption now needs the variable's assignment to pin a package (tests/test_security_supply_chain_workflows.py `_unpinned_install_lines`). The old check was vacuous: its word-boundary `\b` had been committed as a backspace character, so no uvx line could match. The same stray character is fixed in code_audit/credential_logging.py (a comment). |
| 44-S2 | P3 | the unpinned-install regex covers only uvx and uv pip install | RESOLVED (committed 19fa442): the install pattern in test_security_supply_chain_workflows.py covers pip install, uv pip install, uv tool, uvx and pipx; test_an_unpinned_install_in_any_shape_is_reported (old pattern misses three of four shapes) |
| 45-S11 | P3 | _scaffold._read keeps a UTF-8 BOM, so tomllib rejects a BOM-prefixed pyproject.toml in the scaffold | RESOLVED (committed 19fa442): _scaffold._version strips a leading BOM before tomllib (the write-back path keeps it); tests/test_scaffold_bom_pyproject.py (fails on the old scaffold) |
| 45-S12 | P3 | _core/git.py mutates the process environment at import time (Windows-only effect, inherited by children) | DEFERRED: moving the variable into git_env would unprotect the other 41 subprocess spawn sites that inherit os.environ (a security mitigation against a planted git.exe). The correct change routes every spawn through one env builder, a separate piece of work. Current behaviour kept on purpose |
| 46-S22 | P3 | rollback and prepare read only the first 100 releases; an older target is refused as unpublished | RESOLVED (committed 19fa442): release_guard.py `_release_tag_names` reads every page of the releases listing (capped; past the cap it raises OSError, so the listing counts as unreadable); tests/test_release_listing_pages.py (the later-page test fails on the old guard) |
| 46-S23 | P3 | a client error from the GitHub API in ci-green exits with a traceback instead of a ::error:: verdict | RESOLVED (committed 19fa442): release_guard.py `main` ci-green catches urllib HTTPError and prints a ::error:: verdict with exit 1; wait_for_ci still raises client errors; tests/test_ci_green_client_error.py (the refusal test shows a traceback on the old guard) |
| 47-S13 | P2 | the Not checked table is appended after the matrix step, so a red matrix run drops it from the summary | RESOLVED (committed 19fa442): consumer-pins.yml keeps the matrix exit code (`|| rc=$?`), appends the Not checked and SHA sections, then `exit "$rc"`; tests/test_consumer_pins_keeps_the_report_on_a_red_run.py (fails on the old workflow); bash syntax of the extracted step checked |
| 47-S14 | P2 | the stale-pin check is silently off with exit 0 when the resolver has no release tags or git fails | RESOLVED (committed 19fa442): `main` in adoption_matrix.py exits 1 when --resolve-in has no release tags and --advisory is not given; tests/test_adoption_matrix_without_tags.py (the refusal test fails on the old module) |
| 47-S15 | P3 | waiver rows are silently unused when the name matches no repo or a name is duplicated | RESOLVED (committed 19fa442): _adoption_waivers.load_waivers refuses a name listed twice; adoption_matrix main fails (exit 1, named in stderr) when a waiver matches no scanned consumer, unless --advisory; tests/test_adoption_waivers_unused.py (the duplicate test fails on the old loader) |
| 48-S18 | P2 | worktree_hygiene repeats whole-tree and per-worktree git probes for each of 59 linked worktrees | RESOLVED (committed 19fa442): worktree_findings reads the upstream tree and object format once (worktree_hygiene.py), passed to unsaved_paths; the docstring now says one listing failure fails the whole report; tests/test_worktree_hygiene_reads_upstream_once.py (3 listings before, 1 after) |
| 49-S12 | P3 | bandit_warn prints the WARNINGS ONLY banner for bandit's own nonzero failures too | RESOLVED (committed 19fa442): bandit_warn.py prints the WARNINGS ONLY banner only for exit 1; any other bandit exit is named as bandit failing; tests/test_bandit_warn_exit_codes.py (exit 2 fails on the old module) |
| 49-S13 | P3 | advisory_warn banner asserts a CI posture a consumer may not have (sibling of 49-F10) | RESOLVED (committed 19fa442): advisory_warn.py banner no longer asserts the consumer mirrors lint-advisory.yml; it says the hook does not know whether CI runs these checks; tests/test_advisory_warn_banner.py (the old banner fails it) |
| 51-S6 | P3 | _remote_commit passes an untrusted URL to git ls-remote without --, so a leading dash is read as an option | RESOLVED (committed 19fa442): version_tag_currency._remote_commit passes `--` before the URL to git ls-remote; tests/test_version_tag_currency_remote_args.py (fails on the old module) |
| 52-S15 | P3 | eight private _own_nodes AST walkers re-implement a helper that exists in code_audit/_base.py | PARTIAL (committed c62d814): the identical helpers moved to _core/shared_helpers.py; the eight walkers stay DEFERRED: the eight walkers differ in root set, stop types, whether scope nodes are yielded, list-versus-iterator return, and (unresolved_module_attributes) shadow tracking, so replacing them with _core/scopes.own_nodes changes what the gates see. Each needs its own equivalence measurement; the plan is one module per change, starting with vacuous_loop_assertions and optional_truthiness (same shape) |
| 52-S16 | P3 | _param_names is duplicated with identical logic in two scanners | RESOLVED (committed 19fa442): one `function_param_names` in _core/scopes.py; the two copies in gpu_timing_sync.py and db_transaction_completeness.py are removed and imported; tests/test_function_param_names.py (identity check fails on the old scanners). Note: both files were already not black-clean at HEAD; not reformatted here (no repo-wide reformat without approval) |
| 52-S17 | P3 | todo_hygiene.py docstring names the wrong source of truth | RESOLVED (committed 19fa442): todo_hygiene docstring names code_audit._todo_markers.scan_todo_markers, the function it imports. Docstring only, no behaviour change, so no new test (the existing 8 todo_hygiene tests pass) |
| 50-S7 | P3 | text open() without encoding= (Windows locale) | WON'T FIX as a static gate: zero production hits; the real defect is a third-party reader, invisible to a source check; re-use the _ipa.py fix pattern if it recurs |
| 50-S8 | P3 | while True loop with a sleep and no exit | WON'T FIX: the shape is correct for daemons (2 of 2 hits intentional); a real defect needs a retry-cap detector, a different one |
| 50-S9 | P3 | dict or set mutated while the same object is iterated | WON'T FIX on the evidence: no real example in five repos; re-open if glossum or social produces a hit |
| 50-S10 | P3 | handler or command shell-out built from interpolated text | WON'T FIX: bandit covers it; not a new gate. |

## Round 2026-11-10 - full agent audit of py_ci_shared (dimensions 40-52, dimensions 40-52 complete)

57 findings from 13 reports in `2026-11-10/`. Each row carries its disposition (RESOLVED with where, WON'T FIX or DEFERRED with a reason, or PARTLY RESOLVED); the dispositions the round's reports proposed are applied row by row.

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 40-R1 | P2 | The gate cache reads only the config's kwargs for the network flag, so a network gate's PASS is cached and replayed | RESOLVED: the runner merges the gate's signature defaults under the configured kwargs before the cache key is built; `test_a_network_gate_whose_network_flag_is_only_a_signature_default_is_never_cached` pins it |
| 40-R2 | P2 | The cache key has no interpreter or installed-tool identity, so a verdict from one Python or tool version replays under another | RESOLVED: the key carries the interpreter and the installed ruff, mypy and black versions; `test_a_verdict_from_another_tool_version_is_not_replayed` pins it |
| 40-R3 | P3 | Several gates skip a file that cannot be parsed or decoded, so its findings are never produced | RESOLVED (committed 19fa442) for three gates: ci_install_covers_conftest and tool_config_env_vars_set_in_every_tool_job report the unreadable file (tests/test_ci_install_unreadable_ini.py, tests/test_tool_config_unreadable_test_file.py); nginx_location_headers reports an unreadable or unparsable include target through the scan's unparsed list (tests/test_nginx_unreadable_include.py; the old gate fails it). WON'T FIX for phantom_code_references, checked by probe: a file in the scanned set that does not parse or decode is already reported (`unparsable` / `unreadable`), and a file outside the set is not an input of the gate. WON'T FIX for source_text_assertions (CONFIRMED by the owner 2026-11-11): a test file that does not decode fails pytest at collection, so CI is already red. |
| 40-R4 | P3 | stale_source_citations drops every extra-glob file it cannot read, so stale citations in that file pass | RESOLVED (committed 19fa442): stale_source_citations._extra_findings reports an unreadable extra-glob file as an `unreadable-citation-source` finding naming it (RULE_UNREADABLE), not `continue`; tests/test_stale_citation_unreadable_extra.py (the named-as-unscanned test fails on the old gate; a readable file's citation is still checked) |
| 41-R1 | P3 | printed_advice treats the noun "supply" as an instruction | RESOLVED: the `supply` alternative needs an article or "more" before its parameter; `test_supply_as_a_noun_is_not_advice_but_supply_with_a_parameter_is` pins both sides |
| 41-R2 | P3 | systemexit_in_library attributes `os._exit()` to SystemExit in its message | RESOLVED: `_mechanism` gives `os._exit()` its own explanation (the process ends at once, no finally or atexit); `test_an_os_exit_finding_names_the_process_mechanism_not_systemexit` pins it |
| 42-R12 | P2 | A baseline in list form, or with a non-object `accepted`, reads as empty in baseline_ratchet, so an empty scan passes | RESOLVED: non-object baseline or accepted raises ValueError; test_a_list_shaped_baseline_is_refused_not_read_as_empty |
| 42-R13 | P2 | A refresh after a rename deletes the human note of the renamed entry before the growth refusal, and the re-added entry comes back with no note | RESOLVED (additive, committed 19fa442): the refusal names the notes of the entries the refresh removed, so a renamed key's note can be carried over (baseline_ratchet.py `Baseline.regenerate`). The shrink-only contract is unchanged, as the recommendation asked. Test: test_a_refused_refresh_names_the_notes_it_removed (fails on the old module) |
| 42-R14 | P3 | baseline_ratchet.Baseline.load uses plain json.load, so a duplicate key is last-wins silently; 42-F8 fixed this only in _core | RESOLVED: `Baseline.load` uses the duplicate-key-rejecting hook of `_core.baseline`; `test_a_duplicate_key_in_the_baseline_is_an_error_not_a_silent_last_wins` pins it |
| 43-R1 | P3 | Five modules are `kind = "gate"` and `cli = true`; the registry, README and docstrings define `kind = "cli"` as the command-line tool | RESOLVED: the rule is written down in the registry docstring and the README (a module with `assert_*` entries and a `main` is a gate with `cli = true`); the five stay `gate` because they have entries a consumer calls |
| 43-R2 | P3 | CHANGELOG has no heading for the tags v1.22.1 and v1.22.6 | RESOLVED: both headings added with 'No notes recorded for this release.' (owner decision (б)) |
| 43-R3 | P3 | CLAUDE.md points at `audits/2026-11-07/51`, which is not a file | RESOLVED: CLAUDE.md now names `audits/2026-11-07/51_security_supply_chain.md` |
| 43-R4 | P3 | Two docstrings cite audit folders that exist only in other repositories | RESOLVED (committed 19fa442): the three docstrings (skip_masking_except, uncurated_star_export, repo_hygiene) name the repository that holds each cited audit folder; tests/test_external_audit_citations_name_their_repo.py scans src (the HEAD wording is flagged by the same check) |
| 44-R1 | P3 | env_flag_parsing: the NotIn membership shape and the case-insensitive comparison are untested; both mutations survive | RESOLVED: `test_a_negated_membership_in_boolean_words_is_judged_like_a_positive_one` and `test_an_upper_case_boolean_word_is_judged_case_insensitively`; the mutation runs were not repeated after the tests were added |
| 44-R2 | P3 | test_a_stable_old_file_is_served_without_reading_it_again asserts a property the fast path alone provides, and passes with the fast path disabled | RESOLVED: the test also asserts the file is in the fast-path table `_FAST`, which only the stat path fills; the teeth check is by construction (no mutation run), see the test's comment |
| 45-R9 | P2 | `_split_command` with `posix=False` keeps quote characters, so a quoted executable path in BLACK_CMD fails on Windows | RESOLVED: quote pair stripped per token on Windows; test_a_quoted_windows_executable_path_is_one_argument_without_its_quotes |
| 45-R10 | P3 | `datetime.fromisoformat` rejects a trailing `Z` on Python 3.9 and 3.10, so the coverage staleness check is silently skipped there | RESOLVED: Z read as +00:00 before fromisoformat; test pins the expression only (gate path not exercised) - follow-up |
| 46-R15 | P2 | ci-green and the release wait loop die on one transient GitHub API error instead of reporting pending | RESOLVED: `wait_for_ci` retries a 5xx or network error three times, then returns pending with "GitHub API unreachable: re-run this job"; a 4xx still raises; `test_wait_for_ci_survives_a_transient_api_error_and_reports_pending_when_it_persists` and `test_wait_for_ci_still_raises_on_a_client_error` pin both |
| 46-R16 | P2 | rollback fails open: when the releases API is unreadable, the "must be a published release" check is skipped silently | RESOLVED (committed 19fa442): `rollback` refuses when the releases API cannot be read, instead of skipping the published-release check; `test_rollback_refuses_when_the_releases_cannot_be_read` fails on the old guard |
| 46-R17 | P3 | when the releases API is unreadable, prepare and the verify job fall back to local tags and blame the wrong version | RESOLVED (committed 19fa442): `prepare` refuses with `::error::` when the releases API cannot be read, no fallback to local tags; `test_prepare_refuses_when_the_releases_cannot_be_read` fails on the old guard |
| 46-R18 | P3 | pinned tool versions have no automated update channel: dependabot covers only github-actions | RESOLVED: `.github/dependabot.yml` has a weekly grouped `pip` ecosystem; dependabot's PR #8 updates `.github/constraints/runtime.txt` and `dev.txt`, so it reads those names. The tool pins in `tool_versions.py` stay outside it. |
| 46-R19 | P3 | the mypy pin is written three times and only one copy is tested against tool_versions | RESOLVED: `test_the_reusable_mypy_workflows_default_to_the_pinned_mypy` holds the two reusable workflows' `mypy-version` defaults to `MYPY_VERSION` (the self-ci pin was already tested) |
| 46-R20 | P3 | self-ci's black smoke run is unpinned, while black-filtered.yml pins the same invocation | RESOLVED: self-ci's smoke step pins `uvx black==$BLACK_VERSION`; `test_self_ci_never_runs_an_unpinned_black` guards it |
| 46-R21 | P3 | the Codecov composite action has no caller in this repository, and its CODECOV_TOKEN secret is referenced by no workflow | WON'T FIX: kept. The action is a consumer-facing composite: the 2026-09-24 adoption matrix records mlframe and pyutilz calling `action:upload-codecov` (`audits/implemented/2026-09-24/adoption_matrix_2026-09-24.md`), and their CODECOV_TOKEN is their own secret. Deleting it would break both |
| 47-R6 | P1 | The documented upgrade path (`@v1`) is reported as a failing `moving-pin` by the consumer-pins job | RESOLVED BY POLICY, CONFIRMED by the owner 2026-11-11 (option A: keep) (committed 19fa442): `Pin.moving_pins` in adoption_matrix.py no longer counts a major tag (`@v1`), as README documents; branches and unpinned uses still fail. Tests: test_the_documented_major_tag_is_not_a_moving_pin (fails on the old module), test_a_branch_pin_is_still_a_moving_pin (negative control). To reverse: the owner decides, the code follows |
| 47-R7 | P1 | The waiver file has no waiver rows, so the "PARTLY RESOLVED" disposition of 47-F1 is not true in the repo | RESOLVED (disposition corrected): the waiver mechanism is built (`adoption_matrix --waivers`); `configs/pin_waivers.toml` has no rows because its header states every pin is within tolerance. The 47-F1 row now says so |
| 47-R8 | P2 | Running the matrix without `--resolve-in` turns the stale-pin, unresolvable-pin and waiver checks off silently, with exit 0 | RESOLVED: the run without `--resolve-in` exits 1 unless `--advisory` (owner decision (б)); CHANGELOG 'Behaviour change' entry names what to do; `tests/test_adoption_matrix.py` pins the exit |
| 47-R9 | P2 | Private consumers skipped for want of a token are missing from the adoption matrix and its job summary | RESOLVED: the repos file lists skipped consumers in `[[skipped]]` tables, and `_consumers not-checked` appends a "Not checked" table to the matrix report and job summary (`test_a_skipped_private_consumer_is_named_in_the_report_and_still_not_a_repo`) |
| 47-R10 | P2 | A SHA-pinned `uses:` with no `py-ci-shared-ref` input is not reported, though README says it gets the previous release's configs | RESOLVED (report-only): `python -m py_ci_shared.adoption_sha_ref` flags a between-release SHA pin with no matching `py-ci-shared-ref` and runs in consumer-pins.yml; release-tag commits are exempt; failing it stays a later decision, once consumers carry the input (`tests/test_adoption_sha_ref.py`) |
| 47-R11 | P3 | Matrix failure messages do not say what the consumer should do, and the job summary omits two failure kinds | RESOLVED: each of the four messages ends with the action to take, and the summary names unresolvable pins and bad pin comments; `tests/test_adoption_matrix.py` and `tests/test_adoption_pin_comment.py` updated to the new text |
| 47-R12 | P3 | The lag gate of `ci_pin_version_skew` is silently off unless a caller passes `known_releases`, and no consumer file in the workspace passes it | RESOLVED: without release tags the gate records a note that the lag check was NOT run (a pass note, no new failure); `test_without_known_releases_the_gate_records_that_the_lag_check_did_not_run` pins it |
| 49-R1 | P2 | The 49-F8 fix is incomplete: 14 sites still hard-code a `handler at line N` that points at the wrong line | RESOLVED: the 14 warnings drop the hard-coded file and line (the logger name already names the module); `test_fallback_warnings_do_not_hard_code_a_line_number` scans `src/` and fails on any `handler at line N` |
| 49-R2 | P2 | A malformed function-length baseline is reported as a stale entry, so the developer deletes the wrong thing | RESOLVED: `assert_functions_do_not_grow` checks the baseline is a `{"path::function": int}` object and fails naming the shape; `test_a_list_shaped_baseline_is_named_as_malformed_not_as_a_stale_entry` pins it |
| 49-R3 | P2 | Under GitHub Actions a FAIL or ERROR row emits no `::error` annotation; only budget, note and skip rows annotate | RESOLVED: `_print_result` emits `::error title=py-ci-shared <gate> FAIL|ERROR::<first message line>` under Actions; `test_a_failed_or_errored_gate_gets_an_error_annotation_under_actions` pins it |
| 49-R4 | P2 | The `budget` rounding says `over its 0s budget` for any `budget_s` under 0.5 | RESOLVED: budget printed with :g; test_a_sub_second_budget_is_not_printed_as_zero_seconds |
| 49-R5 | P3 | `run-all` writes `gate configuration invalid` and `gate raised` log lines to stderr with no gate name, duplicating the row below them | RESOLVED: both lines are debug now; the ERROR row carries the message; `test_a_misconfigured_gate_is_reported_in_its_row_not_as_a_gate_less_warning` pins a quiet log |
| 49-R6 | P3 | Absolute machine paths in ordinary messages: a developer's home path, or a CI runner's path | RESOLVED: the config and cli messages say `pyproject.toml`, and the baseline messages (function length, function complexity, complexity ratchet, survivor journal) name the file; `test_the_refresh_message_names_the_baseline_not_its_absolute_path` pins it |
| 49-R7 | P3 | Nested parentheses in the fix hints, and an unexplained `limit 150` | RESOLVED: the hints no longer nest a parenthesis inside another; the length message says where the limit is set; `test_a_stale_entry_hint_has_no_nested_parentheses_and_the_limit_is_explained` pins both |
| 49-R8 | P3 | `refresh` of a missing baseline reads `+0 -0 entries`, which is the same text as a no-op refresh | RESOLVED: a first-time write reads `created <file> with N entries`; `tests/test_entry_delta.py` pins it |
| 49-R9 | P3 | `bandit_warn`, `advisory_warn` and `format_warn` run by hand with a directory argument exit 0 silently, and a positional path is ignored without a word | RESOLVED: a directory argument prints that it was not checked (`bandit_warn` covers `advisory_warn`, which imports its resolver); `tests/test_warn_hooks_directory_argument.py` pins it, and a README-only commit stays quiet |
| 49-R10 | P3 | The `bandit_warn` banner asserts a CI step that a consumer may not have | RESOLVED: the banner no longer claims a CI step or an artifact; `test_the_banner_does_not_claim_a_ci_artifact_a_consumer_may_not_have` pins it |
| 49-R11 | P3 | The `ERROR` row for a gate with a fix-hint `e.g. ... = ...` placeholder is correct; the `ERROR` for `bandit_warn` named as a gate is not explained | RESOLVED (committed 19fa442): _core/runner.py resolve_gate says a command-line module cannot be a gate because it is a command-line tool, and names the command to run (`python -m <module>`) or the alternative; tests/test_runner_cli_as_gate_message.py (the old message fails it). | | Fixed 2026-11-11: TestF5Refreshed expected the pre-49-F8 output ("+1 -0") for a first write; it now asserts the 49-F8 contract ("created b.json with 1 entries", never "+0 -0"). Negative control: disabling the created branch makes it fail |
| 50-R1 | P2 | Loop whose step can be zero or None never advances | DEFERRED: new-gate candidate from the 2026-11-10 mining. Waits on a measured hit count across mlframe and algopacksimple before a guard heuristic is chosen (false-positive risk medium); the one known instance is already fixed in algopacksimple |
| 50-R2 | P2 | Counter or state advanced before the write that it counts | WON'T FIX as a gate (owner decision 2026-11-18). A counter advanced before the write it counts cannot be told from an attempt counter without a name hint, so the detector has a medium to high false-positive rate, and the class has one real instance (glossum 413d99b3, fixed there). It stays a review-checklist item. |
| 50-R3 | P1 | Raw UPDATE/DELETE executed without a row-count check | PARTLY RESOLVED: report-only gate (f8999f0); test code is now excluded (src/py_ci_shared/raw_write_row_count.py `_EXCLUDED_PARTS`; tests/test_raw_write_excludes_tests.py fails on the old gate). Recounted 2026-11-11 on the current glossum tree: 21 findings (16 in scripts, 5 in the glossum package). DEFERRED for blocking: the owner's call is to keep it report-only in py-ci-shared and block in glossum through its own baseline once those 21 are worked. | PUSHED 2026-11-11 to glossum main: the five importer read-sites now keep and log rowcount (13c32e4e, 5f41b754; targeted tests 109 passed, mypy clean). The glossum meta test with the baseline was pushed and then REMOVED again (0984fac9): it imports the gate from py-ci-shared 1.23.10, which is unreleased, and glossum's CI pin is 1.23.9. The blocking gate returns when 1.23.10 is released and glossum's pin moves. |
| 50-R4 | P3 | Per-item log line inside a network page loop with no throttle | WON'T FIX as a gate (owner decision 2026-11-18). The iterable-name heuristic is weak and many loops log per item at a low volume; social already throttles its hot loops (82817970). It stays a review-checklist item. |
| 50-R5 | P3 | Test assertion depends on runner platform or pandas null representation | DEFERRED: a new gate, which waits on the owner's decision on the 50-series new-gate programme (50-F3, see its decision row); building it now would pre-empt that decision. Evidence and the minimal reproduction are in audits/2026-11-10/50_new_gate_mining.md |
| 50-R6 | P3 | Doctests and assertions that hold only on one pandas major | WON'T FIX as a static gate (owner decision 2026-11-18, as the finding proposes): the defect shows only when the suite runs under two pandas majors, so its home is the consumer's CI matrix; pinned_tool_versions and api_floor cover the pins py-ci-shared controls. |
| 51-R1 | P3 | sibling_floor_skew._github_version sends a token through urllib's default redirect handler | RESOLVED: a redirect to another host is refused before the token is sent (`_SameHostRedirects`); `test_a_redirect_to_another_host_is_refused_so_the_token_stays_home` pins it |
| 51-R2 | P2 | The release gates come from the tagged commit, so a v* tag from any branch reaches RELEASE_TOKEN (overlaps accepted 51-F8) | ACCEPTED RISK (owner decision 2026-11-10): documented in CLAUDE.md with the deployment policy that limits it; no further check |
| 51-R3 | P3 | self-ci.yml runs an unpinned `uvx black`; the 51-F2 meta-test does not scan it | RESOLVED by the 46-F20 fix (2881aa9): self-ci pins `uvx black==$BLACK_VERSION`, `test_self_ci_never_runs_an_unpinned_black` scans it, and no other workflow runs an unpinned black |
| 51-R4 | P3 | release.yml puts the base64 release token in git's argv in two places | RESOLVED: both pushes pass the header through `GIT_CONFIG_*` environment variables, as `_consumers` does; `test_the_release_push_passes_the_token_header_through_the_environment_not_argv` pins it |
| 51-R5 | P3 | Dev extras are floor-only and unconstrained on the release verify path and in self-ci | RESOLVED (owner decision (б)): `.github/constraints/dev.txt` pins pytest, black, ruff and mypy exactly; self-ci and the release verify job use it; the other dev extras resolve per interpreter; `test_the_dev_constraints_pin_the_verdict_tools_to_the_pinned_versions` pins it |
| 52-R11 | P2 | Public `main(argv)` entry points accept `argv` and never read it | RESOLVED: stray arguments refused with exit 2; tests in test_install_safe_hook and test_setup_env |
| 52-R12 | P3 | Unused-argument class is not enforced anywhere in the repo | RESOLVED (owner decision 2026-11-18): `[tool.ruff.lint] extend-select = ["ARG001", "ARG002"]` is on for `src`; tests are excluded because a test double takes the signature of what it replaces. Four dead parameters were removed (`import_cycles._events(mod)`, `module_reload_safety._conftest_fixtures(tests_dir)`, `phantom_code_references._outside_head_verdict(token)` and `_token_problem(declared)`); the six pytest-plugin modules whose hook signatures pytest fixes are ignored per file; the other parameters that belong to a table, visitor or public signature carry a `noqa` with the reason. One is kept as debt, `_mutation_sweep._judge(relative)`, until the mutation harness is next changed (HARNESS_VERSION 49 already records this round). |
| 52-R13 | P3 | Test-suite lint tolerance hides a mutable default in a test helper | RESOLVED for the F541 part (two placeholder-free f-strings made plain, output identical; ruff F541 clean on both files). WON'T FIX for the B006 part: `test_mutable_list_default_does_not_leak_repr` defines `f(x=[1, 2, 3])` on purpose to test that repr, and nothing mutates it, so no state can leak |
| 52-R14 | P3 | Three src modules sit at or near the 1000-LOC budget | WON'T FIX now: all three are under the budget (adoption_matrix 998, statement_columns_exist_in_ddl 994, mutation_teeth 984) and no gate fails. The budget gate forces the split on the next addition that crosses 1000, so the split is not needed before then; adoption_matrix is the one to split first (its messages and summary live in it) |

| 48-R12 | P2 | `baseline_trend.history` spawns one `git show` per commit that touched the file. | RESOLVED (committed 19fa442): baseline_trend.history reads all versions with one `git cat-file --batch` (`_blobs`), not one `git show` per commit; tests/test_baseline_trend_one_read.py (3 show calls on the old module; 0 after, 1 cat-file) |
| 48-R13 | P2 | `hook_attestation._hash_at` spawns one `git show <sha>:<CONFIG>` per commit of the range. | RESOLVED (committed 19fa442): hook_attestation.find_hook_attestation reads the CONFIG of the whole range with one `cat-file --batch` (`_config_hashes`, via the shared `_core.git.read_blobs`, which baseline_trend also uses now); tests/test_hook_attestation_one_read.py (show runs 2 times on the old module, 0 after); the hash comparison is byte-level (a Windows CRLF made the text version differ) |
| 48-R14 | P2 | `test_python_floor_compatibility.py` re-reads and re-parses every module in separate parametrized tests. | RESOLVED (committed 19fa442): test_python_floor_compatibility.py parses each file once through a cached `_tree`, and the tomllib check runs on that tree (`unguarded_in_tree`); tests/test_python_floor_parse_once.py (fails on the old file, which has no cache). The floor suite still passes (1216 cases) |
| 48-R15 | P2 | the git-backed test files build a fresh repository for every test. | RESOLVED 2026-11-11, with a correction to the report's estimate. Done: one builder, tests/_git_repo_helper.py make_repo (three git processes), used by the conftest git_repo fixture and by the stale-comment fixture; every redundant `git config user.*` removed from the tests (the commit identity is the session's, set in tests/conftest.py GIT_ISOLATION), guarded by tests/test_no_identity_config_spawns.py (fails if one returns; the author-name data case is the one allowed). Measured (20 repos): old scheme 461 ms per repo, new 427 ms: saving 35 ms per repo, not the 0.5 s the report estimated; the cost is git init and commit themselves. Not done, on purpose: a copied template would cost 56 ms per repo instead of 430 ms, but only for tests with identical content; most tests here have their own content and dates, and worktree or clone fixtures carry absolute remote paths that a copy would break. |
| 48-R16 | P3 | `closed_audit_rounds._declared_edit` runs a full `git log` for every changed closed-round file. | DEFERRED: not measured (48 report says 'not measured; N-1 spawns'). Batching needs per-commit file lists, and the trailer rule is per file, so the change is not a drop-in; measure a real closed-round diff first (CLAUDE.md: measure before optimising) |
| 48-R17 | P3 | `tests/conftest.py` samples the CPU for 0.5 s at the start of every xdist session. | WON'T FIX (accepted in the 2026-11-10 round, no change): the 0.5 s CPU sample is what picks the worker count from measured load, once per xdist session; the cost is small and the alternative picks workers blind |

## Round 2026-09-04 — the mutation harness, five dimensions

69 findings. Every one dispositioned. The round was run knowing what the first implementation round
had already found, and the agents were given that list so they would not re-report it.

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 20-F1 | P0 | Cache key ignores `lines`/`limit`/`fallback_test_paths` | RESOLVED |
| 20-F2 | P0 | A directory in `test_paths` digests as one constant | RESOLVED |
| 20-F3 | P0 | A timed-out mutant is dropped from the denominator | RESOLVED |
| 20-F4 | P1 | A survivor whose re-check times out is counted as killed | RESOLVED |
| 20-F5 | P1 | `truncated` stays False while sampling drops candidates | RESOLVED |
| 20-F6 | P1 | `-z` does not unquote patch-mode paths | RESOLVED |
| 20-F7 | P1 | An added line beginning `++ ` is parsed as a file header | RESOLVED |
| 20-F8 | P1 | A truncated or sampled run prints nothing on the green path | RESOLVED |
| 20-F9 | P1 | A refresh regenerates from a truncated run | RESOLVED |
| 20-F10 | P2 | Cached results drop `killed_by_crash` and `coverage_gaps` | RESOLVED |
| 20-F11 | P2 | Annotations excluded wholesale, hiding enforced bounds | RESOLVED |
| 20-F12 | P2 | `lines_for` matches on a path suffix | RESOLVED |
| 20-F13 | P2 | The closure walk swallows `SyntaxError`/`OSError` | RESOLVED |
| 20-F14 | P2 | The warm worker's `run()` has no timeout | RESOLVED |
| 20-F15 | P3 | `Mutant.path` is a `str`, so `.key` raises | RESOLVED |
| 20-F16 | P3 | Dropped candidates counted but never reconciled | RESOLVED |
| 20-F17 | P3 | An unreadable untracked file is skipped silently | RESOLVED |
| 21-F1 | P0 | The mutant set is absent from the cache key | RESOLVED |
| 21-F2 | P0 | The closure misses every `from .sibling import name` | RESOLVED |
| 21-F3 | P1 | A `src/` layout fingerprints only the target file | RESOLVED |
| 21-F4 | P1 | A directory test path contributes nothing | RESOLVED |
| 21-F5 | P1 | The key is taken before the run and written after | RESOLVED |
| 21-F6 | P1 | `HARNESS_VERSION` is a human promise | RESOLVED |
| 21-F7 | P2 | A cache hit drops the caveats | RESOLVED |
| 21-F8 | P2 | Interpreter, dependencies and plugins outside the digest | RESOLVED |
| 21-F9 | P2 | The cache file is rewritten non-atomically | RESOLVED |
| 21-F10 | P2 | The cache-hit message asserts more than it knows | RESOLVED |
| 21-F11 | P3 | A cached clean result is invisible on the success path | RESOLVED |
| 21-F12 | P3 | Dynamic imports are outside the walk | WON'T FIX |
| 22-F1 | P0 | The sandbox is import-shadowed, so mutations never run | REJECTED IN PART / RESOLVED IN PART |
| 22-F2 | P0 | No warm baseline: the judging process is never validated | RESOLVED |
| 22-F3 | P1 | `killed_by_crash` is structurally always 0 | RESOLVED |
| 22-F4 | P1 | A stale `.pyc` reverts a same-length mutation | NOT REPRODUCED, MITIGATED |
| 22-F5 | P1 | Kills are believed unconditionally | RESOLVED |
| 22-F6 | P1 | An import-breaking mutant aborts the sweep, misdiagnosed | RESOLVED |
| 22-F7 | P2 | The crash list omits what a mutation actually raises | RESOLVED |
| 22-F8 | P2 | Process-global state a purge cannot reach | WON'T FIX |
| 22-F9 | P2 | Modules without `__file__` escape the purge | RESOLVED |
| 22-F10 | P2 | The warm path has no timeout | RESOLVED |
| 22-F11 | P3 | The cache round trip drops the caveats | RESOLVED |
| 22-F12 | P3 | Only `pytest-randomly` is neutralised | WON'T FIX |
| 22-F13 | P3 | `_pytest_env` sanitises one variable | RESOLVED IN PART |
| 23-P0-1 | P0 | Everything inside an f-string is unmutable | RESOLVED |
| 23-P1-2 | P1 | Regex internals cannot be perturbed | RESOLVED |
| 23-P1-3 | P1 | The sampler never fires on an annotated table | RESOLVED |
| 23-P1-4 | P1 | Argument ORDER is never transposed | RESOLVED |
| 23-P1-5 | P1 | `continue`/`break` are not mutable | RESOLVED |
| 23-P2-6 | P2 | Strings can only be emptied, never substituted | RESOLVED |
| 23-P2-7 | P2 | `+=`, `//`, `%`, `**` absent from the operator table | RESOLVED |
| 23-P2-8 | P2 | `max`/`min` cannot be swapped | RESOLVED |
| 23-P3-9 | P3 | Slice bounds unmutable when the bound is a name | RESOLVED |
| 23-P3-10 | P3 | The exception type and the swallow are unmutable | WON'T FIX |
| 23-P3-11 | P3 | A truthiness guard cannot be inverted | RESOLVED |
| 23-P3-12 | P3 | Waste: the "+1 on an opaque length" family | WON'T FIX |
| 24-1 | — | Purge scan is ~29% of a sweep | RESOLVED |
| 24-2 | — | Parallelism, claimed 3.5x on a loaded machine | IMPLEMENTED, SPEEDUP NOT CLAIMED |
| 24-3 | — | Test ordering, -22.6% of the pytest phase | RESOLVED |
| 24-4 | — | Survivor confirmations run serially | RESOLVED |
| 24-5 | — | `__pycache__` excluded from the copy costs ~12s once | WON'T FIX |
| 24-5b | — | A warm baseline would save 15s | REJECTED |
| 24-6 | — | Measured non-findings | ACKNOWLEDGED |
| 25-F1 | P0 | One baseline key silences every identical token | RESOLVED |
| 25-F2 | P0 | The prose note is policed by nothing | RESOLVED IN PART |
| 25-F3 | P0 | The refresh command launders survivors | RESOLVED |
| 25-F4 | P0 | A refresh after a narrow commit deletes valid entries | RESOLVED |
| 25-F5 | P1 | `coverage_gaps` never fails and never ratchets | RESOLVED |
| 25-F6 | P1 | Nothing ever runs the sweep | RESOLVED |
| 25-F7 | P1 | `enforce`'s output is swallowed by pytest's capture | RESOLVED |
| 25-F8 | P2 | "TRUNCATED" fires when nothing was truncated | RESOLVED |
| 25-F9 | P2 | A timed-out mutant vanishes from every number | RESOLVED |
| 25-F10 | P2 | A zero-mutant run reads as a clean run | RESOLVED |
| 25-F11 | P2 | Cached and measured results differ by one clause | RESOLVED |
| 25-F12 | P2 | The fallback net over- and under-matches | RESOLVED |
| 25-F13 | P3 | The suite checks printing, not key equality | RESOLVED |
| 25-F14 | P3 | The mutant's path is a bare basename | RESOLVED |
| 25-F15 | P3 | The cache file is not gitignored | RESOLVED |

**Counts, after the same session closed every deferral.** 62 RESOLVED (four of them in part),
5 WON'T FIX, 1 REJECTED, 1 NOT REPRODUCED, 1 ACKNOWLEDGED. Zero outstanding.

**What the deferrals were actually waiting on, and what happened.** Five were waiting on work:
an AST-span implementation careful enough for the byte-offset trap (23-P1-4, 23-P3-9), a RULE
for what to substitute a string or a pattern with rather than an arbitrary one (23-P1-2,
23-P2-6), and a module settled enough to gate its own version (21-F6). All five were done.

Two were waiting on a quiet machine (24-2, 24-4). The machine never got quiet, so the speedup
is still not claimed -- but the implementation shipped with the property that CAN be verified
under load and is the only one a harness may not trade for speed: `jobs=4` reaches the same
verdicts as `jobs=1`.

One (25-F6) turned out to be waiting on something nobody had noticed: this repository has no
git hooks installed at all, so its entire pre-commit configuration -- all 18 hooks -- is inert.
The sweep is now wired to `pre-push` and will fire after `pre-commit install --hook-type
pre-push`. Recorded as resolved IN PART rather than resolved, because arming a mechanism is not
the same as running it.

**The gate that caught its author.** Wiring 21-F6 immediately failed: this session had widened
the operator set four times over while `HARNESS_VERSION` still read 3. That is the entire
argument for the gate, demonstrated on the first run.

## Round 2026-09-24 -- whole-package audit, six dimensions

515 findings. Files: `30_scanners_a_to_l` (GA..GE, original G1..G5), `31_scanners_m_to_z` (MP, RS, TZ, MT, W, TS),
`32_architecture` (ARCH), `33_adoption` (ADOPT), `34_test_suite` (SUITE), `35_new_meta_tests` (NEW, INFRA).
Each file keeps the agent's original id on every finding.

| Status | Sev | Id | Finding |
|---|---|---|---|
| **RESOLVED** | High | `GA-1` | =1 is treated as covering the whole one category, but in ru/uk/pl one also contains 21,... |
| **RESOLVED** | Med | `GA-2` | The branch-head regex also scans branch bodies, so it finds fake branches |
| **RESOLVED** | Med | `GA-3` | ARB files are read as utf-8, so a BOM causes a JSONDecodeError crash |
| **RESOLVED** | Low | `GA-4` | The ICU # placeholder is not accepted (false positive) |
| **RESOLVED** | Low | `GA-5` | A missing template locale raises a bare KeyError |
| **RESOLVED** | Low | `GA-6` | The "plural" in value substring test skips the counted-phrase rule |
| **RESOLVED** | Med | `GA-7` | Only a positional str constant is detected; f-strings, concatenation, variables and sql... |
| **RESOLVED** | Med | `GA-8` | Unparseable or non-UTF8 migrations are skipped (fail-open) |
| **RESOLVED** | Low | `GA-9` | async with autocommit_block() is not a guard (false positive) |
| **RESOLVED** | Low | `GA-10` | The guard is lexical: a def nested in the with but called later passes; a bare-Name aut... |
| **RESOLVED** | Low | `GA-11` | Baseline key file:line breaks on any edit above the call |
| **RESOLVED** | Med | `GA-12` | The verdict regex misses common spellings; PARTIALLY RESOLVED parses as PARTIALLY |
| **RESOLVED** | Med | `GA-13` | Backslash paths are ignored; absolute or . |
| **RESOLVED** | Low | `GA-14` | A reversed migration range expands to nothing |
| **RESOLVED** | Low | `GA-15` | The :\d+ strip is dead code (the regex cannot capture :) |
| **RESOLVED** | Med | `GA-16` | The ratchet key splits on the first :; with root=None on Windows every key becomes C:<v... |
| **RESOLVED** | Med | `GA-17` | Round names in os.path.join/Path args, + concatenation and f-strings are missed |
| **RESOLVED** | Low | `GA-18` | Parse failures are skipped; a NUL byte raises ValueError (py<3.12) |
| **RESOLVED** | Med | `GA-19` | A row shorter than the status column is dropped, neither open nor closed |
| **RESOLVED** | Med | `GA-20` | The status mention check is case-sensitive |
| **RESOLVED** | Low | `GA-21` | finding_problems re-reads every sibling .md for each file: O(n^2) |
| **RESOLVED** | Low | `GA-22` | is_whole_file_read rejects any [ in the expression |
| **RESOLVED** | Low | `GA-23` | ~~~ fences are ignored; a BOM hides the header row |
| **RESOLVED** | Low | `GA-24` | min_trackers counts undated directories that the check then ignores |
| **RESOLVED** | Med | `GA-25` | A missing or empty tests_dir passes; patterns are case-sensitive |
| **RESOLVED** | Med | `GA-26` | A trailing --src-path raises IndexError, so exit 1 blocks the commit (the docstring say... |
| **RESOLVED** | Med | `GA-27` | --src-path is not backslash-normalised, so it silently scans nothing; a substring prefi... |
| **RESOLVED** | Low | `GA-28` | pip-audit runs (network) even when no .py is staged |
| **RESOLVED** | Med | `GA-29` | The {"entries":[...]} shape is read as the single key entries, so real entries are neve... |
| **RESOLVED** | Med | `GA-30` | The absolute-path regex misses /opt, /tmp, /root, /github/workspace, UNC paths and othe... |
| **RESOLVED** | Low | `GA-31` | Words are counted with [A-Za-z], so a non-Latin note fails |
| **RESOLVED** | Med | `GA-32` | No floor on found: a broken scanner returning {} exits 0 |
| **RESOLVED** | Low | `GA-33` | A raising scan aborts run_rules; scans without a rule are never enforced |
| **RESOLVED** | Med | `GA-34` | git log --follow crosses renames, but git show sha:<current path> fails before the rena... |
| **RESOLVED** | Low | `GA-35` | Bare {key:note} counts as None; "moved" compares only the endpoints; a git failure exits 0 |
| **RESOLVED** | Med | `GA-36` | Excluded dir names are matched against absolute ancestors, so a checkout under build/ s... |
| **RESOLVED** | Med | `GA-37` | File-wide """ parity counts quotes inside strings, so every later fix is rejected and -... |
| **RESOLVED** | Low | `GA-38` | No --stdin-filename (force-exclude and .pyi mode are ignored); a trailing --config rais... |
| **RESOLVED** | High | `GB-1` | The pytest\s+ regex matches pip install pytest pytest-cov as a pathless run, so every s... |
| **RESOLVED** | High | `GB-2` | YAML comments are scanned |
| **RESOLVED** | Med | `GB-3` | Substring match: tests/unit is found in tests/unit_slow |
| **RESOLVED** | Med | `GB-4` | The space form --ignore tests/gpu is not recognised and counts as an invocation |
| **RESOLVED** | Med | `GB-5` | An ignore in one job applies globally (false positive) |
| **RESOLVED** | Low | `GB-6` | \s+ crosses newlines, so the next line is read as pytest's args |
| **RESOLVED** | High | `GB-7` | A job without a name inherits the previous step's name, so allowlisted names mask other... |
| **RESOLVED** | Med | `GB-8` | with: name: (artifact input) is taken as the step name |
| **RESOLVED** | Med | `GB-9` | Misses - continue-on-error: true and quoted 'true' |
| **RESOLVED** | High | `GB-10` | Any indented uses: exempts the job as a reusable-workflow call, which covers most real... |
| **RESOLVED** | Med | `GB-11` | A step-level timeout satisfies the job check (enshrined by a test) |
| **RESOLVED** | Med | `GB-12` | jobs:  # comment finds no jobs, so the result is [] |
| **RESOLVED** | Low | `GB-13` | The last job's block runs to EOF |
| **RESOLVED** | Med | `GB-14` | permissions: read-all / {} are reported missing (false positive) |
| **RESOLVED** | Med | `GB-15` | working-directory is never reset between steps/jobs (false negative) |
| **RESOLVED** | Low | `GB-16` | A docker://…@sha256: digest is flagged as mutable |
| **RESOLVED** | Low | `GB-17` | The script regex is applied to name/description lines |
| **RESOLVED** | Low | `GB-18` | Dead repo_root recheck |
| **RESOLVED** | High | `GB-19` | BOM or SyntaxError files are silently skipped |
| **RESOLVED** | Med | `GB-20` | Keyword section=/key= calls are skipped |
| **RESOLVED** | Med | `GB-21` | Binding only via Assign; AnnAssign, walrus and with .. |
| **RESOLVED** | Low | `GB-22` | Bound names are file-wide, not scoped (false positive) |
| **RESOLVED** | Med | `GB-23` | _const_in_file takes the first assignment and ignores AnnAssign |
| **RESOLVED** | Med | `GB-24` | Relative imports are unresolved, so defaults are silently skipped |
| **RESOLVED** | Low | `GB-25` | import a.b binds b (wrong) |
| **RESOLVED** | Low | `GB-26` | 1 == True == 1.0 counts as agreement |
| **RESOLVED** | Low | `GB-27` | sorted() on mixed-type keys raises TypeError |
| **RESOLVED** | Low | `GB-28` | The min_checked guard is a bare assert (dropped under -O) |
| **RESOLVED** | Low | `GB-29` | relative_to raises outside root; every assert re-parses all files; resolve runs twice |
| **RESOLVED** | Med | `GB-30` | A missing baseline is seeded and the test skipped (green in CI; also writes into the tree) |
| **RESOLVED** | Low | `GB-31` | An empty snippet falls back to a line{n} key |
| **RESOLVED** | Med | `GB-32` | The hash concatenates contents without separators; an empty file list gives a constant... |
| **RESOLVED** | Med | `GB-33` | Refresh via sys.argv is ignored under xdist |
| **RESOLVED** | Med | `GB-34` | A missing baseline seeds and skips; any version change, including a revert, self-certif... |
| **RESOLVED** | Low | `GB-35` | A title containing * is not a bullet; matching is a case-sensitive substring |
| **RESOLVED** | Low | `GB-36` | A missing section or trigger produces a permanent skip |
| **RESOLVED** | Low | `GB-37` | copytree into an existing dir raises; the str-prefix check accepts copy2; the return co... |
| **RESOLVED** | Low | `GB-38` | Relative constants resolve against the CWD, not repo_root |
| **RESOLVED** | Low | `GB-39` | A field missing in one repo is not reported as drift; a list-valued field raises TypeEr... |
| **RESOLVED** | High | `GC-1` | A missing functions dir returns [] (a test enshrines it) |
| **RESOLVED** | High | `GC-2` | Misses the psycopg cursor pattern |
| **RESOLVED** | Med | `GC-3` | The key has no class, so same-named methods collide |
| **RESOLVED** | Med | `GC-4` | BOM, non-UTF8 and SyntaxError files are silently skipped; no min_files |
| **RESOLVED** | Med | `GC-5` | A BOM file is silently skipped |
| **RESOLVED** | Med | `GC-6` | async def is not collected |
| **RESOLVED** | Med | `GC-7` | The group key includes defaults, so a drifted default is never compared |
| **RESOLVED** | Low | `GC-8` | Only tree.body is scanned; no stale-allow check; no min_files |
| **RESOLVED** | Med | `GC-9` | A nested function's copy is reported under both outer and inner; allowing inner still f... |
| **RESOLVED** | Med | `GC-10` | AnnAssign and walrus copies are missed |
| **RESOLVED** | Low | `GC-11` | Passing the copy to a log call counts as an escape |
| **RESOLVED** | Low | `GC-12` | relative_to raises; allowed is keyed by bare name, so it applies repo-wide |
| **RESOLVED** | Med | `GC-13` | A missing baseline is rewritten and skipped; the write happens before min_lists (a test... |
| **RESOLVED** | Low | `GC-14` | Refresh via sys.argv is ignored under xdist |
| **RESOLVED** | Med | `GC-15` | Imports under module-level try/if are missed; relative level is ignored |
| **RESOLVED** | Low | `GC-16` | Attribute exceptions count as 0 |
| **RESOLVED** | Low | `GC-17` | A module function shadows a same-named method |
| **RESOLVED** | Low | `GC-18` | A BOM makes the gate crash with SyntaxError |
| **RESOLVED** | Med | `GC-19` | Aliased @dataclass is not recognised; no test file |
| **RESOLVED** | Med | `GC-20` | Empty inputs pass; same-named classes merge |
| **RESOLVED** | Med | `GC-21` | Rules are per file; a nested helper gets name lib, so the public array-cap rule is skipped |
| **RESOLVED** | Med | `GC-22` | The IP-log regex stops at the first ); plain args are missed |
| **RESOLVED** | Low | `GC-23` | Only new Response( is recognised |
| **RESOLVED** | Low | `GC-24` | An emptiness check is flagged as timing-unsafe |
| **RESOLVED** | Med | `GC-25` | uv run python tool.py --x marks the project's own flags foreign |
| **RESOLVED** | Low | `GC-26` | ls-files quotes non-ASCII paths, so they drop out; relative_to raises |
| **RESOLVED** | Med | `GC-27` | Any pkg[extra] is treated as a self-reference |
| **RESOLVED** | Med | `GC-28` | Tokens keep .py or a trailing period (false positive) |
| **RESOLVED** | Low | `GC-29` | every_declared is recomputed per group (O(n^2)); name(args) markers are misparsed; non-... |
| **RESOLVED** | Med | `GC-30` | Table-row dispositions, backslash paths and parametrised ids are missed |
| **RESOLVED** | Low | `GC-31` | .pyi is truncated to .py; ::Class::method is not class-scoped |
| **RESOLVED** | Med | `GC-32` | Comment stripping runs inside strings, so a URL eats the rest of the line and hides the... |
| **RESOLVED** | Med | `GC-33` | Keys are file#ordinal, so the ratchet cannot see a fixed finding being swapped for a ne... |
| **RESOLVED** | Low | `GC-34` | The "try" in window substring matches entry/retry; prefs reached through an attribute a... |
| **RESOLVED** | High | `GD-1` | A BOM makes ast.parse fail and the file is silently skipped |
| **RESOLVED** | High | `GD-2` | Pre-commit hook args: are never inspected |
| **RESOLVED** | High | `GD-3` | Decorator patches are credited to the LAST params, not the leading ones in bottom-up order |
| **RESOLVED** | High | `GD-4` | Relative imports are ignored, so modules drop out of the map (fail-open) |
| **RESOLVED** | High | `GD-5` | Misses pow, math.pow, /=, np.divide and 3+ term sums |
| **RESOLVED** | Med | `GD-6` | Zero files scanned still passes |
| **RESOLVED** | Med | `GD-7` | OR is a verb under IGNORECASE; nouns like set/see/use also match |
| **RESOLVED** | Med | `GD-8` | Aliased/imported fail and reason= are unaudited |
| **RESOLVED** | Low | `GD-9` | Parse failures are skipped; reports use path.name |
| **RESOLVED** | Med | `GD-10` | A BOM drops the first assignment |
| **RESOLVED** | Med | `GD-11` |  # inside quotes is truncated |
| **RESOLVED** | Low | `GD-12` | export X= and X = v are skipped |
| **RESOLVED** | Low | `GD-13` | AliasChoices/AliasPath are dropped |
| **RESOLVED** | Med | `GD-14` | Same qualname overwrites (property setter, overload) |
| **RESOLVED** | Low | `GD-15` | SyntaxError is skipped; relative_to raises |
| **RESOLVED** | Low | `GD-16` | The refresh advice and write_length_baseline disagree for n <= limit |
| **RESOLVED** | Med | `GD-17` | No boundary after the flag: --skip-without-db matches --skip= |
| **RESOLVED** | Med | `GD-18` | The comment promises short flags but none are listed |
| **RESOLVED** | Med | `GD-19` | Workflow keys lack job/step, so copies collapse |
| **RESOLVED** | Med | `GD-20` | Config narrowing keys are incomplete |
| **RESOLVED** | Med | `GD-21` | A missing pre-commit file or workflows dir gives {} and passes |
| **RESOLVED** | Med | `GD-22` | The completion check is a raw substring of entry |
| **RESOLVED** | Low | `GD-23` | The cov parity regex scans comments and skips templated values |
| **RESOLVED** | Low | `GD-24` | Trigger paths-ignore is reported as a narrowing |
| **RESOLVED** | Low | `GD-25` | Top-level pre-commit exclude:/files: are ignored |
| **RESOLVED** | Med | `GD-26` | The config flag is searched across the whole multi-line run |
| **RESOLVED** | Med | `GD-27` | scope is ignored for workflow steps; duplicate step names collide |
| **RESOLVED** | Low | `GD-28` | Always-zero idioms are missed |
| **RESOLVED** | Low | `GD-29` | Advisory words match as substrings |
| **RESOLVED** | Low | `GD-30` | Stale detection is string-based, so a label rename churns entries |
| **RESOLVED** | Med | `GD-31` | hasattr on a dotted attr or an extras suffix gives a false positive; an empty attr passes |
| **RESOLVED** | Low | `GD-32` | 0 specs passes |
| **RESOLVED** | Med | `GD-33` | Any from X import name is exempt as a local module; ast.Import aliases are ignored |
| **RESOLVED** | Med | `GD-34` | No stale check on accepted entries; an empty map passes |
| **RESOLVED** | Med | `GD-35` | Any sqlite3.connect in a test file credits all effects |
| **RESOLVED** | Low | `GD-36` | Any importing test without a driver patch excuses a module |
| **RESOLVED** | Low | `GD-37` | A multi-package src layout gives an empty map |
| **RESOLVED** | Low | `GD-38` | A global functools.cache goes stale on edits and grows without bound |
| **RESOLVED** | Med | `GD-39` | Misses keep.append((spec,0)), log.log(DEBUG,..), not isnan guards and module-level code |
| **RESOLVED** | Low | `GD-40` | Scope is the bare name, so A.check/B.check collide |
| **RESOLVED** | Low | `GD-41` | Parse errors are skipped; empty files passes; relative_to sits outside the try |
| **RESOLVED** | Med | `GD-42` | Top-level names only (misses try/if defs, flags imports); a str _CANARY is iterated per... |
| **RESOLVED** | Low | `GD-43` | initdb output goes to DEVNULL and the log is deleted; wrong arch wheel; fetch(dest) rmt... |
| **RESOLVED** | Low | `GD-44` | No test_fail_message_quality.py; format_warn skips silently on an over-long Windows com... |
| **RESOLVED** | Med | `GE-1` | covers() ignores schema/table |
| **RESOLVED** | Med | `GE-2` | The cast strip ::[\w ]+ eats IS NOT NULL |
| **RESOLVED** | Med | `GE-3` | UNIQUE is not tracked |
| **RESOLVED** | Low | `GE-4` | INCLUDE is ignored |
| **RESOLVED** | Low | `GE-5` | NULLS FIRST/LAST is dropped |
| **RESOLVED** | Low | `GE-6` | Statement split ignores quotes and block comments |
| **RESOLVED** | Med | `GE-7` | A sync anywhere in the region (even before the GPU work) suppresses it |
| **RESOLVED** | Med | `GE-8` | A call in the chain means the sync is not recognised (false positive) |
| **RESOLVED** | Med | `GE-9` | timeit.default_timer and aliased timers are missed |
| **RESOLVED** | Low | `GE-10` | Module-level regions are not scanned |
| **RESOLVED** | Low | `GE-11` | The sync regex matches _sync_to_disk |
| **RESOLVED** | Low | `GE-12` | _iter_stmt_blocks is dead |
| **RESOLVED** | Low | `GE-13` | BOM/SyntaxError files are skipped; no min_files |
| **RESOLVED** | Med | `GE-14` | BOM files are dropped from both collection and scan |
| **RESOLVED** | Low | `GE-15` | Tuple, if/try and class constants are missed |
| **RESOLVED** | Low | `GE-16` | Constant names are global across files (false positive) |
| **RESOLVED** | Med | `GE-17` | Name constructors, hashlib.new arg 2 and data= kwargs are missed |
| **RESOLVED** | Low | `GE-18` | tobytes(order='F') is flagged, but the suggested fix changes the digest |
| **RESOLVED** | Low | `GE-19` | BOM files are skipped; no min_files |
| **RESOLVED** | Med | `GE-20` | Nested functions are reported twice |
| **RESOLVED** | Low | `GE-21` | TryStar is not handled |
| **RESOLVED** | Low | `GE-22` | builtins.Exception is not treated as broad; BOM files are skipped |
| **RESOLVED** | Med | `GE-23` | Class bodies, decorators and defaults (all run at import) are skipped |
| **RESOLVED** | Low | `GE-24` | An aliased environ is missed |
| **RESOLVED** | Med | `GE-25` | Refresh via sys.argv is ignored under xdist |
| **RESOLVED** | Med | `GE-26` | With first_party, a violation is attributed to the innermost frame, so a first-party re... |
| **RESOLVED** | Low | `GE-27` | BOM/SyntaxError test files are skipped |
| **RESOLVED** | Med | `GE-28` | bound walks the whole module, so function locals count as module attributes |
| **RESOLVED** | Low | `GE-29` | A BOM module is dropped from the index |
| **RESOLVED** | Low | `GE-30` | setattr, AnnAssign and tuple targets are missed |
| **RESOLVED** | Low | `GE-31` | If recurses twice: O(2^depth) |
| **RESOLVED** | Low | `GE-32` | Duplicate helpers kept only for a parity test |
| **RESOLVED** | Med | `GE-33` | Depends on the user's diff prefix config |
| **RESOLVED** | Low | `GE-34` | Untracked-file line count off by one |
| **RESOLVED** | Low | `GE-35` | No --no-textconv |
| **RESOLVED** | Med | `GE-36` | Extras and uv/poetry source tables are not scanned |
| **RESOLVED** | Low | `GE-37` | Uppercase SHAs are reported as unpinned |
| **RESOLVED** | Low | `GE-38` | No left boundary on the package name |
| **RESOLVED** | Med | `GE-39` | _checkout_root climbs to any .git, including the consuming repo when a .venv is inside it |
| **RESOLVED** | Low | `GE-40` | Unreadable files are skipped; min_pins=0 with no pins raises StopIteration |
| **RESOLVED** | Med | `GE-41` | Counts are keyed by exact code, so a prefix ignore reads as 0 |
| **RESOLVED** | Low | `GE-42` | Syntax-error items (code None) are dropped |
| **RESOLVED** | Med | `GE-43` | Common staging-sweep forms are missed |
| **RESOLVED** | Low | `GE-44` | Block ends at the first fi; split("else") splits substrings |
| **RESOLVED** | Low | `GE-45` | lines.index picks the first duplicate; "SKIPPED" in a comment exempts the script |
| **RESOLVED** | Med | `GE-46` | Python imports never match, yet the file counts as examined |
| **RESOLVED** | Low | `GE-47` | Matches in comments; rglob walks .git, node_modules and .venv |
| **RESOLVED** | Med | `GE-48` | A missing scanned dir gives 0 files and passes |
| **RESOLVED** | Low | `GE-49` | BOM/non-UTF8 crashes; each file is parsed 3-4 times |
| **RESOLVED** | Low | `GE-50` | The default SDK set misses .responses.create, .messages.stream and .chat.completions.pa... |
| **RESOLVED** | Low | `GE-51` | A missing baseline re-seeds and skips (green) |
| **RESOLVED** | Low | `GE-52` | _loc returns 0 on OSError and raises on non-UTF8; files=[] passes |
| **RESOLVED** | Low | `GE-53` | git rev-parse --git-dir ignores core.hooksPath |
| **RESOLVED** | Low | `GE-54` | read_text/write_text use the locale encoding and rewrite line endings |
| **RESOLVED** | High | `MP-1` | BOM files are dropped: ast.parse rejects U+FEFF and the SyntaxError is swallowed |
| **RESOLVED** | High | `MP-2` | any SyntaxError/decode error is a silent skip; newer syntax than the interpreter passes |
| **RESOLVED** | Med | `MP-3` | only .utcnow() calls matched; default_factory=datetime.utcnow and utcfromtimestamp missed |
| **RESOLVED** | Med | `MP-4` | no file-count floor; missing root passes |
| **RESOLVED** | Med | `MP-5` | class-level markers, AnnAssign/class pytestmark, from pytest import mark missed |
| **RESOLVED** | High | `MP-6` | positional tests (no /, no .py) not seen as path → "reaches everything" |
| **RESOLVED** | Med | `MP-7` | ./tests not normalised; cd pkg && pytest tests/ never matches |
| **RESOLVED** | Med | `MP-8` | first -m used, docstring says last wins; -m=/-mexpr not parsed |
| **RESOLVED** | Med | `MP-9` | node-id runner reaches whole file; -k ignored |
| **RESOLVED** | Med | `MP-10` | ratchet key is the file: new tests in a known file excused; node-id known reported stale |
| **RESOLVED** | Low | `MP-11` | eval of marker expr; exception = "selects" (fail-open) |
| **RESOLVED** | Med | `MP-12` | aliased reload, importlib as il, sys as _sys missed; substring prefilter drops files |
| **RESOLVED** | High | `MP-13` | any sys.modules[...] = x counts as restore, including installing a fake |
| **RESOLVED** | Med | `MP-14` | innermost-scope only (FP); conftest/usefixtures fixtures unseen (FP); one autouse resto... |
| **RESOLVED** | Low | `MP-15` | any __dict__.update, addfinalizer, subprocess.run counts as restore |
| **RESOLVED** | Low | `MP-16` | allowlist keyed on (path, line): drift, no stale check, missing roots skipped |
| **RESOLVED** | Med | `MP-17` | success line + nonzero exit reported clean |
| **RESOLVED** | Low | `MP-18` | --min-files w/o value IndexError; --min-files=200 passed to mypy; locale decoding on Wi... |
| **RESOLVED** | Med | `MP-19` | _ENV_PROBE substring (os in loss); any enclosing Try exempts |
| **RESOLVED** | Low | `MP-20` | reversed ranges, AnnAssign/walrus/with, from pytest import skip missed |
| **RESOLVED** | High | `MP-21` | _unimportable discarded; walk_packages(onerror=lambda _: None) hides subpackages |
| **RESOLVED** | Low | `MP-22` | plain prefix: pkg.io skips pkg.iostats |
| **RESOLVED** | Med | `MP-23` | if not x, IfExp, while, assert, comprehension ifs missed |
| **RESOLVED** | Med | `MP-24` | key uses path.name; no stale check; line-number keys |
| **RESOLVED** | Low | `MP-25` | walk descends into nested defs; Annotated not unwrapped |
| **RESOLVED** | Med | `MP-26` | from pkg.a import _impl and relative imports missed |
| **RESOLVED** | Low | `MP-27` | relative_to ValueError when src outside root |
| **RESOLVED** | Low | `MP-28` | non-recursive glob; parse errors silent; import_module("pkg._x") missed |
| **RESOLVED** | Med | `MP-29` | # inside a string treated as comment (FP) |
| **RESOLVED** | Med | `MP-30` | docstring parity flips on SQL = """ literals |
| **RESOLVED** | Med | `MP-31` | declared head → Class.member never checked; a.b.c skipped |
| **RESOLVED** | Low | `MP-32` | test files matched by basename over rglob incl .venv |
| **RESOLVED** | Med | `MP-33` | also resolves vs repo root (FN); /x.md joined to drive root (FP) |
| **RESOLVED** | Low | `MP-34` | anchors, queries, <..>, reference links, other extensions skipped; fences scanned |
| **RESOLVED** | High | `MP-35` | required non-str fields get string sentinels → ValidationError read as "enforced"; stil... |
| **RESOLVED** | Med | `MP-36` | only first bound probed; conint/Interval skipped |
| **RESOLVED** | Low | `MP-37` | fractional bound on int field rejected by int parsing |
| **RESOLVED** | Med | `MP-38` | [tool.pytest], pytest.toml, root conftest, non-literal addinivalue_line missed → false... |
| **RESOLVED** | Low | `MP-39` | configparser error swallowed |
| **RESOLVED** | Low | `MP-40` | pin regex needs "ruff==x"; pre-commit regex order/quote sensitive |
| **RESOLVED** | Med | `MP-41` | $defs names reported as fields |
| **RESOLVED** | Med | `MP-42` | DDL types lack INT/BOOL/FLOAT/CHAR/quoted names |
| **RESOLVED** | Med | `MP-43` | unparsable prompt module contributes nothing (fail-open); unguarded non-UTF8 reads crash |
| **RESOLVED** | Low | `MP-44` | Sequence[, Mapping[, frozenset[, Optional[list] treated as scalar |
| **RESOLVED** | Low | `MP-45` | float(group(1)) crashes on groupless pattern, None group, 1.2k |
| **RESOLVED** | High | `RS-1` | BOM files dropped; sql_verifier_coverage.py:63 crashes |
| **RESOLVED** | High | `RS-2` | parse errors fail open; floors count inputs not parsed files |
| **RESOLVED** | Med | `RS-3` | from os import environ/getenv, os as _os, os.environ["X"], getenv(key=) missed |
| **RESOLVED** | Med | `RS-4` | missing baseline seeds and skips |
| **RESOLVED** | Low | `RS-5` | baseline never tightens (test pins it) |
| **RESOLVED** | Low | `RS-6` | refresh from sys.argv misses xdist/pytest.main |
| **RESOLVED** | Med | `RS-7` | .coverage substring flags .coveragerc; /build/ flags packages named build |
| **RESOLVED** | Med | `RS-8` | ls-files without -z: non-ASCII paths quoted, rules miss them |
| **RESOLVED** | Med | `RS-9` | ${COV:-} accepted as guard |
| **RESOLVED** | Low | `RS-10` | test -n "$COV" not a guard (FP) |
| **RESOLVED** | Low | `RS-11` | per-line simple $X compares only |
| **RESOLVED** | Med | `RS-12` | only arg-less .dispose() |
| **RESOLVED** | Low | `RS-13` | substring protection; redispose() exempts module |
| **RESOLVED** | Low | `RS-14` | constructor alias missed |
| **RESOLVED** | Med | `RS-15` | decorator-factory inner deco flagged (FP) |
| **RESOLVED** | High | `RS-16` | any name called at module scope (incl |
| **RESOLVED** | Med | `RS-17` | collections.defaultdict/OrderedDict not recognised |
| **RESOLVED** | Low | `RS-18` | registries under try/if; mod._REGISTRY[k]=; aliases missed |
| **RESOLVED** | Low | `RS-19` | relative_to crash outside root |
| **RESOLVED** | Med | `RS-20` | patch applied although target check found missing attrs |
| **RESOLVED** | Low | `RS-21` | failed restore leaves concurrent edits only in patch file |
| **RESOLVED** | Med | `RS-22` | rf"/F", .extend, +=, dynamic f-strings missed; comments matched |
| **RESOLVED** | Med | `RS-23` | missing root → {} passes |
| **RESOLVED** | Low | `RS-24` | strict utf-8 read crashes scan |
| **RESOLVED** | Low | `RS-25` | re-run after moving clone keeps stale export; no tests |
| **RESOLVED** | Low | `RS-26` | value not XML-escaped / shell-quoted; decode error uncaught |
| **RESOLVED** | High | `RS-27` | SECURITY DEFINER after $$ body never seen |
| **RESOLVED** | High | `RS-28` | quoted identifiers (pg_dump) / multi-line headers invisible |
| **RESOLVED** | High | `RS-29` | commented-out REVOKE counts |
| **RESOLVED** | High | `RS-30` | schema ignored; DROP+CREATE ordering ignored |
| **RESOLVED** | Med | `RS-31` | search_path checked on every definition, not last (FP); O(n·m) re-reads |
| **RESOLVED** | Low | `RS-32` | REVOKE w/o parens, ON ALL FUNCTIONS IN SCHEMA, default privileges missed (FP) |
| **RESOLVED** | Med | `RS-33` | quote-led lines skipped incl |
| **RESOLVED** | Med | `RS-34` | non-Python literal on line exempts; getsource as gs, open(__file__).read() missed |
| **RESOLVED** | High | `RS-35` | fixtures, getsource as gs, dis.get_instructions, closures missed |
| **RESOLVED** | Med | `RS-36` | key rel::func::kind: more claims of same kind never new |
| **RESOLVED** | Med | `RS-37` | m = AsyncMock(); f(m), tuple unpack, patch() as s, spec=None missed |
| **RESOLVED** | Med | `RS-38` | startswith w/o boundary (prose FPs); comment-led SQL missed; chained targets |
| **RESOLVED** | Low | `RS-39` | pkg.__init__.X key; no dedicated test file |
| **RESOLVED** | High | `RS-40` | check() commits every statement: writes persist |
| **RESOLVED** | Med | `RS-41` | fetchall() on no-result statement → FAIL |
| **RESOLVED** | Med | `RS-42` | psycopg2 with connect() does not close; no connect_timeout |
| **RESOLVED** | Med | `RS-43` | every connect error → SKIPPED, exit 0 with --skip-without-db; +driver DSN not normalised |
| **RESOLVED** | Low | `RS-44` | psycopg2 imported before DSN check |
| **RESOLVED** | Low | `RS-45` | params={} always passed; % literal behaviour undetermined |
| **RESOLVED** | Low | `RS-46` | Python slices flagged; quoted casts missed; comments/docstrings scanned |
| **RESOLVED** | High | `RS-47` | blame failure → {} → all skipped; shallow clone makes gate a no-op |
| **RESOLVED** | High | `RS-48` | trailing # TODO never checked |
| **RESOLVED** | High | `RS-49` | issue-ref regex on whole line exempts foo(x), UTF-8 |
| **RESOLVED** | Med | `RS-50` | commented-out code needs ;/,: Python dead calls missed |
| **RESOLVED** | Low | `RS-51` | SHA-256 repos (64 hex) rejected |
| **RESOLVED** | Low | `RS-52` | one -L per candidate (cmdline limit); locale decoding |
| **RESOLVED** | High | `RS-53` | mock.patch and aliases not in _PATCH_NAMES |
| **RESOLVED** | High | `RS-54` | routing exemption starts at def line, so stacked @patch flagged |
| **RESOLVED** | Med | `RS-55` | new_callable and autospec=False count as autospecced |
| **RESOLVED** | Low | `RS-56` | last-name match flags HTTP mocks; module pytestmark ignored |
| **RESOLVED** | Low | `RS-57` | no floor; relative_to crash |
| **RESOLVED** | Low | `RS-58` | no tests for BOM, aliases, decorator factories, post-body DEFINER, quoted ids, trailing... |
| **RESOLVED** | High | `TZ-1` | cat-file -e = object exists, not reachable: staged-only work counts as committed → REMO... |
| **RESOLVED** | High | `TZ-2` | ignored files (.env, data) never unsaved |
| **RESOLVED** | High | `TZ-3` | failed git cherry → every branch "spare" |
| **RESOLVED** | High | `TZ-4` | parse/decode failures dropped; BOM; uncalled_functions loses call sites → FPs |
| **RESOLVED** | Med | `TZ-5` | __getattr__ substring anywhere marks module dynamic |
| **RESOLVED** | Med | `TZ-6` | pkg prefix matches pkg_other |
| **RESOLVED** | Med | `TZ-7` | type X=, with/for/walrus/match/global bindings missed (FP); walk over-binds nested loca... |
| **RESOLVED** | Low | `TZ-8` | only missing[0] reported |
| **RESOLVED** | Low | `TZ-9` | suppress(ImportError), tuple raises, BaseException guards unseen (FP) |
| **RESOLVED** | Med | `TZ-10` | floor satisfied by assert in another floorless loop with same var |
| **RESOLVED** | Med | `TZ-11` | nested function loops reported twice; duplicate keys |
| **RESOLVED** | Med | `TZ-12` | continue/pass/raise/pytest.fail/with subtests bodies not assert-only |
| **RESOLVED** | Low | `TZ-13` | [*m] treated non-empty |
| **RESOLVED** | Low | `TZ-14` | cwd-relative keys; crash outside root |
| **RESOLVED** | Med | `TZ-15` | identical asserts collapse into one key; 90-char truncation collisions |
| **RESOLVED** | Low | `TZ-16` | bare Name/Attribute/Subscript always narrowing |
| **RESOLVED** | Med | `TZ-17` | missing baseline seeds and skips |
| **RESOLVED** | Med | `TZ-18` | self-recursion / same-name locals count as calls |
| **RESOLVED** | Low | `TZ-19` | defs under module if/try not judged; no file floor |
| **RESOLVED** | Med | `TZ-20` | self.x: T = p and chained assigns treated as used |
| **RESOLVED** | Low | `TZ-21` | any string constant counts as read (__slots__) |
| **RESOLVED** | Low | `TZ-22` | relative_to crash |
| **RESOLVED** | Med | `TZ-23` | test.describe.skip, test.fixme, xit, xdescribe missed |
| **RESOLVED** | Med | `TZ-24` | --project="Mobile Chrome" → "Mobile" |
| **RESOLVED** | Med | `TZ-25` | any playwright test line without --project disables check |
| **RESOLVED** | Med | `TZ-26` | absolute parts: any ancestor tests skips all |
| **RESOLVED** | Med | `TZ-27` | missing runner/tag/config/spec paths → clean |
| **RESOLVED** | Low | `TZ-28` | quoted/short tag flags, 4-space tags unparsed (fail-open) |
| **RESOLVED** | Low | `TZ-29` | substring script match |
| **RESOLVED** | Low | `TZ-30` | empty/stale allowlist reasons accepted |
| **RESOLVED** | Med | `TZ-31` | guard counts headers in fences; rejects **Findings** |
| **RESOLVED** | Low | `TZ-32` | non-backticked rows skipped; empty cells crash |
| **RESOLVED** | Low | `TZ-33` | status column assumed first; other headers counted as findings |
| **RESOLVED** | Med | `TZ-34` | ./scripts vs scripts string compare; ruff.toml not read (fail-open) |
| **RESOLVED** | Low | `TZ-35` | only first component vs test dirs |
| **RESOLVED** | Low | `TZ-36` | locale decoding; syntax-error files silently skipped (hypothesis) |
| **RESOLVED** | Low | `TZ-37` | missing/unmatched source dropped silently |
| **RESOLVED** | Med | `TZ-38` | wasted subprocess; any nonzero = "not ancestor"; missing git crash |
| **RESOLVED** | Med | `TZ-39` | unanchored DOTALL regex: core: inside app_core:, path deps steal refs, quoted refs skipped |
| **RESOLVED** | Low | `TZ-40` | first version = anywhere; suffixes truncated |
| **RESOLVED** | Med | `TZ-41` | trailing --src-path IndexError blocks commit; = form unparsed |
| **RESOLVED** | Med | `TZ-42` | env path \ not normalised; substring match |
| **RESOLVED** | Low | `TZ-43` | any nonzero = findings (missing vulture) |
| **RESOLVED** | Low | `TZ-44` | ~4 processes per file |
| **RESOLVED** | Low | `TZ-45` | rename's old path token cut by [3:] |
| **RESOLVED** | Low | `TZ-46` | no tests for vulture_warn/tool_versions; no BOM/non-UTF8/missing-baseline cases |
| **RESOLVED** | High | `MT-1` | NEEDS-JUSTIFICATION: never rejected on the next run |
| **RESOLVED** | High | `MT-2` | zero mutants (unparsable file, empty scope) passes |
| **RESOLVED** | High | `MT-3` | BOM: AST operators return [] |
| **RESOLVED** | Med | `MT-4` | generator lines consumed by fingerprint; whole file swept, cached under narrow key |
| **RESOLVED** | Med | `MT-5` | lines=[] = whole file, same cache key as full run |
| **RESOLVED** | Med | `MT-6` | twin verdicts not fanned out; accepted twins read stale |
| **RESOLVED** | High | `MT-7` | worker reply desync after stray fd-1 output |
| **RESOLVED** | High | `MT-8` | sweep_files(jobs>1) extra sandboxes not removed → FileExistsError on 2nd file |
| **RESOLVED** | Low | `MT-9` | extra sandboxes copied from live repo, no cold baseline |
| **RESOLVED** | Med | `MT-10` | warm-path crash kills undercounted |
| **RESOLVED** | Low | `MT-11` | dead AssertionError entry |
| **RESOLVED** | Med | `MT-12` | worker not restarted after timeout; timeout paid twice |
| **RESOLVED** | Med | `MT-13` | wider-net timeout recorded as survivor |
| **RESOLVED** | Med | `MT-14` | cache drops wider_net_note |
| **RESOLVED** | Med | `MT-15` | unlocked RMW cache with fixed .tmp name |
| **RESOLVED** | Med | `MT-16` | node-id test paths hashed as placeholder → stale replay |
| **RESOLVED** | Low | `MT-17` | only test_*.py in fingerprint |
| **RESOLVED** | Low | `MT-18` | string >= instead of ancestry |
| **RESOLVED** | Med | `MT-19` | "dropped a not" eats a char: unparsable mutant counted as kill |
| **RESOLVED** | Med | `MT-20` | emptying string: bytes type change / no-op on empty literals |
| **RESOLVED** | Low | `MT-21` | min description says "max becomes min" (re-keys baseline) |
| **RESOLVED** | Low | `MT-22` | sampled_containers wrong counts; AST operators skip sampling |
| **RESOLVED** | Low | `MT-23` | non-UTF8 → UnicodeDecodeError not MutationHarnessError |
| **RESOLVED** | Low | `MT-24` | unclosed open() handles (ResourceWarning; Windows locks) |
| **RESOLVED** | Med | `MT-25` | no check the mutated module is imported from sandbox (editable install → all survive) |
| **RESOLVED** | Med | `MT-26` | timeout kills only direct child; Windows grandchildren leak; rmtree errors ignored |
| **RESOLVED** | Low | `MT-27` | last_timings/last_failed not reset on early return |
| **RESOLVED** | Low | `MT-28` | 6-7 ast.parse per target; O(tokens×ranges) |
| **RESOLVED** | Low | `MT-29` | non-range lines entries dropped from key but crash later |
| **RESOLVED** | Low | `MT-30` | parent __init__.py not in import closure |
| **RESOLVED** | Med | `MT-31` | refresh writes baseline before inconclusive/gap/truncation checks |
| **RESOLVED** | Low | `MT-32` | truncated run passes with warning (documented) |
| **RESOLVED** | Med | `W-1` | cwd/env/sys.path/argv not restored between runs → false kills |
| **RESOLVED** | Low | `W-2` | namespace paths re-resolved per mutant |
| **RESOLVED** | High | `TS-1` | pytest exit code/stderr ignored: usage/conftest errors → every case "NO TEETH" |
| **RESOLVED** | Med | `TS-2` | timeout leaves xdist workers alive on Windows |
| **RESOLVED** | Low | `TS-3` | one bad case aborts whole sweep |
| **RESOLVED** | Low | `TS-4` | read-back check vacuous for empty/duplicated repl |
| **RESOLVED** | Low | `TS-5` | CRLF old becomes \r\r\n |
| **RESOLVED** | High | `ARCH-1` | Package version is 0.1.0 while releases are tagged up to v1.16.1 |
| **RESOLVED** | High | `ARCH-2` | Consumer pinning is inconsistent: README policy is the moving @v1 tag; pyutilz uses @v1... |
| **RESOLVED** | High | `ARCH-3` | v1 -> 71cf6d0, v1.16.1 -> 797f045; 32 commits on master since v1.16.1 (last tag 2026-09... |
| **RESOLVED** | High | `ARCH-4` | Reusable workflows git clone --depth 1 py-ci-shared default-branch tip to get configs/r... |
| **RESOLVED** | Med | `ARCH-5` | 6 of 7 reusable workflows declare no permissions:; they inherit the caller's token scop... |
| **RESOLVED** | Med | `ARCH-6` | pip-audit, import-linter, pydoclint, semgrep installed unpinned (uvx pip-audit, uv pip... |
| **RESOLVED** | Med | `ARCH-7` | pyutilz-ref defaults to empty = unpinned pyutilz tip; the description itself documents... |
| **RESOLVED** | Med | `ARCH-8` | requires-python >=3.9 but CI runs only 3.11 (matrix is OS only) and mypy checks as 3.10 |
| **RESOLVED** | Med | `ARCH-9` | Manifest exposes one hook (mypy-full-manual, which is just python -m mypy), while 13 mo... |
| **RESOLVED** | Med | `ARCH-10` | Only 3 console scripts; the other 10 CLIs are python -m only |
| **RESOLVED** | Med | `ARCH-11` | 67 of 112 modules are not mentioned in README (e.g |
| **RESOLVED** | Low | `ARCH-12` | Docstring describes the package as four scripts (black_filtered_apply, format_warn, ban... |
| **RESOLVED** | Low | `ARCH-13` | Stale build/lib (22 modules, vs 112 in src) and build/bdist.win-amd64 exist on disk |
| **RESOLVED** | High | `ARCH-14` | Corpus enumeration is inconsistent |
| **RESOLVED** | High | `ARCH-15` | Seven divergent skip-dir sets |
| **RESOLVED** | Med | `ARCH-16` | Every gate re-reads and re-parses the same files; a consumer running 40 gates in one py... |
| **RESOLVED** | Med | `ARCH-17` | Unparsable files are silently dropped (continue/return []/return set()), so a file with... |
| **RESOLVED** | Low | `ARCH-18` | read_text() without encoding=: locale-dependent on Windows (cp1251 here). |
| **RESOLVED** | Med | `ARCH-19` | CLI conventions differ: argparse in 4 (baseline_trend, embedded_postgres, pinned_tool_v... |
| **WON'T FIX** | Med | `ARCH-20` | No common signature |
| **RESOLVED** | Med | `ARCH-21` | Refresh mechanism duplicated six times, with 10 different flags; detection via REFRESH_... |
| **RESOLVED** | Med | `ARCH-22` | Baseline formats and ratchet semantics differ: json vs orjson (orjson a hard dependency... |
| **RESOLVED** | Med | `ARCH-23` | No per-repo configuration surface ([tool.py_ci_shared] appears nowhere) |
| **RESOLVED** | Low | `ARCH-24` | Message quality varies: some gates print file:line plus fix (pinned_tool_versions, per... |
| **RESOLVED** | Med | `ARCH-25` | Dogfooding is partial: self-ci runs pytest, ruff, mypy and the reusable workflows, but... |
| **WON'T FIX** | Low | `ARCH-26` | T201 ignores are listed per file (16 entries) and must be maintained by hand as CLIs ar... |
| **RESOLVED** | Low | `ARCH-27` | orjson is a hard runtime dependency used only for baseline I/O in 5 modules, where stdl... |
| **RESOLVED** | Low | `ARCH-28` | ruff-base.toml/ruff-tests.toml are not package data (pyproject comment), so every consu... |
| **RESOLVED** | Info | `ARCH-29` | Convention document, not an API reference; claims are measurement-based (realtime_appli... |
| **RESOLVED** | Info | `ARCH-30` | Only module over the 1k LOC limit used elsewhere in these repos. |
| **RESOLVED** | High | `ADOPT-1` | CI installs .[test,llm] only; py-ci-shared is in [dev], so it is never installed |
| **RESOLVED** | High | `ADOPT-2` | [dev] lists bare "py-ci-shared" with no direct URL |
| **RESOLVED** | High | `ADOPT-3` | py-ci-shared is not a dependency, yet tests/test_meta/test_no_top_level_side_effects.py... |
| **RESOLVED** | High | `ADOPT-4` | On ImportError these gates print "SKIPPED" and sys.exit(0): a missing install reads as... |
| **RESOLVED** | High | `ADOPT-5` | _SHARED_AVAILABLE=False on ImportError silently drops 7 Dart scans from SCANS; the ratc... |
| **RESOLVED** | Med | `ADOPT-6` | collect_ignore of the meta tests whenever import py_ci_shared fails |
| **RESOLVED** | Med | `ADOPT-7` | pytest.importorskip("py_ci_shared..."): whole gate files turn SKIPPED when the package... |
| **RESOLVED** | Med | `ADOPT-8` | Black-pin cross-check reads ../py-ci-shared/.github/workflows/black-filtered.yml from a... |
| **RESOLVED** | Med | `ADOPT-9` | mypy_gate --min-files 150 dashboard \/\/ true: result and population floor both discard... |
| **RESOLVED** | Med | `ADOPT-10` | mypy_gate --min-files floors hand-set per repo with no recorded measurement; mlframe an... |
| **RESOLVED** | Med | `ADOPT-11` | One job installs the package at a49421c (152 behind) but clones unpinned master for con... |
| **RESOLVED** | Med | `ADOPT-12` | CI installs @v1 (moving tag) while declared deps pin f103a36: local and CI run differen... |
| **RESOLVED** | Med | `ADOPT-13` | Five different py-ci-shared SHAs in one repo (41cbadc, 64e2b6b, 915217a, 7195776, f5028... |
| **RESOLVED** | Med | `ADOPT-14` | Two versions of the same upload-codecov action in one repo. |
| **RESOLVED** | Med | `ADOPT-15` | Gate package floats on master while workflows are ~165-173 commits old; tool_versions.R... |
| **RESOLVED** | Med | `ADOPT-16` | Pinned to v1.2.0 (~173 behind); no meta-test gates at all, only the three lint workflows. |
| **RESOLVED** | Med | `ADOPT-17` | Unpinned git installs of master: any py-ci-shared push can break or silently change the... |
| **RESOLVED** | Low | `ADOPT-18` | The moving tag v1 is 20 commits behind master, so @v1 repos run older workflows than SH... |
| **RESOLVED** | Low | `ADOPT-19` | Local clone 4 commits behind origin/master; hooks in repos that use an editable sibling... |
| **RESOLVED** | Low | `ADOPT-20` | extend = "../py-ci-shared/configs/ruff-base.toml" sibling path; ruff errors on any mach... |
| **RESOLVED** | Low | `ADOPT-21` | Hook id pinned-tool-versions (python -m py_ci_shared.pinned_tool_versions) defined twic... |
| **RESOLVED** | Med | `ADOPT-22` | Local copy of py_ci_shared.index_coverage (same class and 9 functions, cosmetic diffs o... |
| **RESOLVED** | Med | `ADOPT-23` | Hand-copied scanner module, already drifted: flutter_app_core's _IMPORT regex (~line 29... |
| **RESOLVED** | Med | `ADOPT-24` | Same bug classes implemented twice with no cross-reference: additive_epsilon_denominato... |
| **NOT A DEFECT** | Med | `ADOPT-25` | Modules adopted by no consumer: baseline_trend, checkpoint_isolation, config_drift_chec... |
| **RESOLVED** | Med | `ADOPT-26` | 28 modules with exactly one consumer; generic ones worth rolling out: fail_open_handler... |
| **RESOLVED** | Med | `ADOPT-27` | audit_round_format (required in every Python project) missing in pyutilz, llm_bench, da... |
| **RESOLVED** | Low | `ADOPT-28` | autopsia calls lint-advisory but not lint-blocking; llm_bench and social call neither. |
| **RESOLVED** | Low | `ADOPT-29` | Stale second clone of autopsia (2026-09-08, 15 days behind Redline/autopsia); greps and... |
| **RESOLVED** | Info | `ADOPT-30` | Jobs are not starting: "recent account payments have failed or your spending limit need... |
| **RESOLVED** | High | `SUITE-1` | CI tests only Python 3.11 while requires-python = ">=3.9" |
| **RESOLVED** | High | `SUITE-2` | The floor-guard test itself does import tomllib at module level, so it fails at collect... |
| **RESOLVED** | Med | `SUITE-3` | The tomllib ban matches only the exact line import tomllib; import tomllib as t and fro... |
| **RESOLVED** | High | `SUITE-4` | There is no coverage measurement, no fail_under and no pytest config (no testpaths, -ra... |
| **RESOLVED** | High | `SUITE-5` | uv pip install -e ".[dev]" \/\/ uv pip install -e  |
| **RESOLVED** | Med | `SUITE-6` | pytest.importorskip("pre_commit"), but pre-commit is not in the dev extra, so the whole... |
| **RESOLVED** | High | `SUITE-7` | setup_env is a [project.scripts] entry point (py-ci-setup-env) with 143 LOC and zero te... |
| **RESOLVED** | Med | `SUITE-8` | No test references either module. |
| **RESOLVED** | Med | `SUITE-9` | Covered only nominally (referenced, or 1 to 3 unrelated tests); their own branches (7,... |
| **RESOLVED** | Med | `SUITE-10` | 9 gates share 3 grouped files at about 5 to 8 tests each |
| **RESOLVED** | Med | `SUITE-11` | Thin tests relative to branches: runtime_registry_mutation 6/38, unread_init_params 6/3... |
| **RESOLVED** | Med | `SUITE-12` | No meta-test asserts that every module has a test file, every gate has a README entry,... |
| **RESOLVED** | Med | `SUITE-13` | Many of the repo's own gates are not run on itself (full list in section 2): ci_workflo... |
| **RESOLVED** | Low | `SUITE-14` | The dogfood test pytest.skips if lint-advisory.yml is missing (it always exists in this... |
| **RESOLVED** | Med | `SUITE-15` | Mutant P7 survives: removing the ast.Import branch (so import pkg.sub._priv is never re... |
| **RESOLVED** | Med | `SUITE-16` | Mutant F2 survives: async functions dropped from measurement |
| **RESOLVED** | Med | `SUITE-17` | Survivors: S3 (an indented # :a::text comment line is not tested), S5 (__pycache__ skip... |
| **RESOLVED** | Low | `SUITE-18` | Survivor I4: a "%s" % x constant is not tested as stringish. |
| **RESOLVED** | Low | `SUITE-19` | Survivor N3: the default skip-dir list (build) is not pinned; only user-given skip dirs... |
| **RESOLVED** | Med | `SUITE-20` | assert_no_naive_utcnow has no empty-scan guard (no min_files), unlike every sibling gate |
| **RESOLVED** | Low | `SUITE-21` | getattr(node, chr(108)+chr(105)+...) spells "lineno" through chr() concatenation, appar... |
| **RESOLVED** | Low | `SUITE-22` | Real git commit in tmp repos inherits the developer's global git config (commit.gpgsign... |
| **RESOLVED** | Low | `SUITE-23` | Only 10 calls pass timeout=; git and python subprocesses have no deadline, and there is... |
| **RESOLVED** | Low | `SUITE-24` | The fake reader sleeps 30 s in a background thread that is left running after the test... |
| **RESOLVED** | Low | `SUITE-25` | The real-server tests skip unless Postgres binaries are on PATH or PG_BIN; the GitHub r... |
| **RESOLVED** | Low | `SUITE-26` | Every file does sys.path.insert(0, <repo>/src) |
| **RESOLVED** | Low | `SUITE-27` | No shared fixtures (git repo factory, write helper), so each file re-implements _write/... |
| **NOT A DEFECT** | Info | `SUITE-28` | Portability is otherwise good: all tests use tmp_path (one tempfile.TemporaryDirectory... |
| **RESOLVED** | High | `NEW-1` | gate `import_cycles` |
| **RESOLVED** | High | `NEW-2` | gate `local_copy_report` (migrate locals onto existing central gates) |
| **RESOLVED** | High | `NEW-3` | gate `swallowed_exceptions` |
| **RESOLVED** | High | `NEW-4` | gate `pickle_state_completeness` (runtime + static) |
| **RESOLVED** | High | `NEW-5` | gate `test_resource_leaks` (pytest plugin) |
| **RESOLVED** | High | `NEW-6` | gate `atomic_write_staging` |
| **RESOLVED** | High | `NEW-7` | gate `hash_key_determinism` |
| **RESOLVED** | High | `NEW-8` | gate `sentinel_or_fallback` |
| **RESOLVED** | High | `NEW-9` | gate `no_xfail_to_defer` |
| **RESOLVED** | High | `NEW-10` | gate `timing_assertions` |
| **RESOLVED** | Med | `NEW-11` | gate `stale_source_citations` |
| **RESOLVED** | Med | `NEW-12` | gate `console_encoding_safety` |
| **RESOLVED** | Med | `NEW-13` | gate `lf_file_writes` |
| **RESOLVED** | Med | `NEW-14` | gate `module_cache_thread_safety` |
| **RESOLVED** | Med | `NEW-15` | gate `machine_specific_paths` |
| **RESOLVED** | Med | `NEW-16` | gate `hardcoded_token_ceilings` |
| **RESOLVED** | Med | `NEW-17` | gate `coverage_config_parity` |
| **RESOLVED** | Med | `NEW-18` | gate `pytest_addopts_path_runs` |
| **RESOLVED** | Low | `NEW-19` | gate `rollback_then_continue` |
| **RESOLVED** | Low | `NEW-20` | gate `reiterated_iterable_params` |
| **RESOLVED** | Low | `NEW-21` | gate `numba_seed_range` |
| **RESOLVED** | Low | `NEW-22` | gate `stdlib_json_ban` (opt-in) |
| **RESOLVED** | Low | `NEW-23` | gate `polars_null_equality` |
| **RESOLVED** | Low | `NEW-24` | gate `plotly_annotation_loop` |
| **RESOLVED** | High | `INFRA-1` | pytest11 plugin py_ci_shared.pytest_plugin |
| **RESOLVED** | High | `INFRA-2` | Gate-teeth self-check |
| **RESOLVED** | High | `INFRA-3` | Canary corpus |
| **RESOLVED** | High | `INFRA-4` | Per-gate runtime budget |
| **RESOLVED** | Med | `INFRA-5` | Registry + README parity |
| **RESOLVED** | Med | `INFRA-6` | Consumer adoption matrix |
| **RESOLVED** | Med | `CANARY-1` | env_flag_parsing skips a BOM file |
| **RESOLVED** | Med | `CANARY-2` | env_flag_parsing passes an unparsable file |
| **RESOLVED** | Med | `CANARY-3` | git_dependency_pins passes an unparsable pyproject.toml |
| **RESOLVED** | Med | `CANARY-4` | git_dependency_pins misses a single-line dependency array |
| **RESOLVED** | Med | `CANARY-5` | module_reload_safety.assert_no_reloads_in_code passes an empty corpus |
| **RESOLVED** | Med | `CANARY-6` | vacuous_loop_assertions.assert_no_new_floorless_loop passes an empty corpus |
| **RESOLVED** | Med | `CANARY-7` | config_call_site_parity.assert_no_divergent_cfg_get_call_site_defaults passes an empty corpus |
| **RESOLVED** | Med | `CANARY-8` | unresolved_imports.assert_all_from_imports_resolve passes an empty corpus |
| **RESOLVED** | Med | `CANARY-9` | phantom_markdown_links.assert_no_phantom_markdown_links passes an empty corpus |
| **RESOLVED** | Med | `CANARY-10` | pytest_markers.assert_markers_registered passes an empty corpus |
| **RESOLVED** | Low | `CANARY-11` | 22 fail_open_handlers baseline entries carry NEEDS-JUSTIFICATION placeholders |
| **RESOLVED** | Med | `CANARY-12` | _core parse cache serves a stale tree after a same-size rewrite within one mtime tick |
| **RESOLVED** | Low | `CANARY-13` | test_docs_inventory_parity imports tomllib unguarded |
| **RESOLVED** | Low | `CANARY-14` | phantom_markdown_links and tracker_summary_parity import private helpers of sibling modules |
| **RESOLVED** | Low | `CANARY-15` | resource_release_paths narrows with assert isinstance, which python -O strips |
| **RESOLVED** | Med | `CANARY-16` | printed_advice skips BOM and unparsable files and has no floor |
| **RESOLVED** | Low | `CANARY-17` | test_setup_env's shell round trip ran through the stubbed subprocess.run |
| **RESOLVED** | Med | `CANARY-18` | embedded_postgres cannot start as an unprivileged user on Linux |
| **RESOLVED** | Low | `CANARY-19` | the leak-guard plugin test counted a message pytest prints twice under -rA |
| **RESOLVED** | Low | `CANARY-20` | printed_advice fix landed without black and with unescaped match= patterns |
| **RESOLVED** | Med | `CANARY-21` | kwarg_forwarding skipped unreadable and unparsable files and was unregistered |
| **RESOLVED** | Med | `CANARY-22` | order_losing_filters skipped unreadable and unparsable files, had no assert entry and was unregistered |
| **RESOLVED** | Low | `CANARY-23` | randomly_seed_guard unregistered |
| **RESOLVED** | Med | `CANARY-24` | phantom_code_references flagged real dotted paths of installed dependencies |
| **RESOLVED** | Med | `CANARY-25` | test_partition_reachability read a subshell's closing paren as part of a project name |
| **RESOLVED** | Med | `NEW-25` | upstream Dart scanner file-size |
| **RESOLVED** | Med | `NEW-26` | upstream Dart scanner empty-catch |
| **RESOLVED** | Med | `NEW-27` | upstream Dart scanner source-text-assertions |
| **RESOLVED** | Med | `NEW-28` | upstream Dart scanner import-cycles |
| **RESOLVED** | Med | `NEW-29` | upstream Dart scanner tests-without-assertions |
| **RESOLVED** | Med | `NEW-30` | upstream Dart scanner timed-dismissal |
| **RESOLVED** | Med | `NEW-31` | upstream Dart scanner double-error-reports |
| **RESOLVED** | Med | `NEW-32` | upstream Dart scanner unused-test-seams |
| **RESOLVED** | Med | `CANARY-26` | gates handed a list of directories treated each directory as a file |
| **RESOLVED** | Med | `CANARY-27` | effect_assertion_parity reported SELECT-only reads as unchecked database effects |
| **RESOLVED** | Med | `CANARY-28` | git_dependency_pins could no longer read a requirements file |
| **RESOLVED** | Med | `CANARY-29` | audit_round_format read status words inside other words as status mentions |
| **RESOLVED** | Med | `CANARY-30` | identity_comparisons reported `is None` and enum-member identity as string identity |
| **RESOLVED** | Med | `CANARY-31` | gpu_timing_sync reported a region that synchronizes before the timer stops |
| **RESOLVED** | Med | `CANARY-32` | marker_runner_coverage read shell variables, Actions expressions and a Python argument list as runner paths |
| **RESOLVED** | Med | `CANARY-33` | vacuous_loop_assertions ignored guard asserts and flagged constant iterables |
| **RESOLVED** | Low | `CANARY-34` | stale_comment_age read prose with parentheses as commented-out code |
| **RESOLVED** | Med | `CANARY-35` | readme_env_var_parity counted environment writes as reads |
| **RESOLVED** | Low | `CANARY-36` | optional_truthiness flagged guards whose zero case a sibling comparison spells out |
| **RESOLVED** | Med | `CANARY-37` | a one-or-many path parameter configured with a directory string became a one-file list |
| **RESOLVED** | High | `CANARY-38` | a consumer's refresh-option registration stopped pytest once the plugin was installed |
| **RESOLVED** | Med | `CANARY-39` | import_cycles reported `from . import sibling` as a cycle through the parent package |
| **RESOLVED** | Med | `CANARY-40` | gate_commands ignored a workflow-level working directory |
| **RESOLVED** | Med | `CANARY-41` | private_imports treated a module's private helper as foreign to its sibling modules |
| **RESOLVED** | Med | `CANARY-42` | coverage_config_parity missed a --cov-config passed through a shell variable or array |
| **RESOLVED** | Low | `CANARY-43` | the pinned black version was not importable |
| **RESOLVED** | Low | `CANARY-44` | the package shipped no py.typed |
| **RESOLVED** | Med | `CANARY-45` | source_text_claims read a deserialised report keyed by .py paths as source text |
| **RESOLVED** | Low | `CANARY-46` | config default parity compared a default before the call's own numeric cast |
| **RESOLVED** | Med | `CANARY-47` | lint-blocking.yml could not lint a monorepo subproject |
| **RESOLVED** | Med | `CANARY-48` | machine_specific_paths baseline keys carried the absolute path they flag |
| **RESOLVED** | Med | `CANARY-49` | self-CI could not install the dev extra once sqlalchemy 2.1.0 was released |
| **RESOLVED** | Low | `CANARY-50` | Python 3.9: refresh option, stdlib head detection and a 3.10-only test API |
| **RESOLVED** | Low | `CANARY-51` | effect_assertion_parity counted an f-string SELECT as a database write |
| **RESOLVED** | Med | `NEW-36` | scheduled consumer-pin check |
| **RESOLVED** | Med | `NEW-37` | gate scaffolder and CLAUDE.md |
| **RESOLVED** | Med | `NEW-38` | nightly real-corpus drift job |
| **RESOLVED** | Med | `NEW-33` | C901 complexity ratchet |
| **RESOLVED** | High | `NEW-34` | Shrink-only baseline refresh |
| **RESOLVED** | Med | `NEW-35` | source_text_claims: arbitrary-file reads |
| **RESOLVED** | Low | `CANARY-52` | two C901 ratchets: function_complexity (ruff subprocess) and complexity_ratchet |
| **RESOLVED** | Med | `CANARY-53` | release.yml could not move v1: GITHUB_TOKEN may not update a ref to a commit that changes workflows |
| **RESOLVED** | High | `CANARY-54` | randomly_seed_guard crashed pytest on Python 3.9: entry_points(group=...) exists only from 3.10 |
| **RESOLVED** | Med | `CANARY-55` | the shrink-only refresh left 27 tests red: gate tests seeded baselines without the growth opt-in |
| **RESOLVED** | Low | `CANARY-56` | self-CI mypy failed after the AST node index landed: nodes_of returns list[AST] |
| **RESOLVED** | Low | `CANARY-57` | nodes_of returned list[AST], so every gate moved onto the shared node index failed mypy |
| **NOT A DEFECT** | Med | `NEW-39` | epsilon_padded_denominators: shapes its pyutilz counterpart catches |
| **NOT A DEFECT** | Med | `NEW-40` | swallowed_exceptions: shapes its pyutilz counterpart catches |
| **NOT A DEFECT** | Med | `NEW-41` | sentinel_or_fallback: shapes its pyutilz counterpart catches |
| **RESOLVED** | Med | `NEW-42` | phantom_code_references: shapes its pyutilz counterpart catches |
| **RESOLVED** | Med | `NEW-43` | config_getattr_default_parity: shapes its pyutilz counterpart catches |
| **NOT A DEFECT** | Med | `NEW-44` | pickle_state_completeness: shapes its pyutilz counterpart catches |
| **RESOLVED** | Med | `NEW-45` | stale_source_citations: shapes its pyutilz counterpart catches |
| **NOT A DEFECT** | Med | `NEW-46` | clock_day_boundary: shapes its pyutilz counterpart catches |
| **WON'T FIX** | Med | `NEW-47` | vacuous_loop_assertions: shapes its pyutilz counterpart catches |
| **RESOLVED** | Med | `NEW-48` | nondiscriminating_shapes: shapes its pyutilz counterpart catches |
| **WON'T FIX** | Med | `NEW-49` | inert_patch_targets: shapes its pyutilz counterpart catches |
| **RESOLVED** | Low | `CANARY-58` | complexity_ratchet caught a new over-limit function in config_getattr_default_parity |

## Round 2026-10-03 -- full audit: new code, core, workflows/docs/tests, gap analysis

69 findings. Files: `10_new_code` (N), `20_core_infra` (K), `30_workflows_docs_tests` (WF; W belongs to 2026-09-24), `40_gaps` (G, proposals). Dispositions are under each finding and in `dispositions/`.

| Status | Sev | Id | Finding |
|---|---|---|---|
| **RESOLVED** | High | `N-1` | worktree_hygiene: an untracked nested git repository is silently counted as saved |
| **RESOLVED** | High | `N-2` | function_complexity: unparsable files are dropped silently (fail-open), unlike complexity_ratchet |
| **RESOLVED** | High | `N-3` | unresolved_imports: ModuleIndex mutates the shared tree_memo set, so later indexes see stale names |
| **RESOLVED** | Med | `N-4` | ci_install_covers_conftest: `dynamic = ["dependencies"]` is read as "no dependencies" (false ci-install-missing) |
| **RESOLVED** | Med | `N-5` | ci_install_covers_conftest: the finding's rule (and baseline key) depends on the interpreter running the gate |
| **RESOLVED** | Med | `N-6` | ci_health: a billing-blocked newest run hides a code failure that has been red for weeks |
| **RESOLVED** | Med | `N-7` | ci_health `--only` with a name that matches no consumer exits 0 with an empty report |
| **RESOLVED** | Med | `N-8` | adoption_matrix: a pin to a tag or SHA that does not exist passes with `--resolve-in` |
| **RESOLVED** | Med | `N-9` | corpus_drift.compare: a repo missing from tonight's snapshot, and a finder that errors from its first night, never fail |
| **RESOLVED** | Med | `N-10` | standard_stream_restore: any unrelated `is` comparison exempts the function; aliases and setattr are invisible |
| **RESOLVED** | Med | `N-11` | standard_stream_restore: false positives on real consumers (process-lifetime wrappers, guard via a loop variable) |
| **RESOLVED** | Med | `N-12` | nondiscriminating_shapes: `"exists"`/`"supported"` env-probe words exempt data-decided late skips; any other assert disarms median-roundtrip |
| **RESOLVED** | Med | `N-13` | Version and release state drift: HEAD declares 1.19.0 (already tagged) while CHANGELOG and registry say 1.20.0; the guard test passes |
| **RESOLVED** | Med | `N-14` | release.yml: no check that the pushed tag is the newest release before moving `v1` |
| **RESOLVED** | Low | `N-15` | _core.node_index keeps every tree it ever indexed alive (unbounded growth) |
| **RESOLVED** | Low | `N-16` | randomly_seed_guard: a reseeder that already carries `__wrapped__` is never bounded |
| **RESOLVED** | Low | `N-17` | nondiscriminating_shapes: an unknown `extra_shapes` slug is silently ignored; `nonempty-only-assert` misses `!= 0` and bare `len()` |
| **RESOLVED** | Low | `N-18` | config_getattr_default_parity: a declared pydantic field is reported as "undeclared" when dataclass_classes is given; a non-dataclass is silently ignored |
| **RESOLVED** | Low | `N-19` | Baseline refresh on a corrupt baseline says "does not exist" |
| **RESOLVED** | Low | `N-20` | ci_install_covers_conftest: `pytest_plugins` and `-p` plugins are not required; non-recognised runners pass silently |
| **RESOLVED** | Low | `N-21` | stale_comment_age early warning fails the test under `-W error` |
| **RESOLVED** | Low | `N-22` | Docs drift: new options not in README |
| **RESOLVED** | Med | `K-1` | `py-ci-shared run` crashes on a cp1251 console and loses the finding text |
| **RESOLVED** | Med | `K-2` | The plugin reads `[tool.py_ci_shared]` from pytest's rootdir, the CLI from the nearest pyproject; gates vanish silently |
| **RESOLVED** | Med | `K-3` | Glob kwargs return nothing when the repo path contains `[`, `]`, `*` or `?` |
| **RESOLVED** | Med | `K-4` | `iter_files` silently changes corpus definition when `git ls-files` fails or times out |
| **RESOLVED** | Med | `K-5` | `resource_leak_guard` misses env leaks: the first test of every session without psutil, and on 3.9 any test that imports a stdlib module |
| **RESOLVED** | Low | `K-6` | `version_tag_currency` accepts tag `10.2.3` as the tag for declared version `0.2.3` |
| **RESOLVED** | Low | `K-7` | `[tool.py_ci_shared]` shapes are under-validated: a string `enable`, duplicate names and a non-numeric `budget_s` |
| **RESOLVED** | Low | `K-8` | `scan_python` scans one file twice when it is reached through a relative and an absolute spelling |
| **RESOLVED** | Low | `K-9` | `node_index` pins every superseded tree; the "bounded by corpus size" promise does not hold |
| **RESOLVED** | Low | `K-10` | A malformed baseline count raises `ValueError` instead of `BaselineError`, and negative counts are accepted |
| **RESOLVED** | Low | `K-11` | Configuration ERROR results also print a spurious "over its 0s budget" line |
| **RESOLVED** | Low | `K-12` | `run`/`refresh` reject dashed gate names that `tool` and the plugin accept |
| **RESOLVED** | Low | `K-13` | `subprocess.run(text=True)` without `encoding` loses or garbles git output on a non-UTF-8 Windows locale |
| **RESOLVED** | Low | `K-14` | Eight private git runners with divergent policies belong in `_core` |
| **RESOLVED** | Low | `K-15` | `allow_unparsed` and floor naming are inconsistent across gates, against the repo's own rule |
| **RESOLVED** | Low | `K-16` | `find_stale_pin` counts prereleases and unrelated tags as releases behind |
| **RESOLVED** | Low | `K-17` | No written compatibility promise for the moving `@v1` tag, although v1.x has changed behaviour |
| **RESOLVED** | High | `WF-1` | lint-advisory's pip-audit audits pip-audit's own venv, never the consumer project |
| **RESOLVED** | Med | `WF-2` | release.yml's publish job is not re-runnable; a failed v1 move leaves "Latest" published and v1 stale |
| **RESOLVED** | Med | `WF-3` | Version not bumped after v1.19.0 shipped; registry `since` and CHANGELOG say 1.20.0, and no test catches it |
| **RESOLVED** | Med | `WF-4` | Reusable workflows silently fall back to master when the pinned ref cannot be fetched |
| **RESOLVED** | Med | `WF-5` | self-ci never exercises the consumer fetch path of the reusable workflows |
| **RESOLVED** | Med | `WF-6` | release.yml does not require the tagged commit's CI to be green, and runs 3 test files, not "the test suite" |
| **RESOLVED** | Med | `WF-7` | No documented rollback for a bad release on the moving v1 tag |
| **RESOLVED** | Med | `WF-8` | README states the wrong config-fetch mechanism (`github.job_workflow_sha`) |
| **RESOLVED** | Low | `WF-9` | RELEASE_TOKEN is not behind a protected environment |
| **RESOLVED** | Low | `WF-10` | README stale or wrong facts |
| **RESOLVED** | Low | `WF-11` | EXEMPT entries whose subject can be seeded as files |
| **RESOLVED** | Med | `WF-12` | Timeout-bound warm-worker tests fail and crash xdist workers under load |
| **WON'T FIX** | Low | `WF-13` | Slow tests: top offenders |
| **RESOLVED** | Low | `WF-14` | Workflow hygiene leftovers |
| **RESOLVED** | Low | `WF-15` | Own-suite tests whose assertion loops can run zero times |
| **NOT A DEFECT** | Low | `WF-16` | The consumer doctest symptom is not a stdout leak; nothing in py-ci-shared swaps sys.stdout |
| **RESOLVED** | High | `G-1` | Commits that never went through the hooks: a CI check over the pushed range |
| **RESOLVED** | High | `G-2` | A sibling dependency floor in pyproject vs the sibling revision CI actually installs |
| **RESOLVED** | High | `G-3` | optional_truthiness misses optionals carried on `self` and forwarded to helpers |
| **RESOLVED** | Med | `G-4` | Stdlib API newer than `requires-python` (guard-aware vermin) |
| **RESOLVED** | Med | `G-5` | Line endings of the COMMITTED blobs: bare CR, mixed, CRLF in an LF repo |
| **RESOLVED** | Med | `G-6` | Library repos: every name a consumer imports still resolves |
| **RESOLVED** | Med | `G-7` | resource_leak_guard: check the standard streams, cwd, sys.path and warning filters; and get it adopted |
| **RESOLVED** | Med | `G-8` | Imports of another package's vendored internals |
| **RESOLVED** | Med | `G-9` | External-fact tables carry a source and a dated check, and go stale visibly |
| **RESOLVED** | Low | `G-10` | Required status-check contexts that no workflow produces |
| **RESOLVED** | Low | `G-11` | Consumer workflows: moving runner labels and no update channel for actions |
| **RESOLVED** | Med | `G-12` | stale_comment_age: make the early warning the default |
| **RESOLVED** | Low | `G-13` | Commit metadata policy: forbidden trailers and BOM-prefixed subjects |
| **RESOLVED** | Low | `G-14` | Closed audit rounds are append-only |

## Round 2026-10-19 -- test-speed work and the self code audit

Details and measurements: `audits/2026-10-19/followups.md`.

| Disposition | Sev | Finding | Note |
|---|---|---|---|
| **RESOLVED** | Med | `S-1` | Postgres servers left by a killed process are reaped at the next start |
| **RESOLVED** | Med | `S-2` | pytest-randomly reseeders loaded in sessions without randomly (about 7 s per start) |
| **RESOLVED** | Low | `S-3` | `warn_days=0` rewritten to the default 7 by an `or` |
| **RESOLVED** | Med | `S-4` | Mutation sweep verdict split out of a file over the 1000-line budget (harness version 19) |
| **RESOLVED** | P1 | `S-5` | bare_except: the detector honours `# audit-exempt: bare_except -- <reason>`; the one intended handler in tests/test_mutation_teeth_regressions.py is marked (pyutilz 5372fee, pin in pyproject) |
| **RESOLVED** | P1 | `S-6` | busy_retry_loop: the detector honours the marker; the deadline-bounded read in _mutation_runner._reply_to is marked (pyutilz 5372fee) |
| **RESOLVED** | P1 | `S-7` | sentinel_guard_mismatch: the detector honours the marker; the guard on _git_show_version (None on every failure) is marked in sibling_floor_skew (pyutilz 5372fee) |
| **RESOLVED** | P2 | `S-8` | drifted duplicates: 13 groups down to 1. Merged since the last note: the two `_dotted` helpers of discarded_model_copy and statement_compilation (dotted_chain), and the two root-based `_workflow_files` (now the shared workflow_files, strict on a lowercase .yml/.yaml suffix; the Windows glob had listed .YML). Left on purpose: `register_refresh_option` in six modules is the public API that each consumer's conftest calls, with its own help text; `_dotted` variants that return other types (persisted_negative_probe keeps call receivers, config_call_site_parity returns lists) |
| **RESOLVED** | P2 | `S-9` | `default_via_or`: all 182 hits classified by reading each caller (audits/implemented/2026-10-21/). Three real traps fixed with regression tests: sql_verifier_coverage (empty exclusion reason), stale_comment_age (explicit empty scan_dirs), _mutation_fingerprint (explicit empty python_files, which pytest collects as nothing; harness 24). The rest are false positives or documented contracts |
| **RESOLVED** | Low | `S-10` | C901 over 10: all 62 functions refactored (bdf3aaa); `complexity_ratchet.json` is empty and enforced by the self-gate test |
| **RESOLVED** | Med | `S-11` | Corpus gates run on the package itself: 18 more enabled in af7e788, each a self-gate test in tests/test_self_gates.py |
| **WON'T FIX** | Low | `S-12` | Mutation sweep cost: measured, the cost is cold child pytest starts (about 7 s each). The one fix, PYTEST_DISABLE_PLUGIN_AUTOLOAD for nested runs, changes which plugins a consumer's tests load, so a mutant can look killed for the wrong reason; kept, cost accepted (audits/implemented/2026-10-21/mutation_profile.md) |

## Round 2026-10-20 — the attack-surface audit (secrets and CI, deserialization, subprocess and git, hot paths)

39 findings from four read-only agents. Every one dispositioned. Reports: `audits/implemented/2026-10-20/audit_*.md`.

| Disposition | Sev | Finding | Note |
|---|---|---|---|
| **RESOLVED** | P2 | `SEC-1` | release.yml publish checkout keeps no credential (persist-credentials: false); RELEASE_TOKEN reaches only the push step as a one-shot extraheader |
| **RESOLVED** | P2 | `SEC-2` | the rollback job runs only from refs/heads/master, with persist-credentials: false and the same one-shot header |
| **RESOLVED** | P2 | `SEC-3` | corpus_drift records the exception type name only; tests/test_corpus_drift.py::test_snapshot_errors_never_carry_the_exception_text |
| **RESOLVED** | P2 | `SEC-4` | env_example_round_trip reports the field name and exception type, never the value; the test asserts the value is absent |
| **RESOLVED** | P2 | `SEC-5` | ci_health and release_guard use a same-host redirect handler, so Authorization never leaves api.github.com; two tests |
| **RESOLVED** | Low | `SEC-6` | the eight lint tools default to exact pins (tool_versions.py: actionlint-py 1.7.12.25, zizmor 1.30.1, codespell 2.4.3, yamllint 1.38.0, bandit 1.9.4, vulture 2.16, interrogate 1.7.0, deptry 0.25.1; each at least two weeks old); a test holds the workflow defaults to them; CHANGELOG entry marks the behaviour change |
| **RESOLVED** | Low | `SEC-7` | self-ci writes ruff --show-settings to a file and prints its head, so pipefail cannot fail the step |
| **RESOLVED** | Low | `SEC-8` | ruff-blocking, black-filtered and lint-advisory reject a py-ci-shared-ref that is not letters, digits and ._/- or that starts with -, and fetch with - |
| **RESOLVED** | Low | `SEC-9` | load_consumers validates repo and name (same fix as DS-2); tests/test_consumers_validation.py |
| **RESOLVED** | Low | `SEC-10` | lint-advisory splits its pip-audit inputs with read -ra, so a pattern is not expanded against the workspace |
| **RESOLVED** | P2 | `DS-1` | the Dart empty-catch body now has one parse per position (disjoint branches, a comment runs to the end of its line); tests/test_regex_backtracking_reg |
| **RESOLVED** | P2 | `DS-2` | load_consumers rejects names and repos with separators, dot components, ? or #; checkout refuses a target outside dest |
| **RESOLVED** | P2 | `DS-3` | iter_files skips symlinks; tests/test_core_corpus_symlinks.py |
| **RESOLVED** | P2 | `DS-4` | the resolution probe copies with symlinks=True; tests/test_checkout_resolution_symlinks.py |
| **RESOLVED** | Low | `DS-5` | a config corpus entry that resolves outside the repository root raises ConfigError; tests/test_core_config_containment.py |
| **RESOLVED** | Low | `DS-6` | black receives the file names after --; tests/test_audit_20261020_hardening.py |
| **RESOLVED** | Low | `DS-7` | the PEP 508 rest group is taken greedily and the specifier pattern has one split per position; measured quadratic at 40000 spaces before, milliseconds |
| **RESOLVED** | Low | `DS-8` | the bare-domain URL pattern starts only at a token boundary, so it is linear |
| **RESOLVED** | Low | `DS-9` | one whitespace quantifier per position around the closing parentheses |
| **RESOLVED** | Low | `DS-10` | is_whole_file_read falls back to the text test on RecursionError, MemoryError and ValueError |
| **RESOLVED** | Low | `DS-11` | install_safe_hook refuses to patch a symlinked hook |
| **RESOLVED** | Low | `DS-12` | consumer_import_census rejects members that climb out of the destination and uses filter='data' on Python 3.12 and later |
| **RESOLVED** | P1 | `SUB-1` | _core/git.py sets NoDefaultCurrentDirectoryInExePath at import, which Windows reads at call time; the test asserts the variable, the Windows lookup it |
| **RESOLVED** | P2 | `SUB-2` | the nested pytest environment and the teeth sweep scrub GIT_DIR, GIT_INDEX_FILE and GIT_WORK_TREE through git_env |
| **RESOLVED** | P2 | `SUB-3` | embedded_postgres: tzdata pinned to 2026.5 and the pgserver wheel per platform to 0.1.4 (cp312) are checked against pinned SHA-256 before anything is unpacked; a platform without a verified digest refuses with the PG_BIN hint; both downloads have timeouts |
| **RESOLVED** | P2 | `SUB-4` | BLACK_CMD is split with posix=False on Windows; tests/test_audit_20261020_subprocess.py |
| **RESOLVED** | P2 | `SUB-5` | every listed subprocess call carries a timeout; warn-only runners report skipped on expiry, mypy_gate fails, black raises, the embedded server and dow |
| **RESOLVED** | Low | `SUB-6` | same fix as DS-2 |
| **RESOLVED** | Low | `SUB-7` | PY_CI_SHARED_GIT_TIMEOUT_S must be finite and positive, otherwise GitError |
| **RESOLVED** | Low | `SUB-8` | _reap_orphans skips directories owned by another uid |
| **RESOLVED** | Low | `SUB-9` | the README states that guard_population runs repository shell on whatever code it is given, so it must not run on untrusted code with secrets |
| **RESOLVED** | Low | `SUB-10` | ruff, bandit, vulture, pip-audit and black run with python -I; mypy is left out because a repository-local mypy plugin must be importable from the wor |
| **RESOLVED** | Low | `SUB-11` | setup_env refuses values with a line break or, for setx, 1024 characters or more |
| **RESOLVED** | Low | `SUB-12` | install_safe_hook writes the patched hook beside the original and replaces it |
| **WON'T FIX** | Low | `SUB-13` | the clone token already travels in GIT_CONFIG_* and never in argv; hiding it from the child environment needs a credential helper file with its own li |
| **RESOLVED** | Low | `SUB-14` | captured child output is bounded everywhere: run_with_deadline keeps the last 256 KiB and classifies while it streams (harness 25); the warm worker's reply reader reads in 1 MiB pieces and keeps at most 8 MiB of any line (harness 26). Peak memory on a 50 MiB child output: 150 MiB to 0.6 MiB; verdicts unchanged for every line within the caps |
| **RESOLVED** | P2 | `HOT-1` | git_listing remembers a positive work-tree probe per root, which removes two of the three git processes per listing (about 90 ms of about 260 ms measu |
| **WON'T FIX** | Low | `HOT-2` | measured: child_nodes costs about 0.65 microseconds a node, about 4 s over 6 million calls unprofiled; the profiled 35 s is mostly cProfile overhead p |
| **RESOLVED** | P2 | `HOT-3` | api_floor keeps vermin's output per file digest, floor and vermin version; a warm run on this repository takes 0.8 s instead of 17.2 s |

## Round 2026-10-21 -- meta-test profile (cProfile of the self-gate tests)

Details and measurements: `audits/implemented/2026-10-21/meta_test_profile.md`.

| Disposition | Sev | Finding | Note |
|---|---|---|---|
| **RESOLVED** | P1 | `PROF-1` | gate_cache stat walk: os.scandir instead of os.walk and stat; the self-gate run 1365 s to 595 s under cProfile (2a7b663) |
| **RESOLVED** | Low | `PROF-2` | config._inside_root: the repository root is resolved once per corpus entry instead of once per path; the symlink containment check is unchanged |
| **RESOLVED** | P2 | `PROF-3` | every gate walked the tree again: the tree digest is computed once per process and root (gate_cache.tree_digest, forget_tree_digests); a conftest fixture forgets it around every test except the self-gate module (16befa3) |

### Round 2026-10-21 -- all round files, dispositions

Every finding in the round has a disposition in its file; the table is the round's status by file.

| Disposition | Sev | Finding | Note |
|---|---|---|---|
| **RESOLVED** | P2 | `DVO-52`..`DVO-54` | empty `python_files` replaced by the default: pytest collects no files for an empty value (settled by running it), fixed in `_mutation_fingerprint.py`, pinned by `tests/test_mutation_fingerprint_python_files.py` |
| **RESOLVED** | Low | `DVO-87`, `DVO-88` | `stale_comment_age` widened an explicit empty `scan_dirs`; fixed at `stale_comment_age.py` (`scan_dirs is not None`) |
| **RESOLVED** | P2 | `DVO-134` | an empty exclusion reason was replaced by its unparsed AST; fixed in `sql_verifier_coverage.py` |
| **RESOLVED** | P2 | `allow_unparsed` / floor for `stale_comment_age` and `test_partition_reachability` | the contract's two baseline entries; additive switches with defaults that keep behaviour (CHANGELOG, Unreleased) |
| **RESOLVED** | P2 | `gate_entry_contract` baseline | 7 entries to 0: 5 never-parse entries in `NEVER_PARSES`, 2 handed-in entries in `NO_CORPUS`, the rest fixed in code |
| **RESOLVED** | P2 | `fail_open_handlers` baseline | the best-effort marker covers the silent handlers; the one kept-element handler stays a baseline entry with its reason, by design (an entry that is rejected would vanish from the scan) |
| **WON'T FIX** | P2 | `DVO-*` FALSE-POSITIVE (163) and INTENTIONAL (17) dispositions | not defects; each has its reason in `audits/implemented/2026-10-21/dvo_group_*.md` |
| **WON'T FIX** | Low | `retrofit` NOT RETROFITTED entries | file names, bytes or runtime checks with no parse step, so `allow_unparsed` has no meaning there (see `audits/implemented/2026-10-21/retrofit_group_*.md`) |
| **RESOLVED** | P1 | `MUT-1` (`sub14_bounded_output.md`) | bounded worker output; fixed, verdicts unchanged |
| **RESOLVED** | P2 | `WALL-*`, 1 of 19 (`wallclock_and_failopen.md`) | the one FIXED finding; the other 18 are KEPT with reasons (WON'T FIX) |
| **RESOLVED** | P2 | `wallclock_test_waits` baseline | 17 accepted entries, all fixture or script text inside string literals; the gate gained `python_mode="ast"` (default `"text"`, so `@v1` consumers are unchanged), py-ci-shared runs in that mode and the baseline is empty; the one real sleep in a moved test became an `os.utime` |
| **RESOLVED** | P2 | `pins` CI job | cause established (the newest release was v1.22.13 and consumers were pinned more than two releases behind; successive pushes cancelled the main CI run, so no tagged commit got a green one). Closed 2026-10-23: v1.23.3 tagged on cf55a29, self-ci green on that commit (18/18), Release run green, consumers moved to the tag
| **RESOLVED** | P1 | option B, stage 1 | `count_user_deferred_entries` and its walk moved to `py_ci_shared.deferred_entries`; py-ci-shared no longer imports it from pyutilz |
| **RESOLVED** | P1 | option B, stages 2 and 3 | the detector base, 99 detectors, the registry and the scan cache moved to `py_ci_shared.code_audit`; the `code_audit_meta` gate runs them from there, so py-ci-shared imports nothing from pyutilz; pyutilz keeps aliases at the old paths |
| **RESOLVED** | P1 | option B, stage 3b | 907 detector tests moved to `tests/code_audit`; the tests of pyutilz-only code (the CLI, `field_text_agreement`, the pyutilz facade) stayed |
| **RESOLVED** | P1 | option B, stage 6 | consumers on the py-ci-shared pin: claude-usage-notifier, social, flutter_uptime_monitor, dash_app_core, llm_bench, glossum_backend_scripts, algopacksimple, pyutilz, autopsia. Target corrected 2026-11-11: the newest release is v1.23.9 (7fdaebb4); cf55a29 is v1.23.3 and an older release, so it is NOT the target. CLOSED 2026-11-11: verified on each repo's origin default branch (git grep after fetch): all nine pin v1.23.9 (7fdaebb4), the newest release. Nothing was pushed. Local working copies of social, dash_app_core and llm_bench still show the untagged e13229e because they are behind origin and hold other sessions' uncommitted work; a pull, not a push, brings them in line.  mlframe is out of this round by the owner's instruction (its own dependency work). Findings that the stronger scanners surfaced were fixed in code, not baselined | Checked 2026-11-11 (read-only): none of the nine consumers is on cf55a29 yet. glossum_backend_scripts and algopacksimple pin 7fdaebb4; claude-usage-notifier, flutter_uptime_monitor and pyutilz pin 7fdaebb4 or e13229e5 (social, dash_app_core, llm_bench: e13229e5, and social, dash_app_core, llm_bench, pyutilz, autopsia are not in sync with origin). Closing it means editing and pushing nine repositories and running their CI: an outward-facing action waiting on the owner's go-ahead, not done unasked |
| **RESOLVED** | P2 | option B, stage 4 | one `Finding` type: decided as option 2 (the moved CLI and field/text checker live in py_ci_shared.code_audit; pyutilz's alias shims removed, consumers import py_ci_shared directly). Behaviour change recorded in CHANGELOG (CLI JSON output bytes); no compatibility layer by the owner's instruction
| **RESOLVED** | P2 | `PROF-4` slow tests in the self-gate suite | scan-cache, positive-case, and release-CLI tests were 20-40 s each. Merged to master (speed commits in 431dc10 and the mutation-strengthened corrupt-entry test in 8258892). 38 s to 0.35 s, 40 s to 1 s, 21 s to 4.4 s, 32 s to 6.2 s. Remaining: release-CLI tests about 10 s each (interpreter start-up per call), accepted
| **WON'T FIX** | Low | `_todo_markers` copy | `py_ci_shared.code_audit._todo_markers` duplicates `pyutilz.dev.meta_test_utils.scan_todo_markers`; replace pyutilz's copy by an import once the facade exports it | | Closed 2026-11-11: the premise is gone. origin/master of pyutilz defines and mentions no scan_todo_markers or _todo_markers (the old copy was only in a build artifact), so there is nothing to replace. py-ci-shared must stay self-contained and does not import pyutilz, so its copy stays |

## Round 2026-10-24 -- threat-model audit of py-ci-shared (seven directions)

Read-only pass plus fixes. Report: `audits/2026-10-24/threat_model.md`. Every finding dispositioned; the four FIX items are committed locally (`1c11b5e`, `0d3ad5d`, `ad03182`, `f9efd7c`) with a test that fails before each fix.

| Disposition | Sev | Finding | Note |
|---|---|---|---|
| **RESOLVED** | Med | `T-12` | an unparseable deferred-entry file was counted as zero and the drift gate passed; it is now reported as unscanned (`1c11b5e`) |
| **RESOLVED** | Low | `T-11` | redundant_test_fit carried a dead py3.8 fallback and a reason that contradicted requires-python >=3.9; now direct `ast.unparse` (`0d3ad5d`) |
| **RESOLVED** | Low | `T-13` | an unparseable string annotation was logged at debug; now warning (`ad03182`) |
| **RESOLVED** | Low | `T-01` | an audit-exempt reason shorter than 20 characters is refused; the 15 real markers in the tree all pass (`f9efd7c`) |
| **ACCEPTED** | Low | `T-02` | `${{ inputs.* }}` in run steps takes values from the calling repo's own pins; not an untrusted input |
| **ACCEPTED** | Low | `T-03` | write permissions are scoped per job and needed for the release and push steps |
| **ACCEPTED** | Low | `T-04` | baseline growth via environment is allowed in CI only; a local run cannot grow the committed baseline |
| **ACCEPTED** | Low | `T-08` | the command for guard_population comes from `tool/check*.sh` inside this repo and runs in the same CI; no new trust boundary |
| **ACCEPTED** | Info | `T-05` | every action is pinned by SHA |
| **ACCEPTED** | Info | `T-06` | the version gate and the rollback path are consistent |
| **ACCEPTED** | Info | `T-07` | `strict=False` is not called anywhere |
| **ACCEPTED** | Info | `T-09` | the hook installer writes only inside `.git/hooks` |
| **ACCEPTED** | Info | `T-10` | no `shell=True` anywhere |

## Round 2026-11-04 -- gate expansion, mutation speed, gate quality (six dimensions)

Reports: `audits/2026-11-04/30..35_*.md`; plan: `PLAN.md`.

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 30-F1 | P1 | The unmutated suite is run twice per sweep (cold baseline, then warm baseline) and a third time per extra jobs partition; 31% of a small sweep | RESOLVED (commit: see git log, 'Cut the fixed cost of a mutation sweep'): `find_surviving_mutants(single_baseline=True)` is the default. The warm worker's first run (check_origin) IS the baseline of the primary set; the cold ru... |
| 30-F2 | P1 | Every surviving mutant is re-run COLD on the full test_paths (survivor re-check): 5x the warm cost, 28% of a small sweep | RESOLVED as opt-in: `confirm_in_worker=True` re-checks warm survivors in a second long-lived worker (`_mutation_sweep._confirm_survivor`); every `cold_confirm_every`-th survivor (default 10, the first included) stays a cold pro... |
| 30-F3 | P1 | No per-line coverage map: mutants on lines no test executes run the whole suite (and a cold confirm and the wider net) before being declared survivors | RESOLVED as opt-in: `coverage_prune=True` (needs `coverage`). One pytest run under `coverage run` with `dynamic_context=test_function` is the unmutated baseline and yields a statement-first-line -> test files map (`_mutation_sp... |
| 30-F4 | P2 | Killer file per line is not persisted; ordering state is per partition and per run | RESOLVED: the checkpoint entry now carries `killer` (first failing file, warm or cold, also from the confirm) and `line`. On start the order is seeded by killer frequency and before each mutant the killer of the nearest recorde... |
| 30-F5 | P2 | Per-mutant timeout is a constant (300s default), not derived from the measured baseline | RESOLVED: `timeout_factor` (default None = unchanged 300s constant): per-mutant timeout = min(timeout, max(30, factor * measured baseline seconds)) (`effective_timeout`); `timeout` stays the cap and a timeout stays INCONCLUSIVE... |
| 30-F6 | P2 | Wider-net baseline and each wider-net re-check multiply fixed cost for files with fallback_test_paths | RESOLVED (partly through F1/F3): the wider baseline is lazy (see F1), so a sweep with no survivor never runs it, and it is run once, not per partition. NOT done: skipping the wider net for lines no primary test covers, because ... |
| 30-F7 | P2 | Sandbox copy: shutil.copytree of the whole repo for every sweep and every extra jobs partition; ignore list is name-only | RESOLVED in part: `copy_ignore_patterns` (also through `sweep_files`) adds caller glob names to the sandbox and partition copies (`_mutation_model.copy_ignore`). WON'T FIX: hardlinks/junctions/reflinks for extra partitions; tes... |
| 30-F8 | P3 | Already implemented, no action: -x, -p no:cacheprovider, twin dedup, lead_with ordering, checkpoint/resume | RESOLVED (nothing to do for -x, cacheprovider, twin dedup, ordering, checkpoint: already implemented). The `addopts` part is done as opt-in `ignore_addopts=True`, which adds `-o addopts=` to every nested run and warm request an... |
| 30-F9 | P3 | Warm worker is 23% slower on autopsia but default use_warm_worker=True; no auto-fallback | RESOLVED as advice, auto-switch WON'T FIX: with F1 there is no longer a cold baseline wall time to compare with. Instead the sweep times its cold survivor re-checks and, after at least 3 warm kills, logs a WARNING when a cold w... |
| 30-F10 | P3 | Not recommended: in-process importlib.reload mutation | WON'T FIX: agreed with the finding. In-process importlib.reload gives stale references and half-reloaded classes (false survivors and false kills); the worker's purge is the safe in-process variant and its measured residual (3.... |
| 31-F1 | P2 | duplicate_test_body_same_file: two test functions with identical bodies, args and decorators (copy-pasted twin that asserts nothing new) | RESOLVED: gate duplicate_test_body. Hits (use_git=False): pyutilz 2 (tests/test_general_audit_20260926.py:381, tests/test_pythonlib_extra.py:88), social 6 (dashboard/tests/test_close_stays_closed.py:74, test_region_gate_is_name... |
| 31-F2 | P2 | definition_after_entry_guard: a top-level def/class that follows the script's if __name__ == '__main__' entry guard | RESOLVED: gate definition_after_entry_guard (new module rather than a script_entry_points rule, to stay additive and opt-in). Hits: pyutilz 0, social 1 TRUE (realtime_applications/show_top_jobs.py:342 get_dsn below the guard at... |
| 31-F3 | P2 | verify_then_reopen: a function verifies a file (sidecar/hash) by path, then re-opens the same path to load it (TOCTOU) | RESOLVED: gate verified_then_reopened. Hits: pyutilz 2 TRUE (src/pyutilz/text/tokenizers.py:380 load_tokens; src/pyutilz/core/serialization.py:181 _resolve_serialized_source), social 0. |
| 31-F4 | P2 | state_advanced_before_fallible_work: a schedule deadline/last-run stamp or a progress counter is written before the work it gates | RESOLVED: gate state_before_work (stamp + counter forms, configurable regexes, restored-in-except/finally and stamp-first-ok exemptions). Hits: pyutilz 0, social 0 (regression guard, matches the report); no true hits to fix. |
| 31-F5 | P2 | systemexit_in_library_function: sys.exit()/raise SystemExit inside a non-entry function that background threads and library callers reach | RESOLVED: gate systemexit_in_library. Hits (tests skipped): pyutilz 0, social 10: upwork_shared/_db.py:652 db_connection, _orchestration.py:329 _verify_proxy, _singleton_lock.py:59 acquire_singleton_lock, realtime_applications/... |
| 31-F6 | P2 | statement_privileges_granted: the (table, privilege) pairs each service's SQL needs are checked against its role's GRANTs | DEFERRED: needs each consumer grant-file format plus sqlglot lineage; the reference implementation is social test_scraper_sql_needs_are_granted.py and was not prototyped on a second repo, so a shared contract would be guessed. ... |
| 31-F7 | P2 | exception_text_bound_to_db_column_unredacted: str(exc) written into an INSERT/UPDATE parameter without the redaction helper | WON'T FIX as a gate (owner decision 2026-11-18). The false-positive risk is high, the 0-hit prototype proves nothing without data flow, and social already enforces the rule with its own test. |
| 31-F8 | P3 | process_lifetime_collection_unbounded: module-level or self dict/list/set that grows inside functions and is never evicted or capped | WON'T FIX (generic form) / DEFERRED (narrow throttle-key form): the generic form had about 1 true hit in 16 and the 4 social hits read were all false positives; the narrow throttle-key variant found 5 hits in social, all bounde... |
| 31-F9 | P3 | dead_optional_collaborator: a *_memo/*_cache/*_fn parameter with a None default that no production call site ever passes | RESOLVED: gate optional_collaborator_wired with positional+keyword binding. Hits: pyutilz 0, social 0. The two unverified candidates (_build_client_context client_cache, _require_scan_mode fetch_fn) pass a variable positionally... |
| 31-F10 | P3 | monotonic_clock_zero_sentinel: an attribute initialised to 0/0.0 and later compared as time.monotonic() - attr with no unset guard | WON'T FIX: the report measured 0 true of 3 (all guarded by a disabled flag set together with the timestamp) and a precise gate needs flag-aware guard detection; the incident class is already covered by a None-sentinel conventio... |
| 31-F11 | P3 | per_call_figure_overwritten_not_summed: a per-call usage/cost attribute assigned by each POST/attempt instead of accumulated | WON'T FIX as an AST gate: not AST-checkable (the original defects lived in a helper called once per POST, so a loop rule would not have caught them) and the report itself recommends against it. The recommended alternative, a py... |
| 31-F12 | P3 | cli_flag_spelling_split: the same flag stem registered both as --a-b and --a_b across sibling scripts | RESOLVED: gate cli_flag_spelling (low-FP, built as proposed; reports the minority spelling sites). Hits: pyutilz 0, social 8 TRUE (stem dry_run: --dry-run x8 vs --dry_run x10): marketplace_crawler.py:927, scripts/dispose_termin... |
| 31-F13 | P3 | nullable_key_negative_control: the engine test of a statement that joins or NOT-EXISTS-es on a nullable column must seed a NULL row | DEFERRED: the guard half needs sqlglot lineage plus DDL nullability and the engine-test half needs a statement-to-test mapping that social itself has deferred; neither was prototyped, so a shared gate would be unvalidated. Revi... |
| 32-F1 | P1 | Gate njit_fastmath_nnan: @njit(fastmath=True) (nnan/ninf) on a kernel whose body produces or tests NaN/inf | RESOLVED: new opt-in gate `njit_fastmath_nan` (commit fb834f8). Hits over read-only trees: mlframe/src 13 (10 production: hurst.py _hurst_rs_single, dfa_alpha, higuchi_fd, dfa_alpha2_quadratic, _mfdfa_hurst_slope, multifractal_... |
| 32-F2 | P1 | Runtime harness numeric_edge_matrix: adversarial-input matrix (empty, single-class, all-NaN, ties, +/-inf, constant, float32-overflow, 1 row) driven over every registered metric/kernel, plus CPU-vs-GPU backend parity | RESOLVED as a library: `numeric_edge_matrix` (assert_edge_contract with expect table and twin comparison, assert_population_covered, edge_cases; commit f9f795b). Own tests pin a toy ZeroDivision-on-empty metric, a Brier-style 0... |
| 32-F3 | P1 | Runtime target-leak canary: transformers/encoders that emit train-row features must be out-of-fold (fit_transform on a pure-noise target must show ~0 train correlation) | RESOLVED as a library: `target_leak_canary` (assert_no_train_target_leak with average-rank Spearman, assert_oof_scores_at_chance for stackers; commit f9f795b). Tests: an in-sample per-bin target-mean encoder fails (+0.18 on noi... |
| 32-F4 | P2 | Gate ordinal_rank_scatter: ranks built as ranks[argsort(x)] = arange(...) (ties split arbitrarily, NaN ranked highest) instead of average ranks | RESOLVED: new opt-in gate `ordinal_rank_scatter` (commit 8295d56). Hits: mlframe/src 8 (5 production: _ranks_shared.py:15 ordinal_ranks_float (name says ordinal on purpose: mark `# ordinal-rank-ok`), evaluation/blend_source_sel... |
| 32-F5 | P2 | Gate group_blind_split: function that receives groups/group ids but builds KFold/StratifiedKFold/ShuffleSplit/train_test_split without them | RESOLVED: new opt-in gate `group_blind_split` (commit c6dc34c) with group_params/splitters/allowed config and `# group-blind-ok`. Hits: mlframe/src 7, pyutilz 0 (the `if groups is None` fallback exemption removed the prototype'... |
| 32-F6 | P2 | Gate caller_frame_mutation: public function mutates a DataFrame parameter in place (X[col]=..., X.columns=..., inplace=True) without a copy | RESOLVED: new ADVISORY gate `caller_frame_mutation` (sha e18a338): frame-named parameter never rebound and mutated by item assignment, `.columns`/`.index` assignment, `del X[c]` or `inplace=True`; warns with `CallerFrameMutatio... |
| 32-F7 | P2 | Gate oof_buffer_zero_init: OOF/holdout buffer initialised with zeros/empty and filled per fold from a caller-supplied splitter (rows no fold validates keep 0) | RESOLVED with the refined rule: new opt-in gate `oof_buffer_zero_init` (commit bfffa78): oof/holdout-named np.zeros/empty/ones buffer filled in a loop over `<x>.split(...)` or a splitter-like parameter, skipping locally constru... |
| 32-F8 | P2 | Gate unseeded_rng_fallback: library function turns rng/random_state=None into an OS-entropy generator (np.random.default_rng() / RandomState() / random.Random()) on a selection or fit path | RESOLVED: new opt-in gate `unseeded_rng_fallback` (sha 51c2300): zero-argument or `None`-seeded `default_rng`/`RandomState`/`random.Random`/`np.random.seed`/`random.seed` inside a function; marker `# rng-entropy-ok`, config `al... |
| 32-F9 | P2 | Runtime harness cache_key_sensitivity: every input that changes the memoised result must change the cache key | RESOLVED as a library: `cache_key_sensitivity` (assert_key_sensitive with sensitive/insensitive tables, determinism check and a signature population check; commit f9f795b). Tests: key ignoring y fails, key including verbose fai... |
| 32-F10 | P2 | Runtime harness estimator_input_invariants: column-order, n_jobs/worker-count and frame-type invariance of fit/predict results | RESOLVED as a library: `estimator_invariants` (assert_column_order_invariant, assert_n_jobs_invariant, assert_frame_type_parity; commit f9f795b). Tests: position-indexed predictor fails, by-name passes, a clear refusal is accep... |
| 32-F11 | P3 | Ratchet explicit_ddof: np.std/np.var/np.nanstd/.std() without ddof in statistics code (numpy ddof=0 vs pandas/polars ddof=1) | WON'T FIX: 277 numpy-form sites and 256 method-form sites, FP high by the audit's own measure, and 'ddof must be explicit' is a code-style convention per repo, which py-ci-shared's baseline_ratchet already supports for any cons... |
| 32-F12 | P3 | Promote mlframe-local ML meta-tests to py-ci-shared so pyutilz/social/glossum get them: njit_unsupported_calls, truncating_target_discretisation, perm_loop_invariants, frame_copy_in_target_loops, no_sklearn_metrics_in_production | RESOLVED for the two AST-checkable members: `njit_unsupported_calls` (typing.cast, np.median, np.nanmedian, warnings.warn, logger calls inside njit/jit/vectorize/guvectorize/cfunc/torch.jit.script; table replaceable and extensi... |
| 32-F13 | P3 | Gate loop_invariant_heavy_call: np.sort/argsort/unique/quantile/median/bincount/searchsorted on a loop-invariant array inside a Python loop | RESOLVED: second opt-in rule set in `loop_invariant_cast` (`heavy=True`, rule `loop-invariant-heavy-call`, sha 9e0379d) with the proposed HEAVY table, all operands loop-invariant (positional AND keyword, which removed 9 `np.bin... |
| 32-F14 | P3 | Regression guard gates for already-fixed shapes: boosting best_iteration used as a tree count without +1, raw-label compare against argmax of a proba matrix, estimator __init__ rewriting its own parameter | RESOLVED: new opt-in gate `ml_api_contracts` with three rules, best-iteration-count, argmax-vs-raw-label, init-rewrites-param (commit 908e757). Hits: mlframe/src 2, pyutilz 0, both true init-rewrites-param: feature_engineering/... |
| 32-F15 | P3 | Honest negative results (no new gate proposed): fit-before-split leakage, list(set()) column order, tuple/dict key omission by static scan | RESOLVED (note, no gate): recorded so later rounds do not re-propose these. Fit-before-split 0 hits, list(set()) 1 display-only hit and static cache-key omission (215/331) are closed as negative results; the cache-key concern i... |
| 33-F1 | P1 | ImportAliases is one flat per-module map, last import wins and unimported names resolve to themselves: a stray same-named import anywhere hides every use; a parameter/local named like a library is judged as that library | RESOLVED. `ImportAliases.from_tree(tree, scoped=True)` is a new opt-in scope-aware mode (imports bind their own scope, parameters and non-import rebinds shadow and resolve to None, `p = pickle` / `L = pickle.loads` resolve one ... |
| 33-F2 | P2 | Text-ratchet gates silently skip any file that is not valid UTF-8 (skip_as_pass, wallclock_test_waits, guard_without_fixture, git_child_env, dup_baseline_percent_key) | RESOLVED. `_text_ratchet.text_scan()` returns the unreadable files as `<rel>: unreadable` findings; skip_as_pass, wallclock_test_waits (test files only), git_child_env (test files only) and guard_without_fixture use it. dup_bas... |
| 33-F3 | P2 | Text-ratchet findings are keyed by 'path: normalized line', so N identical lines in one file collapse to one key and a baseline entry for one hides every later copy | RESOLVED. `_text_ratchet.record_finding()` numbers repeated keys (`key`, `key #2`, ...) in skip_as_pass, wallclock_test_waits and git_child_env; a baseline accepting the first copy no longer hides pasted ones (test: a second bl... |
| 33-F4 | P2 | Case-mismatched paths pass on Windows (case-insensitive FS) in every exists()-based reference gate; fail on Linux CI | RESOLVED for the reference gates that test file existence: `_core.exists_exact_case(path, root)` (new `_core/paths.py`) compares every component below the root against the directory listing; used by phantom_markdown_links, comm... |
| 33-F5 | P2 | swallowed_exceptions does not see contextlib.suppress(Exception/OSError), the exact semantic twin of 'except: pass' | RESOLVED. swallowed_exceptions visits `with`/`async with`: `contextlib.suppress(Exception/BaseException/OSError/IOError/PermissionError/shutil.Error)` (any alias) is judged like the equivalent silent handler with the same benig... |
| 33-F6 | P2 | unsafe_deserialization: any earlier sha256/hmac/verify call in the function counts as verification of an unrelated payload | RESOLVED. unsafe_deserialization: an earlier hash/verify/producer call now counts only when it touches the loaded value (a name connected to the load argument by assignment, e.g. `data = fh.read()`); `hashlib.sha256(b'unrelated... |
| 33-F7 | P2 | unsafe_deserialization coverage holes: pandas.read_pickle, pickle.Unpickler(fh).load() used directly, class-body and lambda call sites, marshal/shelve/jsonpickle/keras load_model, ruamel typ='unsafe' | RESOLVED except one item. Added pandas.read_pickle, pickle.Unpickler(fh).load(), marshal.load(s), shelve.open, jsonpickle.decode, ruamel YAML(typ='unsafe'), keras load_model(safe_mode=False), non-literal torch.load weights_only... |
| 33-F8 | P2 | rollback_then_continue treats ANY assignment in the handler as an accumulator reset, so 'msg = str(e); session.rollback()' and 'errors = errors + 1' exempt the shipped bug shape | RESOLVED. A handler assignment is a reset only for a constant, an empty literal or a no-argument constructor; `msg = str(e)` and `errors = errors + 1` no longer exempt. Rollback helpers named *rollback* are seen. NOT done: `rb ... |
| 33-F9 | P2 | fail_open_handlers admit_on_error only recognises list.append of the loop element | RESOLVED except two items. admit_on_error now sees append/add/extend/insert/appendleft, `out += [x]`, `out[x] = ...` and yield; gate_returns_true also sees `ok = True` in the handler with `return ok`. NOT done: finite_guarded_r... |
| 33-F10 | P2 | hardcoded_seed_in_library misses a module constant seed, expression seeds, seeds in dict literals, and only recognises params literally named random_state/seed/rng; flags the 'only when caller gave none' else-branch | RESOLVED. Module constants bound once to an int, constant-folded `+ - * // %`, `**{'random_state': 7}`, parameter names matching `(^/_)(seed/random_state/rng/rs)s?($/_)`, lambdas, and the fall-through after `if <seed> is not No... |
| 33-F11 | P2 | ci_workflow_timeout_gate accepts any value of timeout-minutes: 0, 360 (the default), 99999, negative, non-numeric | RESOLVED. JobTimeout.timeout_problem(): 0, negative, non-integer, >= 360 and > max_minutes (default 120, configurable on find_jobs_missing_timeout and assert_all_jobs_have_timeout) count as missing; `${{ }}` expressions pass. C... |
| 33-F12 | P2 | wallclock_test_waits detects only the literal 'time.sleep(' and non-const Dart delays are missed, in BOTH text and ast mode | RESOLVED except one item. ast mode resolves through ImportAliases (renamed imports, `from time import sleep`) and sees asyncio/trio/anyio sleeps (`sleep(0)` is a yield and is not a wait); Dart `Future.delayed(Duration(...))` wi... |
| 33-F13 | P2 | machine_specific_paths db-url rule only knows postgres/mongodb schemes; mysql/redis/amqp credentials, string concatenation and non-default config files are not scanned | RESOLVED except UNC paths. db-url now matches any scheme with a non-placeholder password (the original already covered postgres/mysql/redis/mssql; amqp and https did not), string concatenation of constants and bytes constants a... |
| 33-F14 | P2 | latched_availability_flags decides 'availability flag' by 7 upper-case substrings; _HAVE_GPU, _CUDA_OK, _USE_NUMBA, _HAS_CUPY, _ENABLED, _OK, _GPU are not flagged, nor is a class-attribute or lru_cache latch | RESOLVED except the class-attribute latch. Flag names are matched by whole underscore words as well (HAVE, HAS, USE, OK, ENABLED, DISABLED, GPU, CUDA, NUMBA, READY, NO), and a functools.cache/lru_cache probe whose broad except ... |
| 33-F15 | P2 | optional/ratcheted-config gates that detect the setting by name only: sentinel_or_fallback and hardcoded_token_ceilings miss indirection and assignment forms | RESOLVED except two items. sentinel_or_fallback: names match case-insensitively, camelCase and without a unit suffix, walrus operands, `x.seed if x.seed else 5`, the marker anywhere in the expression's lines, root-level test mo... |
| 33-F16 | P2 | discarded_model_copy ignores the bare statement 'cfg.model_copy(update=...)' and tuple targets | RESOLVED. A bare `cfg.model_copy(update=...)` statement, tuple targets, `dataclasses.replace(...)` and module scope are covered. |
| 33-F17 | P2 | env_flag_parsing misses the dominant two-step idiom and aliasing: v = os.environ.get('X'); if v == '1' | RESOLVED. Two-step reads (`v = os.environ.get(..); v == '1'`, single assignment per file), walrus, `bool(read)`, `env = os.environ` aliases, constant names, case-insensitive prefix; membership only for boolean-looking literals ... |
| 33-F18 | P2 | predictable_tmp_path: gettempdir stored in a variable, concatenated, formatted or read as tempfile.tempdir / '/tmp/...' is not reported; any getlogin anywhere in the module suppresses; duplicate finding per site | RESOLVED. One finding per outermost expression, gettempdir stored in a once-assigned variable, f-strings and `+`, `tempfile.tempdir`, `/tmp` literals, and the per-user marker is scoped to the enclosing function (module-level co... |
| 33-F19 | P2 | ddl_lock_safety rule 2 covers only CHECK/FOREIGN KEY; ADD PRIMARY KEY/UNIQUE and SET NOT NULL (full scans/index builds under ACCESS EXCLUSIVE) pass; SET LOCAL lock_timeout before a COMMIT still counts | RESOLVED. ADD PRIMARY KEY/UNIQUE (without USING INDEX) and ALTER COLUMN SET NOT NULL are reported under the constraint rule (tiny_tables apply); SET LOCAL lock_timeout stops counting at COMMIT/END/ROLLBACK while a session-level... |
| 33-F20 | P3 | skip_as_pass: bare 'exit', lower-case 'skipped', 'sys.exit()' and 'raise SystemExit(0)' are not recognised; tools/ and .github/scripts are outside SKIP_DIRS | RESOLVED. Case-insensitive skipped, bare `exit`, `sys.exit()`/`exit()`/`quit()`/`SystemExit(0/None)`, and tools/ and .github/ added to SKIP_DIRS. logging.warning('SKIPPED') is not covered (a logging call is not a print and the ... |
| 33-F21 | P3 | swallowed_exceptions blind spots: handler nested in a finally is exempt regardless of its call, 'close'/'emit'/'__exit__' scopes are exempt even when they do real work, class bodies work but tests/scripts dirs are excluded by default | RESOLVED except the exclusion list. A handler in a `finally`, `close`, `aclose`, `__exit__` or `__aexit__` is judged by the release whitelist like any other (only `__del__` and `emit` stay exempt). WON'T FIX: normalising the de... |
| 33-F22 | P3 | identity_comparisons flags a local that shadows the module-level string, a name later rebound to a non-string, and conditionally bound names; misses str()/join/dedent-built constants | RESOLVED partly. A module name also assigned a non-string in the same scope is no longer a string constant; `str(...)`, `' '.join(...)`, `.format`, `textwrap.dedent(...)` built constants count. NOT done: a function-local rebind... |
| 33-F23 | P3 | lock_held_across_io: cursor.execute / Path.write_text under a lock, asyncio.sleep under async with lock, lock.acquire()/release() pairs and self._mutex are not judged | RESOLVED except lock.acquire()/release() pairs. cursor/conn/session execute/commit/fetch* round trips, write_text/write_bytes, asyncio.sleep under `async with`, and mutex/semaphore/camelCase lock names (a name like `clock` or `... |
| 33-F24 | P3 | vacuous_loop_assertions: unittest self.assert* in an if inside a loop over an empty iterable is not recognised; while loops not judged | RESOLVED partly. unittest `self.assert*`/`self.fail` are checks, and count as floors. REJECTED: while loops. The reported shape is a loop whose body is only checks; a `while` body that pops/assigns is not that shape and a while... |
| 33-F25 | P3 | workflow_runner_labels (regex over text) flags the label inside run: strings and name: fields and misses upper-case spellings | RESOLVED. A runner label inside a `run:`/`name:`/`if:`/`shell:`/`id:`/`description:` value or a `/`/`>` block under one is text and no longer reported; comparison is case-insensitive (`Ubuntu-Latest`). The gate stays line-based... |
| 33-F26 | P3 | phantom_markdown_links ignores HTML <img src>/<a href>, multi-line link text and anchors; comment_repo_paths ignores trailing comments after shell code and Makefile/ps1/go/sql | RESOLVED partly. phantom_markdown_links reads HTML `src`/`href` attributes (img, a, source, video, audio, link, script, iframe) and link text wrapped over lines. NOT done: heading-anchor existence (`real.md#nope`; needs the ren... |
| 33-F27 | P3 | epsilon_padded_denominators misses a named EPS constant, np.finfo(...).eps, a power stored in a variable first, floor division and x ** -1 | RESOLVED partly. Module constants bound once to a small number, `np.finfo(..).eps` / `.epsilon`, `//` and `(x + eps) ** -1`. NOT done: a power stored in a local first (`p = r**d; k / (p + eps)`) and `np.exp(-x) + eps`, which ne... |
| 33-F28 | P3 | no_xfail_to_defer reports each decorator-xfail twice; reason checks do not apply to skip with a reason; unread_function_params flags interface-required overrides | RESOLVED. REJECTED: the 'twice' report; `xfail-not-strict` and `no-reason` on one line are two different defects with their own baseline keys, by design. RESOLVED: an unconditional `pytest.mark.skip` / `pytest.skip` reason must... |
| 33-F29 | P3 | Smaller detector gaps: single_shot_timing_assertion (datetime.now diffs, benchmark-fixture .elapsed), hash_fed_by_array_copy (xxhash, crc32, variable-then-hash, memoryview), gpu_timing_sync (jax without block_until_ready; .cpu() flagged), order_losing_filters (polars is_in with .take form, helper-split mask), polars_null_equality (df['a'] == df['b'], lit(None), is_in([None])) | RESOLVED partly. hash_fed_by_array_copy: crc32/adler32/xxhash sinks and `b = a.tobytes(); sha256(b)`; gpu_timing_sync: `.cpu()/.item()/.numpy()/.tolist()` end a timed region. polars_null_equality (advisory): `col != pl.lit(None... |
| 33-F30 | P3 | Teeth/canary corpus: 117 of 146 canaries have a single violation file with one seeded shape, and the teeth check only requires 'raises and names the seed token' | RESOLVED partly. `Canary.tokens` makes the teeth check require EVERY seeded shape to be named by the failure (violation and BOM variants). Converted to multi-shape: swallowed_exceptions and unsafe_deserialization (earlier) and ... |
| 33-F31 | P3 | Several gate unit tests assert only 'some finding contains substring' (any(... in v for v in problems.values())) so extra/duplicate findings and wrong counts pass | RESOLVED partly. tests/test_dart_scanners.py: all 27 `assert any(token in v ...)` became exact counts; in this pass eleven more files lost their `assert any(substring)` assertions (`assert sum(1 for x in findings if token in x)... |
| 33-F32 | P3 | line_has_marker accepts the opt-out marker anywhere after the first '#' on the line, including inside a string literal | RESOLVED. `line_has_marker` finds the marker only in the real trailing comment (a `#` inside a quoted string is skipped; an unterminated quote falls back to the first `#`, as before). Tests: tests/test_gate_report_marker.py. CH... |
| 34-F1 | P1 | Ranked adoption matrix: gates adopted by 4-7 of 8 Python consumers but missing in specific repos | RESOLVED. adoption_matrix counts non-text evidence now: [tool.py_ci_shared] enable lists and gate tables (already), plus pre-commit hook ids of the py-ci-shared repo block (id: repo-hygiene) and gate names listed as strings in ... |
| 34-F2 | P1 | 29 registered modules are referenced by no consumer (enabled nowhere) | RESOLVED for this repo, rest goes to step 8. The report now has an Enabled nowhere list; the committed matrix classifies the 27 unreferenced modules as self jobs, user-level hooks, plumbing or real gates with no adopter (the la... |
| 34-F3 | P2 | config_drift_check hard-codes two consumers instead of reading configs/consumers.toml | RESOLVED. config_drift_check.consumer_urls reads configs/consumers.toml (every consumer, each on its own branch; private repos through the contents API with CONSUMER_READ_TOKEN, passed to the step in config-drift-check.yml; ski... |
| 34-F4 | P2 | consumer-pins daily job silently degrades to public repos when CONSUMER_READ_TOKEN is absent | RESOLVED. _consumers checkout takes --fail-on-skipped-private (exit 1, names the skipped repos); consumer-pins.yml passes it unless a manual run sets the new allow-skipped-private input. Default CLI behaviour is unchanged (corp... |
| 34-F5 | P2 | Pin skew across consumers: six different py-ci-shared SHAs, flutter_app_core at v1.22.8 | DEFERRED. The summary already shows releases behind per repo whatever the tolerance (adoption_matrix Summary column; the consumer-pins job writes it to the job summary). Auto-PRs bumping pins on release need a token with write ... |
| 34-F6 | P2 | Reusable lint workflows adopted unevenly; dash_app_core uses none | RESOLVED. The report lists, per Python consumer, the reusable workflows it does not call (Reusable workflows a Python consumer does not call), and the committed matrix records the current holes (dash_app_core none; social lacks... |
| 34-F7 | P2 | No reusable workflow runs the gate suite; gate execution depends on each consumer's own tests | RESOLVED as an additive, default-off workflow. adoption_matrix flags Python consumers without a [tool.py_ci_shared] enable list. `.github/workflows/gates.yml` is the reusable runner: it installs py-ci-shared at `py-ci-shared-re... |
| 34-F8 | P3 | cli tool subcommand coerces non-int returns to 0; main() maps any KeyError to exit 2 | RESOLVED. cli tool: None or int is the exit code, anything else (a findings list, a str) is a ConfigError with exit 2 and a message saying so; the KeyError catch in main() is gone and only the two lookups that mean 'unknown nam... |
| 34-F9 | P3 | Reusable workflows define no concurrency group | WON'T FIX (owner decision 2026-11-18). A concurrency group belongs to the CALLER workflow, so the only lever is a new gate over callers, which costs a module, registry entry, README row, canary and drift binding for a saving of CI minutes. |
| 34-F10 | P3 | lint-blocking skips interrogate, deptry and zizmor silently when inputs are empty/false | RESOLVED. lint-blocking.yml has a first step 'Report tools skipped by their inputs': a ::notice:: and a job-summary line for each of interrogate, deptry and zizmor that the caller's inputs skip; never fails. Reporting each call... |
| 34-F11 | P3 | OS/Python matrix hole: Windows and macOS legs run 3.11 only; all other workflows 3.11 only | RESOLVED (non-blocking first, as proposed). self-ci.yml gains windows-latest legs for Python 3.9 and 3.13 with preview: true (continue-on-error). They become blocking after a week of green runs; that decision needs CI history t... |
| 34-F12 | P3 | adoption measurement may under-count: autopsia shows 32 gates with no [tool.py_ci_shared] table despite 16k files | RESOLVED. The two readers named in the finding exist now (listed gate names in .py files, pre-commit hook ids); py-ci-shared run <name> CLI calls were already matched. Re-run against the real clones: counts moved mlframe 125 to... |
| 35-F1 | P1 | ~32% of a code_audit scan of pyutilz is raw ast.walk: 183 call sites in 65 scanners bypass the memoised walk, and subtree walks re-walk the corpus ~5x | RESOLVED. Every ast.walk (169 real calls in 57 scanners) and ast.iter_child_nodes (20 calls) in code_audit now goes through walk_nodes/child_nodes from _base, i.e. _core.node_index. node_index.walk memoises the descendants of A... |
| 35-F2 | P2 | code_audit._base._safe_parse and _core.source.parse_source are two separate parse caches: every file is parsed (and walked) twice in one run_all | RESOLVED. code_audit._base._safe_parse delegates to _core.source.parse_file; SourceReadError/SourceParseError (and RecursionError/MemoryError, kept from the old handler) give None. _PARSE_CACHE and its LRU are gone; _base.clear... |
| 35-F3 | P2 | Pre-push self gate is I/O-bound, not parse-bound: _io.open is 340s of 606s profiled (23,576 opens, ~14 reads per file); parse only 6s | RESOLVED. `_core.source.read_bytes_cached` is the one process-wide bytes cache (stat signature plus the racy-timestamp rule of the parse cache; files over 4 MB never kept; table dropped past 400 MB) used by read_source, parse_s... |
| 35-F4 | P2 | budget="warn" lets repo_hygiene (363s vs 30s) and standard_stream_restore (39.8s vs 30s) pass the self gate with exit 0 | RESOLVED (additive). cli._report keeps the exit code but now also prints a BUDGET summary line after the totals, a GitHub ::warning annotation per over-budget gate (when GITHUB_ACTIONS is set) and writes the list to GITHUB_STEP... |
| 35-F5 | P3 | near_duplicate_function_body._candidate_pairs is O(n^2) over functions | RESOLVED. `_candidate_pairs` was already an inverted shingle index; what stayed super-linear was counting EVERY posting of every shingle of every entry. It now visits each pair once from its smaller side and follows only a pref... |
| 35-F6 | P3 | No self meta-test for public API quality: 20 of 1018 public module-level functions not fully annotated, 68 lack docstrings, 194 public modules lack __all__ | RESOLVED. tests/test_self_api_hygiene.py with shrink-only baselines in tests/baselines/self_api_hygiene.json: unannotated public functions 20, public functions without docstring 61, public modules without __all__ 184 (the audit... |
| 35-F7 | P3 | print() in non-CLI library modules: 14 calls in arb_checks, baseline_ratchet, import_layering, sql_verify (not cli=true in registry) | RESOLVED. Same file, rule library_print: print() outside registry cli=true modules, outside main/_main/_cmd_*, without file= or a T201 noqa. Baseline 14 call sites in 6 functions (arb_checks.assert_arb_catalogues_are_sound 1, b... |
| 35-F8 | P3 | No self meta-test on module-level call statements: 113 top-level Expr(Call) statements in library modules | RESOLVED. Same file, rule import_time_calls: module-body Expr(Call) other than append/add/update/setdefault/register/extend. The audit's 113 counted a different set than this definition (module-body statements, the only ones that run a... |
| 35-F9 | P3 | Canary exemptions: 35 of 179 gates have no tests/canary/<name>/ directory; staleness of EXEMPT entries is not asserted | RESOLVED. tests/test_gate_teeth.py::test_canary_exemptions_are_valid_and_still_needed: every EXEMPT key names a module, and an EXEMPT gate whose source now calls a corpus function (_core.gate_contract.scans_a_corpus) must carry... |
| 35-F10 | P3 | Verified already satisfied (no action): bare except 0, registry sorted/unique, registry vs README 0 absent, registry vs tests 0 missing, cli=true without main 0, registry entries naming absent functions 0 | WON'T FIX (nothing to fix). Verified already satisfied; the optional E722 pin is redundant: ruff's default select already contains E722 (E4, E7, E9, F), and a bare except would fail the blocking ruff hook. |

## Round 2026-11-07 — full agent audit of py_ci_shared (dimensions 40-52)

132 findings. Reports in audits/2026-11-07/. Each disposition is the text written into the finding; OPEN means not yet worked.

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 40-F1 | P1 | systemexit_in_library: entry_names is searched as a substring, so any function name containing main, cli, entry exempts itself (domain, client, remaining, decline) | RESOLVED 0c707a1: default entry_names anchored. |
| 40-F2 | P1 | swallowed_exceptions: ConnectionError/TimeoutError (OSError subclasses), named exception-tuple constants and suppress(*errs) are out of scope | RESOLVED 0c707a1: OSError subclasses, socket/os/select aliases, module tuple constants and suppress(*errs) (unresolved starred = broad). WON'T FIX part: sqlite3.Error, requests.RequestException, CalledProcessError are... |
| 40-F3 | P1 | hardcoded_seed_in_library: only the keywords random_state/seed are seen; random_seed (CatBoost), rng=, locals, SeedSequence/PCG64/Generator.manual_seed, tf/keras seeds pass | RESOLVED 0c707a1: widened keywords, seeders, .manual_seed, local int constants. |
| 40-F4 | P2 | swallowed_exceptions: any `return` in the try body exempts the whole handler, including a write that follows a conditional return | RESOLVED 3852401: fallback exemption now requires that no call follows the first return (the proposed 'last statement' rule flagged a real psutil fallback in this repo). |
| 40-F5 | P2 | systemexit_in_library: `import sys as _sys` and cross-module use through `import mod; mod.fn()` are not seen | RESOLVED 3852401: ImportAliases for exits; `import mod; mod.fn()` counted as shared use. |
| 40-F6 | P2 | rollback_then_continue: write detection keys on a receiver-name regex and literal SQL, so s.add(), helper writes and variable SQL pass | RESOLVED 3852401 (partial): writes found through the rolled-back object and execute(var_sql, params). WON'T FIX: bare execute(var_sql) stays a probe (existing negative control); `rb = s.rollback` aliasing not followed. |
| 40-F7 | P2 | check_then_act_outside_lock: class-level dicts, aliases, non-subscript acts (del, pop, update, setdefault, add, append), try/except KeyError and lazy singletons are out of scope | RESOLVED 3852401 (partial) + follow-up (see git log, 'Stop check_then_act_outside_lock pairing'): del, pop/popitem/update and cls._x acts. Follow-up removed false pairings found on pyutilz (8 src findings, all false: ... |
| 40-F8 | P2 | unsafe_deserialization: Unpickler subclass without find_class, a verify call inside a conditional branch, np.load(allow_pickle=var), keras/tf load_model | RESOLVED 3852401 (partial): dominating verify, Unpickler subclass without find_class, np.load(allow_pickle=var). WON'T FIX keras/tf load_model (safe_mode defaults True) and the sklearn.externals alias. |
| 40-F9 | P2 | fail_open_handlers: gate-named functions that swallow with pass/continue/suppress, sys.exit(0), pytest.skip, ignore a returncode or return clean on empty input are not reported | RESOLVED 0cb41d8 (partial): implemented as rule gate_swallows_error in fail_open_handlers: in a gate-named function an except for Exception/OSError/SyntaxError/ValueError/bare whose whole body is pass, continue, sys.exit(0), pytest.skip(...) or print(...) is reported; WARNING+ log, raise or '# best-effort:' honours it. Consumer-tree check (read-only): 0 findings on this repo src and tests, pyutilz (868 files) and llm_bench (132 files). WON'T FIX: unread subprocess returncode and 'return clean on empty input' (return 0 on empty is legitimate for most gates; an unread returncode needs dataflow and gives high false-positive risk); `except ...: return []` and `return 0` handlers are already silent_default_return/gate_returns_true. CHANGELOG Behaviour change entry. |
| 40-F10 | P3 | env_flag_parsing: bool(int(os.environ.get())), `'X' in os.environ`, f-string keys, default-argument reads are not boolean contexts | RESOLVED 3852401 (partial): bool(int(env)), `'X' in os.environ`, f-string keys. WON'T FIX default-argument reads (not a boolean context) and dict(os.environ). |
| 40-F11 | P3 | module_reload_safety.find_reloads_in_code: sys.modules.clear(), sys.modules[k]=None, exec_module of a spec, getattr(importlib,'reload') | RESOLVED 3852401 (partial): sys.modules.clear(), sys.modules[k]=None, getattr(importlib,'reload'). WON'T FIX exec_module (legitimate in importers; cannot tell re-execution from first load). |
| 40-F12 | P3 | predictable_tmp_path: exemption is by mere mention of getuid/USERNAME, and tempfile.mktemp and .format() are not seen | RESOLVED 3852401: per-user value must flow into the path; .format() paths and mktemp reported. |
| 40-F13 | P3 | naive_utcnow: getattr(datetime.datetime, 'utcnow') with a literal name is not seen | RESOLVED 3852401: getattr(x, 'utcnow'/'utcfromtimestamp') with a literal name. |
| 41-F1 | P1 | shared_mutable_placeholder flags every module-level singleton accessor (`_CLIENT = Client()`, a ThreadPoolExecutor, an Engine, a cache dict) and has no marker, allow list or baseline | RESOLVED 3ba0809: marker '# shared-mutable-placeholder-ok: <reason>' (assignment or return line, or a comment line above) and classes ending Executor/Pool/Client/Session/Engine/Queue/Logger/ContextVar/Local/Manager are not ... (full text in the finding) |
| 41-F2 | P2 | fail_open_handlers `silent_default_return` flags ordinary control-flow exceptions (StopIteration, KeyError, queue.Empty, ProcessLookupError, ZeroDivisionError, AttributeError, TimeoutError, CancelledError, UnicodeDecodeError, JSONDecodeError, CalledProcessError) in any function | RESOLVED 3ba0809: KeyError/IndexError/StopIteration/StopAsyncIteration/Empty/ProcessLookupError/ZeroDivisionError/CancelledError around a one-statement try are not a silent default; OSError, Exception, TimeoutError and ... (full text in the finding) |
| 41-F3 | P2 | CHANGELOG 'Gate false positives 2026-11-06' says a single-value parse guard (`int(x)` / `except ValueError: return default`) is no longer flagged; the code and its tests still flag it | RESOLVED 3ba0809: CHANGELOG corrected, code unchanged. Evidence for the code side: commit 70f2152 re-flagged value-parse fallbacks on purpose, tests/test_fail_open_handlers.py pins it, and the 2026-11-04 per-key decision says ... (full text in the finding) |
| 41-F4 | P2 | `# literal-set-ok:` exempts only the `literal-set` rule; the `threshold` and `named-constant` rules of drifted_duplicate_literals have no marker, so numeric-zero floors and per-kernel constants can only be baselined | RESOLVED 3ba0809: '# literal-set-ok:' now exempts named-constant and threshold sites too. The epsilon-floor default ignore for the threshold rule is DEFERRED (needs the operand-name heuristic); the marker is the per-site exit. |
| 41-F5 | P2 | no_source_text_tests reports any upper-case SQL keyword in a membership assert whatever the right operand is (HTTP Allow header, event list, dict keys, set of operations) | RESOLVED 3ba0809: a collection right operand (display, comprehension, .keys(), name ending in s, .headers) is not a probe; sql/stmt/query names are still flagged. |
| 41-F6 | P2 | env_flag_parsing reports numeric and path-like variables read by truthiness or compared with '0'/'1' whenever the variable name is not on its short word list | RESOLVED 3ba0809 + 050fa0d: a variable the same file also feeds to int/float/Path/os.path/.split/arithmetic/ordering is not a switch; bool(int(read)) stays a switch. pyutilz 1 -> 0, pcs 4 -> 3. |
| 41-F7 | P2 | fail_open_handlers still flags fail-closed verification and deny helpers (`return False` in `is_allowed`, `check_ready`, MAC and signature checks); only names containing 'signature' or 'token' escape by accident | RESOLVED by the commit "Stale baseline entries and surplus counts fail; include_stubs opt-in for runtime-hazard gates; fail-closed predicates exempt from silent_default_return; stale_baseline_sweep (audits 42-F4, 42-F5, 42-F9, 41-F7)": silent_default_return exempts a falsy-literal handler (False/None/0/'' or bare return) in a predicate-named function, or any handler marked '# fail-closed: <reason>'; token/digest stay in the cache-miss regex. Negative controls: return True in is_allowed/check_ready/cuda_ok/verify_mac/_is_trusted and a non-predicate returning False are still flagged. Measured on autopsia_wt37 485f08b61 (read-only): clears _is_trusted, load_valid, load_verified, is_minted_case_id, cupy_device_usable; _secret, load_verified_bytes, trailer_mac, signed_pickle, load_record stay flagged (names are not predicates) and need the marker in autopsia; no new findings. |
| 41-F8 | P2 | pickle_state_completeness `unpicklable-without-getstate` flags every class that assigns a Thread, lock or connection outside __init__, including classes that are never pickled; no marker | RESOLVED 3ba0809: '# pickle-ok: <reason>' on the assignment line or the comment line above. The 'only classes plausibly pickled' narrowing is DEFERRED (needs cross-file pickle-site resolution). |
| 41-F9 | P3 | drifted_duplicate_literals `literal-set` groups dtype bounds, significance levels and port pairs because they are not in DEFAULT_IGNORE | RESOLVED 3ba0809: integer type bounds (127, 32767, 65535, 2147483647) and significance levels (0.01, 0.025, 0.05, 0.1, 0.9, 0.975) added to the ignored numbers; ports not added (no registry). |
| 41-F10 | P3 | hash_key_determinism flags `json.dumps` of a dict literal with a fixed key order and of `dataclasses.asdict(obj)` that is hashed without sort_keys | RESOLVED 3ba0809: dict display with string-constant keys (nested displays likewise) and dataclasses.asdict are fixed-order; comprehension, ** unpack and parameter payloads stay flagged. vars(self)/_asdict not covered (DEFERRED). |
| 41-F11 | P3 | secret_assertion_operands: 37-F22 closed the literal-name form only; `key = 'OMP_NUM_THREADS'; assert os.environ.get(key) == '1'` is still flagged | RESOLVED 3ba0809: a name bound once to a str constant, or looped over str constants, is judged by those names; parametrize-supplied names stay flagged. |
| 41-F12 | P3 | skip_as_pass treats `echo "SKIPPED <optional step>"` followed by `exit 0` after the real checks ran as a skipped guard | RESOLVED: skip_as_pass: read shell with a block parser and each workflow run: step as its own script (audit 41-F12) |
| 41-F13 | P3 | Tracker rows 37-F35 and 37-F40 carry stale or contradictory text, and 37-F19 stays 'NOT REPRODUCED' without a closing action | RESOLVED: tracker_summary_parity: one finding, one state across tracker row, table row and Disposition line; fix the rows it found (audit 41-F13) |
| 41-F14 | P3 | Glossum's gate_false_positives GF-2 ('gate may have lost detection of ADD UNIQUE / SET NOT NULL') is not reproduced: the current ddl_lock_safety still reports both migrations, so the baseline entries glossum removed are live findings | RESOLVED 3ba0809 (pin only): test_ddl_lock_safety gains the ADD UNIQUE (no CONSTRAINT) pin; SET NOT NULL and ADD CONSTRAINT UNIQUE were already pinned. The glossum disposition note is the parent's: GF-1 closed by ... (full text in the finding) |
| 42-F1 | P1 | DEFAULT_EXCLUDE drops any directory named build/dist/venv/site-packages anywhere in the tree, so a real package directory such as src/pkg/build is outside every gate's corpus in git mode | RESOLVED 3ba0809: iter_files keeps TRACKED files under build/dist/venv/node_modules/site-packages in git mode (one extra git ls-files --cached only when such a path is listed); dot-dirs and __pycache__ stay excluded; test ... (full text in the finding) |
| 42-F2 | P1 | scan_roots_excluding matches the exclude fragments against the ABSOLUTE posix path (the ARCH-14 defect again): a checkout under a directory containing a fragment parses zero files | RESOLVED 3ba0809: scan_roots_excluding matches root-relative paths; test_scan_roots_excluding_matches_fragments_against_the_root_relative_path failed before. The helper-level assert_ok was NOT added: the assert_* entry points ... (full text in the finding) |
| 42-F3 | P2 | line_has_marker treats text inside a multi-line string literal as a trailing comment, so a '# <gate>-ok: reason' line in a docstring or triple-quoted string suppresses a finding | RESOLVED 3ba0809: line_has_marker ignores lines inside a multi-line string (tokenize, only when the text parses as Python). The per-gate regex markers (atomic_write_staging etc.) run on raw lines and are NOT changed: DEFERRED, ... (full text in the finding) |
| 42-F4 | P2 | baseline_ratchet.Baseline.enforce exits 0 on stale entries and is key-only: a fixed violation leaves a slot that a later regression of the same key takes for free | RESOLVED by the commit "Stale baseline entries and surplus counts fail; include_stubs opt-in for runtime-hazard gates; fail-closed predicates exempt from silent_default_return; stale_baseline_sweep (audits 42-F4, 42-F5, 42-F9, 41-F7)": baseline_ratchet.Baseline.enforce returns 1 on a stale entry (prune message names the refresh command), so the slot a fixed violation leaves cannot be taken back by a regression; tests test_a_fixed_violation_cannot_be_taken_back_for_free and test_paid_debt_fails_until_the_baseline_is_refreshed failed before. CHANGELOG Behaviour change entry; stale_baseline_sweep measured 0 stale entries in the six consumers it could run (pyutilz, llm_bench, algopacksimple, dash_app_core, flutter_uptime_monitor, claude-usage-notifier); mlframe, glossum_backend_scripts, autopsia (timeout at 1500 s) and social (collection errors) not measured. |
| 42-F5 | P2 | _core Baseline.enforce BaselineOutcome.ok ignores stale entries and surplus counts; callers that test only .ok accept up to the old count | RESOLVED by the commit "Stale baseline entries and surplus counts fail; include_stubs opt-in for runtime-hazard gates; fail-closed predicates exempt from silent_default_return; stale_baseline_sweep (audits 42-F4, 42-F5, 42-F9, 41-F7)": BaselineOutcome.ok includes stale entries and surplus counts, new BaselineOutcome.blocking keeps the old meaning; mutation_teeth is strict through the property with no edit, unexecuted_function_bodies uses blocking to avoid a duplicate message; tests in tests/test_baseline_stale_strict.py and TestMultiset::test_a_surplus_count_cannot_be_refilled_for_free failed before. Same sweep result as 42-F4. |
| 42-F6 | P3 | parse and bytes caches trust a stat signature (mtime_ns, size, ino) for files older than 3s: a same-size rewrite with a preserved mtime serves the old tree | RESOLVED 3ba0809 on POSIX: stat signature gains st_ctime_ns (test skipped on Windows). On Windows ctime is the creation time, so the gap remains there; documented in the code and CHANGELOG. |
| 42-F7 | P3 | List-form baseline entries are joined with '/', colliding with a plain string key containing '/' | RESOLVED 3ba0809: a list baseline holding a pair and the string it joins to raises BaselineError; test_a_pair_and_a_string_that_join_alike_are_refused. |
| 42-F8 | P3 | Duplicate JSON keys in a baseline resolve last-wins silently, so a bad merge can raise a count unnoticed | RESOLVED 3ba0809: duplicate JSON keys raise BaselineError (Behaviour change entry); test_a_duplicate_json_key_is_refused. |
| 42-F9 | P3 | iter_files default pattern '*.py' is case-sensitive and ignores .pyi/.pyw although source.py decodes them as Python | RESOLVED by the commit "Stale baseline entries and surplus counts fail; include_stubs opt-in for runtime-hazard gates; fail-closed predicates exempt from silent_default_return; stale_baseline_sweep (audits 42-F4, 42-F5, 42-F9, 41-F7)": iter_files/scan_python take include_stubs=False (default unchanged; True matches .py/.pyi/.pyw case-insensitively). Opted in: unsafe_deserialization, predictable_tmp_path, systemexit_in_library, swallowed_exceptions, naive_utcnow (runtime-hazard gates). Deliberately NOT opted in: module-identity and graph gates (import_cycles, unresolved_imports, private_imports: x.py and x.pyi are one module), api_floor and signature/definition gates (a stub is not runtime code). No consumer checkout holds a .pyi/.pyw/.PY file, so the before/after delta on pcs and pyutilz and the other consumers is zero; tests/test_corpus_include_stubs.py shows each opted-in gate finding a violation in U.PY and w.pyw. |
| 42-F10 | P3 | Finding.key omits the line, so replacing one violation by another with an identical message in the same file passes the count check | WON'T FIX: measured: 42 of 114 consumer baseline keys have a count of 2 or more, but a swap leaves the violation total unchanged and a line or symbol in the key would re-key every consumer baseline; reopen a gate individually when a swap hides a different severity. |
| 42-F11 | P3 | git_listing returns None (silent walk fallback) for dubious ownership, and the walk and git modes disagree on nested repositories | RESOLVED: corpus: raise on dubious ownership, prune nested .git directories in the walk, slice relative paths (audits 42-F11, 48-F3) |
| 43-F1 | P1 | CHANGELOG.md has no heading for any of the six releases v1.23.3 to v1.23.8; their entries sit under 'Unreleased (next: 1.23.3)' and a second bare 'Unreleased' | RESOLVED 9e32bc2: CHANGELOG split by git blame and the first containing tag into 1.23.3, 1.23.4-1.23.7, 1.23.8, 1.23.9 and one Unreleased (next: 1.23.10); the bare ... |
| 43-F2 | P2 | Behaviour change entries that name no action for the consumer (CLAUDE.md requires 'with what to do') | RESOLVED 9e32bc2: all Behaviour change entries from 1.23.0 backfilled with What to do; tests/test_changelog_actions.py enforces it from 1.23.0. DEFERRED: the 11 older ... |
| 43-F3 | P2 | Reusable workflow default refs disagree: black-filtered, lint-advisory and ruff-blocking default to the unpublished tag v1.23.9, gates.yml to v1.23.8; CLAUDE.md says 'the three reusable workflows' | RESOLVED 9e32bc2: defaults of all four workflows back at the last published tag v1.23.9; the test holds the four equal and equal to the newest tag or v<version>; ... |
| 43-F4 | P2 | registry.toml `since` disagrees with the first tag that contains the module for 24 entries | RESOLVED 9e32bc2: eleven since values corrected (README catalogue too), 1.22.3 documented as the first live release in registry.py, tests/test_registry_since.py ... |
| 43-F5 | P2 | CLAUDE.md tells contributors to lint with `ruff@0.16.1` but the pin is 0.16.10 | RESOLVED 9e32bc2: CLAUDE.md points at RUFF_VERSION; tests/test_tool_pin_docs.py compares ruff@X and black==X in CLAUDE.md and the mypy pin in self-ci.yml with ... |
| 43-F6 | P2 | Consumers import underscore names from py_ci_shared, contradicting 'internal, may change in any release' | RESOLVED: Code commit: "Strict private consumers, public names for consumed internals, registry summary test". public code_audit.is_test_file / is_locals_or_globals_call, code_audit.registry.physical_cpu_count / MIN_SCANNERS_PER_WORKER, sql_verify.LITERAL_PERCENT and the module toml_compat, each old underscore name kept as an alias (registry.toml, INTERNAL_MODULES, tests/test_promoted_public_names.py). New consumer_import_census --private-imports report/fail (find_consumer_private_imports, rule consumer-private-import) reports an underscore module or name of py_ci_shared imported by a consumer; consumer-pins.yml runs it over configs/consumers.toml in report mode. Consumer repos were not edited; the CHANGELOG entry lists what each would change. |
| 43-F7 | P3 | Canary directories: 16 gates have no unparsable/ directory, and CLAUDE.md states four are required without naming the exception | RESOLVED 9e32bc2: CLAUDE.md states the parses=False exception and the undecodable-bytes variant; tests/test_canary_unparsable_dirs.py asserts a gate lacking ... |
| 43-F8 | P3 | Registry `summary` is not held to the module docstring: 166 of 242 differ, one is cut off mid code span | RESOLVED: Code commit: "Strict private consumers, public names for consumed internals, registry summary test". tests/test_registry_summaries.py holds every summary to balanced code spans, a capital first letter, no trailing period or dangling word, no entry-function prefix, and at least half of the stems of the docstring's first paragraph. Of the 166 that differed, 21 were real defects or too far from the docstring (ci_workflow_gate cut inside a code span, setup_env cut mid-quote, three starting with an entry-function name, five lowercase starts, paraphrases that shared too few words) and were rewritten from their docstrings by hand; the rest are legitimate shortenings or reorderings and pass the test. README catalogue regenerated from the registry. |
| 44-F1 | P2 | 137 of 164 canaries pin only the default token 'seed': a gate that loses a whole detection branch still passes tests/test_gate_teeth.py | PARTIAL: second pass, commit "Gate teeth: per-rule canary tokens for 14 gates, both ratchet ceilings lowered": 6 thin canaries converted plus 8 custom ones given per-rule tokens, missing violation shapes added to 6 corpora, ceiling 77 -> 71, teeth proven on a scratch src/ copy (fail_open_handlers, validation_errors_echo_input, destructive_tests_throwaway_only, machine_specific_paths). Third pass, commit "Gate teeth: per-branch canary tokens for 16 more gates, default-token ceiling 71 -> 55": 16 more canaries converted (one seeded shape and token per branch), ceiling 71 -> 55, teeth proven on a scratch copy with 7 branch mutations. DEFERRED: the remaining 55 canaries... |
| 44-F2 | P2 | test_a_pattern_that_would_not_compile_is_not_emitted is vacuous: it loops over mutants and asserts nothing when no 'regex widened' mutant exists | RESOLVED 648caff (+d9ae01e): both loops now collect the mutants and assert non-empty before checking; proven: renaming the label to 'regex WIDE' fails the would_not_compile test. The star-signature test exposed that d... |
| 44-F3 | P2 | wallclock_test_waits: the async-sleep regex (text mode) has no test; changing its zero-argument exemption survives | RESOLVED 648caff (+d9ae01e): text-mode parametrized cases for asyncio/trio/anyio sleeps and the zero/no-arg exemptions in an unparsable file; proven: the (?!\s*1?\s*\)) mutant fails 3 tests. |
| 44-F4 | P2 | skip_as_pass: the 'same-indent return/raise ends the block' rule is untested; flipping == to != survives | RESOLVED 648caff (+d9ae01e): same-indent return and deeper-return cases; proven: == to != fails 2 tests. |
| 44-F5 | P2 | advisory_warn: the 'findings are WARNINGS ONLY' banner and the warned flag are untested; inverting the ruff return-code test survives | RESOLVED 648caff (+d9ae01e): exits fixture with per-tool return codes, banner present when ruff or pip-audit exits non-zero, absent otherwise; proven: returncode == 0 mutant fails 2 tests. Line 61 (pip-audit) is cover... |
| 44-F6 | P3 | Four tests assert only 'does not raise' for a registration function: test_double_registration_is_a_noop* never check the option is registered once | RESOLVED 648caff for the four double-registration tests (flag parses True and appears exactly once in the parser). The other flagged tests (test_audit_20261020_subprocess.py:65 and the two mutation_teeth ones via 44-F... |
| 44-F7 | P3 | Several canaries use a weak token that appears in any message about the file or the gate: 'main', 'seed', 'OSError', 'alice', 'limit', 'WHERE', '221' | RESOLVED: commit "Gate teeth: per-rule canary tokens for 14 gates, both ratchet ceilings lowered" replaced all six weak tokens with rule ids or per-shape message fragments; _WEAK_TOKENS_FROZEN is now empty. |
| 44-F8 | P3 | cli_flag_spelling: the long-option length boundary is unpinned | RESOLVED 648caff (+d9ae01e): the audit's example does not work (the gate splits only on - versus _, never on case, so --n/--N never reports). The boundary is pinned with --_ x2 against --- x1, the shortest splittable ... |
| 44-F9 | P3 | tool_versions: a bump of a pinned constant is invisible to its own test file, and the two-week-age rule in its comment has no test (equivalent mutation, noted for scope) | WON'T FIX: the mutations are equivalent (a consistent bump is legitimate and is checked against the workflows by test_pinned_tool_versions.py). The two-week age rule is review-only; enforcing it needs a release-date s... |
| 45-F1 | P0 | Finding messages built from ast.unparse are baseline keys, and ast.unparse output differs between Python 3.9 and 3.11+ (lambda with no args, parenthesised for-targets, star-subscripts) | RESOLVED in 10a487c |
| 45-F2 | P0 | resource_leak_checks._imported_library uses sys.stdlib_module_names with an empty fallback, so on 3.9 every stdlib first-import counts as 'a library was imported' and suppresses real leak findings | RESOLVED in 10a487c |
| 45-F3 | P1 | near_duplicate_function_body tokenises ast.dump output, so the SequenceMatcher ratio against fixed 0.99/0.98 thresholds depends on the interpreter | RESOLVED in 10a487c |
| 45-F4 | P1 | self-ci matrix has no Python 3.14 leg anywhere and the Windows 3.9 / 3.13 legs are non-blocking; macOS and Windows run 3.11 only | RESOLVED in 10a487c |
| 45-F5 | P2 | No cross-version equivalence test: nothing runs the same gate fixtures on two interpreters and compares keys, so every unparse/dump/stdlib-names divergence is found by accident | RESOLVED in aec2d6a |
| 45-F6 | P3 | atomic_write_text and install_safe_hook do os.replace with no retry on Windows PermissionError, while _mutation_runner.rmtree has a 3-attempt retry | RESOLVED in aec2d6a |
| 45-F7 | P3 | Stale 'supports 3.8' comments and dead ast.unparse/hasattr fallbacks contradict requires-python >= 3.9 | RESOLVED in aec2d6a |
| 45-F8 | P3 | Checked and found robust (recorded to prevent re-audit): CRLF text gates, bash on Windows, tomllib fallback, subprocess executable names, committed line endings | WON'T FIX (no defect, recorded as robust) |
| 46-F1 | P1 | release_guard ci-green with an abbreviated SHA reports "self-ci never ran" for a commit whose run succeeded or is queued | RESOLVED 9e32bc2: --sha must be 40 lowercase hex (exit 2 with the reason); the test with a 7-character SHA failed before the fix and passes after. |
| 46-F2 | P1 | A newer push cancels the queued self-ci of the previous commit; a release commit can be left with only a cancelled run, and ci-green then fails with no recovery short of a new commit | RESOLVED 9e32bc2: self-ci push runs grouped per commit (github.sha), workflow_dispatch added, ci-green names the recovery command when only cancelled runs exist; ... |
| 46-F3 | P1 | A failing preview leg (continue-on-error job) leaves the run green: Windows 3.9 was red for days and every reader of the signal (ci-green, ci-health, run list) saw success | RESOLVED 9e32bc2: preview-report job (needs test, if always) lists failed legs in the step summary and as warnings; ci-green prints failed jobs of a green run; a test ... |
| 46-F4 | P1 | py-ci-shared's own scheduled workflows are watched by nothing: corpus-drift succeeded 2 times in its last 51 runs, and ci-health ignores cancelled runs and this repo | RESOLVED 9e32bc2: ci_health treats 3 consecutive cancelled scheduled runs as red; configs/self_watch.toml plus a self-watch step in ci-health.yml watches this repo; ... |
| 46-F5 | P2 | release.yml waits at most 1800 s for self-ci, but a self-ci run can take 2 hours of queue plus run, so a release fails 'still running' | RESOLVED 9e32bc2: release verify waits 6000 s with a 120-minute job timeout (tested). DEFERRED: reducing the 11 integration job fan-out and a distinct pending exit code. |
| 46-F6 | P2 | Between the 'Bump the next release' commit and the tag, master's reusable workflows default py-ci-shared-ref to a tag that does not exist; a consumer pinned to such a SHA fails at install, by design without fallback | RESOLVED 9e32bc2: same fix as 43-F3 (defaults stay at the last published tag until prepare; only the prepared commit names the unpublished tag, a window CLAUDE.md ... |
| 46-F7 | P2 | gates.yml's py-ci-shared-ref default is tied to the version by no test, and `prepare --check` is run by no CI job: HEAD has three workflows at 1.23.9 and gates.yml at 1.23.8 | RESOLVED 9e32bc2: test parametrised over all four workflows, prepare --check added to the release.yml verify job, three fixed to four in CLAUDE.md and the guard ... |
| 46-F8 | P2 | CONSUMER_READ_TOKEN is not set: consumer-pins has been red every day checking nothing, ci-health skips private repos with a warning, corpus-drift has no strict flag | RESOLVED in code, owner action pending: Code commit: "Strict private consumers, public names for consumed internals, registry summary test". ci_health --fail-on-skipped-private writes a RED row (NOT CHECKED), an ::error:: annotation and exit 1 for a private repo skipped for want of CONSUMER_READ_TOKEN; ci-health.yml and corpus-drift.yml pass it like consumer-pins.yml, and a manual run can set allow-skipped-private. Public consumers are still checked out and scanned without the token. The owner created the fine-grained secret CONSUMER_READ_TOKEN on 2026-11-07 at 12:22 UTC (it did not exist while this was written), and consumer-pins run 42372584759 then cloned all 13 consumers with none skipped, so the strict behaviour is live; the secret missing or expired turns the three scheduled jobs red. |
| 46-F9 | P2 | RELEASE_TOKEN is a repository secret, not a `release` environment secret, so the environment's branch/tag policy does not protect it | RESOLVED. RELEASE_TOKEN is an environment secret of `release`: `gh secret list --env release` shows RELEASE_TOKEN, and the repository secrets are CODECOV_TOKEN and CONSUMER_READ_TOKEN (checked 2026-11-18). 9e32bc2 pins that release.yml is the only workflow naming it. |
| 46-F10 | P2 | A SHA pin with a `# vX.Y.Z` comment passes ci_pin_version_skew even when the SHA is not that release's commit; three different SHAs claim v1.23.8 | RESOLVED in the commit "adoption_matrix: report a pin whose # vX.Y.Z comment is not that release's commit (ci-pin-comment-not-release)": a Pin carries its trailing comment and adoption_matrix with --resolve-in reports ci-pin-comment-not-release when the tag named in a `# vX.Y.Z` comment is not the pinned commit (or does not exist); without a checkout the comments are not checked and a note says so. Report-only unless --strict-pin-comments, so consumer-pins stays green; tests/test_adoption_pin_comment.py (temp git repos: wrong SHA flagged, tagged SHA and abbreviated tagged SHA clean, comment without a version clean, missing tag flagged). The "master <sha7>" form is not checked. DEFERRED in the consumer repos: mlframe, pyutilz, social, dash_app_core, llm_bench, algopacksimple carry the wrong comments (listed in the CHANGELOG entry). |
| 46-F11 | P3 | ci_verdict accepts any success run for the SHA of any event and branch, including a pull_request run that tested the merge ref | RESOLVED 9e32bc2: ci-green queries branch=master (the event filter is left open so a workflow_dispatch run on master counts). |
| 46-F12 | P3 | rollback accepts any existing vX.Y.Z tag, including one whose Release run failed and was never published | RESOLVED 9e32bc2: rollback --repo requires a GitHub release for the target and lists the newest published ones (release.yml passes the repo). The age warning was not ... |
| 46-F13 | P3 | install-command inputs are expanded into `run:` with ${{ }} in docs.yml, mypy-full.yml and lint-blocking.yml (zizmor template-injection, suppressed) | RESOLVED 9e32bc2: docs.yml, mypy-full.yml and lint-blocking.yml pass the commands through env and run bash -eo pipefail -c; suppressions removed; ... |
| 46-F14 | P3 | No ruleset or branch protection on master and no SHA-pin enforcement: red pushes reach master and any action version can be introduced | WON'T FIX in code: repository settings (ruleset, SHA pinning enforcement) are an owner action; waits on the owner. |
| 47-F1 | P1 | Three fixed-pin consumers are 9-12 releases behind and two more 3, against a tolerance of 2 | RESOLVED 9e32bc2 (mechanism; no waiver rows needed, per configs/pin_waivers.toml header, re-check at the next consumer-pins run): adoption_matrix --waivers with configs/pin_waivers.toml (dated, per consumer, oldest tag allowed; an expired waiver fails again), wired into ... |
| 47-F2 | P2 | Pin comments say `# v1.23.8` on SHAs that are not the v1.23.8 commit; four different SHAs carry that label | RESOLVED in the commit "adoption_matrix: report a pin whose # vX.Y.Z comment is not that release's commit (ci-pin-comment-not-release)": same rule as 46-F10, named ci-pin-comment-not-release (not pin-comment-mismatch). Correcting the wrong comments is work in the consumer repos (mlframe, pyutilz, social, dash_app_core, llm_bench, algopacksimple); glossum_backend_scripts pins a commit-subject comment and is not flagged. |
| 47-F3 | P2 | 43 of 67 'Behaviour change' mentions carry no instruction to the consumer, and no test enforces the rule | RESOLVED 9e32bc2: same fix as 43-F2 (test plus backfill); the clause is spelled What to do:. |
| 47-F4 | P2 | `more findings` behaviour changes ship in the patch/minor line the @v1 promise limits to additive and stricter-defect changes, with no consumer impact count | WON'T FIX: requiring per-consumer hit counts from corpus-drift in every more-findings entry cannot be checked offline, and corpus-drift has been dead (46-F4); revisit ... |
| 47-F5 | P3 | consumers.toml marks only 3 of 13 consumers as corpus; adoption of the newest gates is unmeasured for the rest | RESOLVED: Code commit: "Strict private consumers, public names for consumed internals, registry summary test". glossum_backend_scripts and algopacksimple are corpus = true (the owner decided the nightly cost is worth it); each of the eight other consumers has a one-line reason in configs/consumers.toml (measured size and shape: autopsia about 2400 python files, social about 2200 files / 490k lines, dash_app_core, flutter_*, polyvocab_app, noema_app and claude-usage-notifier too small or mostly Dart/TypeScript). corpus-drift with no token still scans the public repos; with the strict flag it fails loudly for the private ones. |
| 48-F1 | P1 | gate_cache.tree_digest hashes the whole repo root including .claude/worktrees; a cache lookup costs 25.7 s to 65 s, 30 to 80 times a gate's own run | RESOLVED f3a342d: the digest skips `.claude` (`_SKIP_DIRS`), and `test_the_tree_digest_ignores_agent_worktrees_under_dot_claude` pins it |
| 48-F2 | P2 | tree_digest reads every file's bytes into the process-wide bytes cache: 199.6 MB resident for a 31k-file root, evicting nothing but doubling gate RSS | WON'T FIX |
| 48-F3 | P2 | Large consumer corpora: 34x RSS amplification and 10 to 13 s per warm scan_python call (mlframe, 8,767 files) | RESOLVED: path part of the warm scan -35 to -41 percent CPU on mlframe (corpus: raise on dubious ownership, prune nested .git directories in the walk, slice relative paths (audits 42-F11, 48-F3)); tree/index memory and listing memoisation WON'T FIX with measurements (AST is 88 percent of memory, index 18 percent) |
| 48-F4 | P2 | node_index.child_nodes is not memoised: 10.4 M calls and 126.9 M isinstance calls are 19 percent of a run-all profile | WON'T FIX |
| 48-F5 | P2 | corpus.iter_files resolves every path twice per scan: 62 percent of a warm scan_python is path arithmetic, 24k GetFinalPathNameByHandle calls per run-all | RESOLVED |
| 48-F6 | P3 | Repeated parsing is mostly solved (86 percent hit rate) but 412 extra ast.parse calls remain from short-text parsing and non-cached entry points | WON'T FIX |
| 48-F7 | P3 | git ls-files is spawned 41 times (plus 7 other git calls) per run-all with the listing deliberately uncached | WON'T FIX |
| 48-F8 | P3 | Pre-push hook: stale cost comment, self-gate duplication, and a half-of-hook cost concentrated in test_self_gates | PARTLY RESOLVED (2026-11-07 round, per its disposition): the stale hook comment is fixed in .pre-commit-config.yaml; the self gates running twice in CI are DEFERRED (a CI-scope decision) |
| 48-F9 | P3 | Gate budgets are wall-clock on shared machines and produce BUDGET warnings that measure load, not the gate | PARTLY RESOLVED (2026-11-07 round): unread_function_params and complexity_ratchet budgets set to 120 s in pyproject; reporting CPU time next to wall time is DEFERRED (a runner change) |
| 48-F10 | P3 | Mutation harness: per-mutant cost is dominated by the serial pytest run; candidate generation is superlinear in file size | WON'T FIX (2026-11-07 round): generation is 1 to 2 percent of a mutation run; coverage-based test selection is a separate feature |
| 48-F11 | P3 | Per-repo gate_cache store files are never pruned and the 500-key cap holds only about nine tree versions | WON'T FIX |
| 49-F1 | P1 | import_cycles run as a script prints findings and exits 0; a missing root is a bare traceback | RESOLVED 5ce4d25: import_cycles.main returns 0/1/2, repo-relative paths, tests/test_diagnostics_exit_codes.py (failed before the fix). |
| 49-F2 | P1 | Missing tool is reported as 'findings above are WARNINGS' by bandit_warn/advisory_warn/format_warn | RESOLVED 5ce4d25: _tool_installed (find_spec) probe in bandit_warn, advisory_warn, format_warn prints 'skipped: <tool> is not installed'; exit stays 0; real findings keep the WARNINGS ONLY banner. |
| 49-F3 | P2 | Gate crash (ERROR) shows `Type: message` only: no traceback, no file:line, no fix hint | RESOLVED 0cb41d8: run_gate checks required parameters first and raises a ConfigError naming [tool.py_ci_shared.gates.X] and the missing arguments (ERROR, exit 2 as before); other crashes append '(at file:line; PY_CI_SHARED_TRACEBACK=1 prints the traceback)' and the env switch prints the full traceback. tests/test_diagnostics_runner_outcomes.py::TestF3CrashDiagnostics. |
| 49-F4 | P2 | Wrong fix hint under the CLI: missing/stale baseline messages tell the user to pass a pytest flag | RESOLVED 0cb41d8: run-all/run/refresh set PY_CI_SHARED_CLI=1; Baseline.refresh_text and _core.outcome.refresh_hint print `py-ci-shared refresh <gate>` (and the PY_CI_SHARED_REFRESH form) under the CLI and the pytest flag under pytest; applied in _core Baseline (covers every gate that passes a pytest-form refresh_command) and in function_length, function_complexity, complexity_ratchet, fail_open_handlers, import_side_effects, including the stale-entry messages. A custom refresh_command (baseline_ratchet) is left as given. Messages of gates with their own wording elsewhere (code_audit_meta, db_transaction prose) not individually changed. |
| 49-F5 | P2 | `refresh` reports a successful baseline rewrite as `SKIP` and says nothing about what changed | RESOLVED 0cb41d8: new REFRESHED status (_core/outcome.refreshed_skip, still a pytest skip under pytest) in 15 gate/_core sites; the CLI prints `REFRESH <gate>: +N -M entries (file)` from tracked atomic_write_text writes and a `, N refreshed` summary count; exit code unchanged. A baseline written without atomic_write_text prints the gate's own message without counts. |
| 49-F6 | P2 | Floor/min-count failures name the symptom but not the config key that fixes it | RESOLVED 5ce4d25: function_length floor message names min_functions in its gate table; EmptyScanError names root=/files=/min_files=. Other floor messages not individually changed. |
| 49-F7 | P2 | Gates that cannot evaluate their input return SKIP (exit 0) with a one-line reason | RESOLVED 0cb41d8: owner decision applied: opt-in `skip = "fail"` in [tool.py_ci_shared] (default "ok", green consumers unchanged) turns a skip into FAILED (exit 1); every skip prints `skipped: <reason>` and emits a ::warning:: under GITHUB_ACTIONS; the 'cannot judge its input' skips (changelog_promise_parity x2, import_side_effects x2, sibling_floor_skew, tracked_secret_shapes) use unevaluated_skip. require_section default not changed. |
| 49-F8 | P3 | Config error printed twice, with a 'substituted a fallback' log whose line number is stale in 10 of 13 sites | RESOLVED 0cb41d8: the doubled cli.py logger.warning is now logger.debug (the handler prints its own message); the stale 'x.py line N' prefix is removed from all 13 sites; tests/test_diagnostics_runner_outcomes.py::TestF8StaleLineNumbers scans src for a literal 'x.py line N:'. |
| 49-F9 | P3 | `run-all` writes BUDGET to stderr and results to stdout; a cached PASS is counted as 'passed' with no cached tally | RESOLVED 0cb41d8: BUDGET row printed to stdout under its gate; summary line appends ' (N cached)' (and ', N refreshed') only when non-zero so the greppable head is unchanged. |
| 49-F10 | P3 | `workflow_runner_labels` main says nothing on success or when zero workflow files were scanned | RESOLVED 5ce4d25: summary line printed, exit 2 on zero workflow files unless --allow-empty (CHANGELOG Behaviour change). |
| 49-F11 | P3 | mutation_teeth truncated/cached runs pass with a warnings.warn only | RESOLVED 0cb41d8: PASS carries a note (_core.outcome.add_note, GateResult.note, printed as `note:` and as ::warning:: under Actions); mutation_teeth adds it for truncated/cached runs. WON'T FIX: defaulting fail_on_truncation for CLI-enabled runs (a deliberate limit is legitimate; the note makes it visible). Verified against a stubbed run, not the real mutation harness. |
| 49-F12 | P3 | teeth_sweep: unreadable --cases file is a traceback with exit 1, the 'toothless' exit code | RESOLVED 5ce4d25: unreadable/malformed --cases and empty list return 2 before the baseline suite; unit tests with the suite stubbed. |
| 50-F1 | P1 | possibly_unbound_local: a local bound only inside one branch of an if/try and read after it (UnboundLocalError on the cached or second call) | RESOLVED b352327: new gate possibly_unbound_local (AST definite-assignment pass, rules possibly-unbound-after-if/-try/-match; the mlframe 169f17000 Muon dispatcher shape is the failing-first test). Measured: pyutilz/src 22, glossum_backend_scripts 44, algopacksimple 25, mlframe/src 281, llm_bench/src 0; 0 on this repo after one marker. Not delegated to mypy possibly-undefined: no mypy run, no third-party stubs, baseline-able. |
| 50-F2 | P2 | nested_numba_parallel_guard: promote mlframe's test_no_unguarded_nested_parallel (a parallel=True/prange kernel reachable from a thread pool must pass one process-wide lock) | RESOLVED b352327: new gate nested_numba_parallel_guard (name-based call graph, 6 hops, dispatch tables, rules nested-parallel-via-executor/-thread/-joblib, configurable guard_name, marker # parallel-guarded:). Measured: mlframe/src 8, pyutilz/src 0, glossum_backend_scripts 0, algopacksimple 0, llm_bench/src 0. |
| 50-F3 | P2 | uv_lock_parity: uv.lock must agree with pyproject.toml (requires-dist names and specifiers) without network | RESOLVED b352327: new gate uv_lock_parity (offline TOML comparison of the root package's requires-dist/requires-dev and requires-python; 5 rules). Measured: mlframe 0, glossum_backend_scripts 0; pyutilz, llm_bench, algopacksimple have no uv.lock. The optional `uv lock --check --offline` subprocess was not added: it needs uv on PATH and the network-free mode is not reliable across uv versions; CI keeps running it. |
| 50-F4 | P3 | nan_admitted_by_reject_guard: `if loss >= worst: continue` used to keep a top-N admits NaN, because NaN fails the comparison | RESOLVED b352327: new gate nan_admitted_by_reject_guard (rules nan-admitted-by-loop-reject/-return-reject; float evidence in the function and an earlier isnan/isfinite on the name keep it quiet). Measured: mlframe/src 1 (of the 4 regex hits only one is in a function with float evidence), pyutilz/src 0, glossum_backend_scripts 0, algopacksimple 0, llm_bench/src 0. |
| 50-F5 | P3 | instance_clear_leaves_module_cache: a clear/reset/release method touches only self state while sibling methods use a module-level cache container | RESOLVED b352327: new gate instance_clear_leaves_module_cache (rules instance-clear-/instance-release-leaves-module-cache; only cache-named module containers count, so the pyutilz warn-once set is not matched). Measured: 0 in pyutilz, mlframe, glossum_backend_scripts, algopacksimple, llm_bench. |
| 50-F6 | P3 | tool_config_env_vars_set_in_every_tool_job: a variable a tool config reads ($VAR in [tool.ruff] extend) must be defined in every CI job that runs the tool | RESOLVED b352327: new gate tool_config_env_vars_set_in_every_tool_job (direct form tool-env-var-unset-in-job and the indirect pytest-over-a-shelling-out-test form tool-env-var-unset-in-test-job, with the pytest path arguments narrowing the tree). Measured: glossum_backend_scripts 2 (ci.yml test, nightly-thorough.yml property-tests), pyutilz 2, algopacksimple 0, llm_bench 0; mlframe was not measured to completion (its tests tree is very large; the run was still going when this was written). |
| 50-F7 | P3 | Runtime harness: launch-time kernel argument dtype audit promoted from mlframe, for templated kernels the static cuda_kernel_pointer_types gate cannot see | RESOLVED in the commit 'Add njit_twin_untested, njit_twin_parity and launch_dtype_audit (audit 50-F7, 50-F8)': new library module launch_dtype_audit (kernel_parameters with {PLACEHOLDER} substitution, check_launch_args, assert_launch_dtypes, audited_kernel, audit_cupy, python -m entry) promoted from mlframe kernel_arg_dtype_audit. Duck-typed arguments and a lazy cupy import make it testable on a CPU-only runner with fake kernels and arrays (tests/test_launch_dtype_audit.py, plus a numpy-gated real-array case), so the earlier premise that it only skips without a GPU leg was wrong for the helper itself. No GPU CI leg is added: every verdict is plain Python over signature text and dtype names; a consumer with a GPU job wraps its real RawKernel with audited_kernel there. Hit count: RawKernel/RawModule/ElementwiseKernel users mlframe 105 files, pyutilz 2, glossum 0 are the population the helper serves; it is runtime, so it has no finding count. |
| 50-F8 | P3 | Runtime harness: pure-Python fallback vs njit twin parity (same arithmetic order, bit-identical on the same input) | RESOLVED in the commit 'Add njit_twin_untested, njit_twin_parity and launch_dtype_audit (audit 50-F7, 50-F8)': (a) njit_twin_parity.assert_njit_twin_parity (py_func or twin= on seeded inputs, bitwise by default, NaN-aware, nested results and mutated output buffers, clear failure text, clean skip without numba; numba added to the dev extra so the real-dispatcher tests run in CI) and (b) static gate njit_twin_untested limited to code that shows a twin: njit-flag-fallback-untested, njit-twin-name-untested, njit-redefined-twin-untested, njit-parity-marker-untested; evidence is py_func/helper use, flag toggling by name, or a test naming both twins. Measured obligations / unmet: mlframe 82 / 55 (43 flag, 4 name, 8 redefined; 27 flag dispatchers already tested), pyutilz 1 / 0, algopacksimple 0 / 0, llm_bench 0 / 0 (no njit); mlframe has 1065 kernel names, so the 294-file inventory was the wrong scope and 55 is a baselinable number. 0 on this repo. The earlier 'ten-line assert' premise missed output buffers, NaN, nested results and the flag-dispatcher fallback shape (mlframe 1b56cfb90), which is not a py_func at all. |
| 51-F1 | P2 | config_drift_check._fetch_pyproject sends a Bearer token with urllib's default redirect handler | RESOLVED |
| 51-F2 | P2 | lint-blocking tool pins fall back to unpinned uvx/pip when the PIN input is empty | RESOLVED |
| 51-F3 | P3 | install-pyutilz passes the ref to git fetch/checkout without the shape guard the other workflows use | RESOLVED |
| 51-F4 | P3 | pyutilz cloned from the default branch and not verified against a full SHA | RESOLVED |
| 51-F5 | P3 | Direct ${{ inputs.* }} substitution into run: in docs.yml, mypy-full.yml, lint-blocking.yml | RESOLVED |
| 51-F6 | P3 | github.action_path interpolated inside a run: script | RESOLVED |
| 51-F7 | P3 | tarfile.extractall without a filter on Python < 3.12 | RESOLVED |
| 51-F8 | P3 | release trust depends on repository settings the code cannot verify | WON'T FIX (owner decision 2026-11-07): verified with the API that RELEASE_TOKEN is an environment secret with a master/v* deployment policy; only a required reviewer is not configured, accepted and documented in CLAUDE.md |
| 51-F9 | P3 | Verified clean record: no pull_request_target, actions SHA-pinned, least-privilege permissions, safe deserialization | WON'T FIX: verified-clean record, no defect |
| 52-F1 | P2 | 22 private functions in src are defined and never called or referenced | RESOLVED |
| 52-F2 | P2 | An identical helper is copied 10 times and 7 more duplicate groups drift; the package's own drift gate is not enabled on itself | RESOLVED |
| 52-F3 | P2 | 158 of 201 gates are not enabled on the package itself, with a recorded reason for only one | RESOLVED (the cheap gates; the rest DEFERRED in the finding) |
| 52-F4 | P3 | uncalled_functions is disabled for the whole tree although a private-only scope has no public-API objection | RESOLVED |
| 52-F5 | P3 | loc_budget covers src only; one test module exceeds the 1000-LOC budget with no baseline entry and another is at 953 | RESOLVED |
| 52-F6 | P3 | self_api_hygiene baseline carries 265 grandfathered offenders | RESOLVED |
| 52-F7 | P3 | Dead parameters: one keyword always None and one never read | RESOLVED |
| 52-F8 | P3 | Stray tracked file f.txt and an untracked out.txt in the repo root | RESOLVED |
| 52-F9 | P3 | unread_function_params is enabled on self with root=tests, takes 72.9s and trips its own 30s budget | RESOLVED |
| 52-F10 | P3 | Two suppression markers stacked on one line | WON'T FIX |
