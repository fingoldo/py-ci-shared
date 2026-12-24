# 40 gate_false_negatives: round 2026-12-22 (U)

Commit audited: 9c77ed4 (v1.23.27), scope: non-CUDA gates and code_audit scanners added or changed since 48e49b1.
Method: read the docstrings and core logic of `unpruned_tree_walk.py` and `append_only_log_shrink.py`, then ran the actual
functions on small scratch inputs under `D:/Temp/AppData/Local/Temp/claude/s/082196310064/scratchpad/audit_U/40/probe/`
and `.../40/aol/` (scratch git repo). Probe scripts run with `python -X utf8`, one process at a time.

## 40-U1 (P2) unpruned-tree-walk is silenced by the word "worktrees" anywhere in the function body
- **Evidence:** `src/py_ci_shared/unpruned_tree_walk.py` (the `_PRUNE_EVIDENCE` check in `find_unpruned_tree_walk`) skips a
  function when `any(token in body for token in ("worktrees", "iter_files_pruned"))`. The test is a substring match over the
  raw function source, so comments and docstrings count. Probe file `probe/pkg/walk_cases2.py`, both functions have a
  documented `repo_root` and an unpruned `repo_root.rglob("*.py")`:
  - `def k`: body contains `# worktrees are not relevant here`. Gate output: no finding.
  - `def l`: docstring `"""repo_root is the repo root. Ignores worktrees."""`. Gate output: no finding.
  The same walk without the word (`walk_cases.py` `def a`) is reported:
  `walk_cases.py:6: [unpruned-tree-walk] \`a\` walks the repository root \`repo_root\` without pruning ...`
- **Impact:** a consumer audit that walks the repo root and mentions worktrees in a comment or docstring passes silently,
  which is the 19 to 30 minute slowdown the gate exists to stop (pyutilz test_no_unpruned_tree_walk).
- **Proposed fix:** match the evidence on code only: test for a real pruning call (a `Compare`/`Constant` "worktrees" in a
  filter, or a call to `iter_files_pruned`) using the AST, not a substring of the source. Add a regression test with a
  docstring that says "worktrees" and an unpruned walk; it must fail. BEHAVIOUR CHANGE: a consumer function that only
  mentions worktrees in a comment turns red. Expected, and the fix is to prune.
- **Verdict (skeptic):** PARTLY, P3. The word `worktrees` or `iter_files_pruned` in a comment or docstring of the function silences the gate. This follows the rule the docstring states (a text test on the function source), so it is a weak heuristic in a deliberately narrow gate, not a wrong verdict in normal use. Fix note: Drop comments and the docstring from the text before the search. Do not require a `Compare`/`Constant` as proposed: a pruning helper such as `if not in_worktrees(p)` is accepted today (probed n=0) and would turn red. Identifiers that contain the word must still count.
- **Disposition:** RESOLVED in 699d01d. Comments and docstrings are taken out before the search for `worktrees` or `iter_files_pruned`; an identifier or a string that holds the word still counts, so a helper like `in_worktrees(p)` stays accepted.

## 40-U2 (P3) unpruned-tree-walk misses a walk of a local alias, a subpath expression, and `glob.glob`
- **Evidence:** `src/py_ci_shared/unpruned_tree_walk.py` `_walks` and `_walked_name` only accept the parameter name, `Path(p)`,
  `os.fspath(p)`, and `os.walk(p)`, and the attribute check `_WALK_ATTRS = {"rglob","glob","walk"}` only looks at the
  receiver of the call. Probe `probe/pkg/walk_cases2.py`, the gate reports nothing for:
  - `def h`: `root = repo_root; return list(root.rglob("*.py"))`
  - `def i`: `return list((repo_root / "src").rglob("*.py"))`
  - `def j`: `return glob.glob(os.path.join(str(repo_root), "**", "*.py"), recursive=True)`
- **Impact:** a root walk through an alias, a subpath, or the `glob` module is not checked, so the worktree multiplier can
  come back through these shapes.
- **Alternative reading:** the docstring lists only the forms `p.rglob`, `p.glob`, `p.walk`, `Path(p).rglob`, `os.walk(p)`.
  Aliases and subpaths are outside the stated scope, so this is a P3 gap, not a contract breach.
- **Proposed fix:** resolve a local name assigned once from the root parameter (or from `Path(root)`), treat `root / x`
  as a walk of `root`, and accept `glob.glob`/`glob.iglob` with a first argument that contains the root. Add probe cases
  to the test file. Not a behaviour change for green consumers unless they already contain such a walk.
- **Verdict (skeptic):** PARTLY, P3. Only the alias case is a gap (`root = repo_root` or `root = Path(repo_root)`, then `root.rglob(...)`). The subpath and `glob.glob` cases cannot enter `.claude/worktrees`, so silence there is correct. Fix note: Resolve a one-hop alias of the root only. Treating `root / x` or `glob.glob` as a root walk would add false positives; `glob` matters only with `include_hidden=True`. Cheap related gaps: `Path(p).resolve().rglob` and a positional-only parameter are also missed (both probed n=0).
- **Disposition:** RESOLVED in 699d01d. The root is followed through `Path(root)`, `root.resolve()` and a name assigned once. A subpath and `glob.glob` stay unreported, as the skeptic advised: they cannot enter the worktrees.

## Considered and not raised
- `append_only_log_shrink`: checked with a scratch git history. A 3-row to 1-row plain commit is reported
  (`shrank from 3 to 1 rows in commit 'two'`), a 2 to 1 shrink is reported, and a file deleted by a commit is reported as 1 to 0.
  The trailer `Append-Only-Shrink:` with an empty value is not a waiver, which matches the docstring. No finding.
- Missing root for `append_only_log_shrink`: `git log` fails with a `GitError` (exit 128). That is loud, not a silent pass.
- Missing root for `unpruned_tree_walk`: `CorpusError: corpus root does not exist`. Loud, not a silent pass.
- `unpruned_tree_walk` on a parameter not named in the docstring: not checked by design (docstring-gated, stated in the module docstring).
- `unpruned_tree_walk` nested function: found (`def c` with inner walk). No finding.
- `unpruned_tree_walk` async def: found (`async def b`). No finding.
- `unpruned_tree_walk` marker without a reason: reported with the suffix. No finding.

## Not covered
- Read, not run: `sql_where_mixed_and_or`, `thread_lifecycle`, `route_literal_after_catchall`, `global_write_via_reexport_alias`,
  `required_call_kwargs`, `workflow_installs_pinned`, `tool_config_dead_entries`, `tracked_env_packages`,
  `deprecated_docstring_without_warn`, `estimator_mixin_order`, `fit_at_test_module_import`, `pandas_frame_copy_default`,
  `pytest_defaults_declared`, `code_audit/optional_dep_test_import`, `code_audit/salted_hash_seed`,
  `code_audit/unread_declared_field`, `code_audit/network_timeout`, `tracked_secret_shapes`. None was probed with its own
  keyword, alias, nested-scope, async, class-body, multi-line, quote-case, or empty-root inputs. This is the main gap of this report.
- The shape list in the brief (async, class body, multi-line form, keyword spelling) was applied only to
  `unpruned_tree_walk` (async, nested, class method) and `append_only_log_shrink` (history shape, trailer case).
- No check of the PR-level CI or the TRACKER dispositions for dimension 40; the previous 2026-11-16 report of this dimension was not read.

## Second pass (U-round 2026-12-22, continued): probes of the added and changed gates
Probes: `<scratch>/audit_U/40/probe2/` (`h.py` harness, `sql.py`, `g2.py`, `g3.py`, `g4.py`, `g5.py`), each case a small tree under `probe2/cases/<gate>/<case>/`, one python process at a time, `python -X utf8`. Output quoted is the actual return of the public `find_*` function.

## 40-U3 (P2) fit_at_test_module_import passes silently on a missing or mistyped tests root
- **Evidence:** `src/py_ci_shared/fit_at_test_module_import.py:73` calls `scan_python(files, root=root, min_files=0)`, so no floor applies. Probe: `find_fit_at_test_module_import(<root>/tests)` where the directory is named `test/`, which holds `test/test_a.py` with a module-level `M().fit(1, 2)`. Actual output: `n=0` (no exception). The same with a nonexistent path returns `n=0`.
- **Impact:** a consumer that writes `assert_no_fit_at_test_module_import("tests")` in a repo whose folder is `test` (or after a rename) gets a green gate while the slow fit at import is still there. The 40-T2, 40-T3 and 40-R3 fixes give the same floor to the sibling gates; this one was not covered by them.
- **Proposed fix:** raise `EmptyScanError` (or a `CorpusError`) when `tests_root` does not exist or yields zero test files, with `min_files` defaulting to 1 as the other find/assert pairs do. BEHAVIOUR CHANGE: a consumer whose tests root is empty or missing turns red. Expected.
- **Verdict (skeptic):** REFUTED, P3. The gate does not pass on a missing or empty tests root. Only the bare `find_*` helper returns an empty list there; `assert_no_fit_at_test_module_import` raises EmptyScanError. Fix note: No gate fix is needed. Optional tidy-up: give the finder the same `min_files` parameter as its sibling finders.
- **Disposition:** REFUTED. The gate raises EmptyScanError on a missing or empty tests root; only the bare finder returns an empty list. Nothing changed.

## 40-U4 (P2) route_literal_after_catchall misses a literal route written with keyword path, an f-string path, api_route, add_api_route or add_route
- **Evidence:** `src/py_ci_shared/route_literal_after_catchall.py:41` (`_METHODS = {get, post, put, delete, patch}`) and `:63` (`dec.func.attr in _METHODS`) accept only the decorator form with a method attribute. Probe (router `router`, `/words/{sense_id}` declared before `/words/search`):
  - `@router.get(path='/words/{sense_id}')` then `@router.get(path='/words/search')`: `n=0` (the same with positional path is reported, `n=1`).
  - `@router.get(f'/{P}/{{sense_id}}')` with `P='words'` then a literal: `n=0`.
  - `@router.api_route('/words/{sense_id}', methods=['GET'])` then `@router.get('/words/search')`: `n=0`.
  - `router.add_api_route('/words/{sense_id}', a, methods=['GET'])` then `router.add_api_route('/words/search', b, methods=['GET'])`: `n=0`.
- **Impact:** the glossum 2026-07-21 shadowing bug (the catch-all answers `/words/search`, no error raised) passes the gate when the route is written with `path=` or with `api_route`/`add_api_route`/`add_route`. The docstring states the rule per "HTTP method", not per decorator spelling.
- **Alternative reading:** the docstring names "a router object and HTTP method" but does not list decorator spellings. Keyword `path=` and `api_route` are the same route, so I do not treat them as out of scope.
- **Proposed fix:** read the path from the first positional argument or the `path=` keyword; read the method from `methods=` for `api_route`; treat `add_api_route(path, endpoint, methods=...)` and `add_route(path, endpoint, methods=...)` calls on a named router as registrations in source order; for an f-string, fold the constant parts and treat each placeholder as a parameter. BEHAVIOUR CHANGE: a consumer with such a shadowing route turns red. Expected.
- **Verdict (skeptic):** CONFIRMED, P2. Fix note: `path=`, `api_route` and `add_api_route` are cheap to add. A route with several methods must be compared per method, and `methods` defaults to GET. Source order of `add_api_route` calls is registration order only within one scope, so do not pair calls from different functions. The f-string part is optional: a placeholder in an f-string is an unknown literal prefix, not a route parameter. Treating it as a parameter, as proposed, would create false shadows; compare only equal unparsed segments.
- **Disposition:** RESOLVED in 8fa7770. `path=`, a path held in a constant, `api_route`, `add_api_route`, `add_route`, `head`, `options`, `trace` and websocket routes are read, and routes are compared per method. tests/test_route_gate_against_fastapi.py compares the verdict with the real router.

## 40-U5 (P2) sql_where_mixed_and_or misses AND and OR mixed inside a parenthesis group
- **Evidence:** `src/py_ci_shared/sql_where_mixed_and_or.py:85-99` (`_level_words`) counts AND/OR only at `depth == 0` relative to the WHERE, and `_where_levels` (line 121) starts from the WHERE. Probe: `Q = "SELECT * FROM t WHERE (a = 1 AND b = 2 OR c = 3)"` gives `n=0`. The same level mixed without the outer bracket, `WHERE a = 1 AND b = 2 OR c = 3`, is reported (`n=1`).
- **Impact:** the bracketed group is the same precedence trap: `WHERE (lang = :l AND text = :t OR sense = :s)` binds the OR to the whole group, and the walk does not look inside it. The docstring says "For each WHERE the walk tracks parenthesis depth" and "A level holding both AND and OR is a finding"; a group is a level.
- **Alternative reading:** the author may have meant only the WHERE's top level. The docstring's own wording ("tracks parenthesis depth", "a level") does not restrict the check to depth 0, so I read it as in scope.
- **Proposed fix:** for every parenthesis group inside a WHERE clause, apply the same AND/OR count to its direct children (skip `BETWEEN`, `CASE`, and `IN (...)` lists, which have no AND/OR). BEHAVIOUR CHANGE: a consumer with a mixed group turns red. Expected; the fix is to bracket the side.
- **Verdict (skeptic):** PARTLY, P3. AND and OR mixed inside a parenthesis group of a WHERE is not reported. The tracked rule (50-T2) is 'a WHERE whose top level mixes AND and OR', so this is an extension of the rule. The module docstring is ambiguous about it. Fix note: The proposed fix needs care. A group that holds a subquery has its own WHERE, so `(SELECT ... WHERE p = 1 AND q = 2 OR r = 3)` would be reported twice, and an AND in a subquery JOIN plus an OR in its WHERE would be a false mix. Stop the count at SELECT/WHERE inside a group and keep the BETWEEN and CASE counters per group. Say in the docstring that groups are covered.
- **Disposition:** RESOLVED in d3320a7. Every bracketed group of a WHERE is judged on its own level; a subquery in a group starts a level of its own, so its WHERE is not mixed into the outer one. Agrees with sqlglot on 396 generated statements.

## 40-U6 (P2) required_call_kwargs accepts a keyword that is set to None, so `connect(dsn, timeout=None)` passes
- **Evidence:** `src/py_ci_shared/required_call_kwargs.py:43` (`{"call": "asyncpg.connect", "any_of": ("timeout",)}`) and `:60` (the keyword test looks at the name only). Probe: `await asyncpg.connect(dsn, timeout=None)` gives `n=0`. `await asyncpg.connect(dsn)` gives `n=1`.
- **Impact:** asyncpg treats `timeout=None` as no timeout, which is exactly the unbounded wait the gate exists to stop (the docstring's own example). The same repo's `network_timeout` gate (40-T5) already counts `timeout=None` as missing, so the two gates disagree on one shape.
- **Alternative reading:** the docstring says a keyword "by name" passes. That describes the name test, not the value, so it does not exempt `None`. A consumer that really wants no timeout can write a reasoned marker.
- **Proposed fix:** a keyword whose value is the constant `None` does not satisfy `any_of`, unless the rule opts in with a value list. BEHAVIOUR CHANGE: a consumer with `timeout=None` turns red. Expected.
- **Verdict (skeptic):** PARTLY, P3. `asyncpg.connect(dsn, timeout=None)` and `create_pool(dsn, command_timeout=None)` pass. The documented contract accepts a keyword 'by name', so this is a gap in the asyncpg preset, not a bug in the general rule. Fix note: Do not reject None for every rule: the table is generic and None can be a valid value for another callee (the docstring's own example is `stanza.Pipeline` with `package`). Add a per-rule flag such as `none_is_missing` and set it on the two asyncpg rows.
- **Disposition:** RESOLVED in eb01d6c. The two asyncpg rows carry `"none_is_missing": True`; other rules keep accepting `None`, which can be a valid value.

## 40-U7 (P3) workflow_installs_pinned: a git-install line is unpinned by scheme, and `git+ssh://` passes
- **Evidence:** `src/py_ci_shared/workflow_installs_pinned.py:10` (the rule names `git+https://` only). Probe (`.github/workflows/ci.yml`, one step): `pip install git+ssh://git@github.com/o/p.git` gives `n=0`. The same with `git+https://` and no pin gives `n=1`. `git+http://` is reported (`n=1`).
- **Impact:** a floating SSH dependency in CI is the same reproducibility failure as the https one, and it passes.
- **Alternative reading:** the docstring names `git+https://...` as the form, so the SSH form is outside the literal text. It is a P3 gap, not a contract breach.
- **Proposed fix:** match `git\+\w+://` and the scp-like `git+git@host:` shape, and require the `@<40-hex>` or `@${VAR}` suffix on every one. BEHAVIOUR CHANGE: a consumer with an unpinned SSH install turns red.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Use an explicit scheme list (https, http, ssh, git). The proposed `git\+\w+://` also matches `git+file:///...`, a local path. The message uses `url.split('@')[0]`, which would print `git+ssh://git` for an ssh URL; the same truncation already happens for `git+https://git@github.com/...`.
- **Disposition:** RESOLVED in 461c5a3. The schemes are listed (https, http, ssh, git), and the message cuts the reference off the URL, not at the first `@`. `git+file://` stays alone.

## 40-U8 (P3) workflow_installs_pinned: the `# unpinned-ok:` text inside a run string silences the line
- **Evidence:** `src/py_ci_shared/workflow_installs_pinned.py:12` (the marker is documented as a comment) and the marker lookup on the line (around `:73`). Probe: `- run: echo '# unpinned-ok: x' && pip install git+https://github.com/o/p.git` gives `n=0`.
- **Impact:** an `echo` or a `name:` text that mentions the marker turns off the check for the install on that line. The sibling gates (sql_where_mixed_and_or, route_literal_after_catchall) read the marker from source comments and are not fooled by a string in the same position (probed: the SQL string case gives `n=1`).
- **Proposed fix:** take the marker only from a YAML comment (the part after an unquoted `#`), not from anywhere in the line text. BEHAVIOUR CHANGE: none for green consumers unless they put the marker in a string.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Take the text after the first unquoted `#`. Do not limit it to YAML comments as the proposal words it: inside a `run: |` block the marker is a shell comment, which YAML sees as scalar text, and it is accepted today (probed n=0 on `pip install git+https://... # unpinned-ok: r`).
- **Disposition:** RESOLVED in b88fbc5. The marker is read from the text behind the first unquoted `#`, in a YAML line and in a `run: |` block.

## 40-U9 (P3) global_write_via_reexport_alias misses a tuple-unpacking write to the alias
- **Evidence:** `src/py_ci_shared/global_write_via_reexport_alias.py:94` builds the write list from `node.targets` and keeps only `isinstance(t, ast.Attribute)` at top level; a `Tuple` target is not expanded. Probe: `from . import facade as _f` then `_f._LIMIT, x = 5, 1`: `n=0`. The plain `_f._LIMIT = 5` is reported.
- **Impact:** the facade copy is rebound and the owning module is not, with no error. Realistic only with a multiple-assignment; rare.
- **Proposed fix:** flatten `Tuple`/`List` targets (and `Starred`) before the attribute test. BEHAVIOUR CHANGE: none expected.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Flatten Tuple, List and Starred targets. The label 'BEHAVIOUR CHANGE: none expected' is not strictly right: a consumer with such a write turns red. The function-local import gap in the missed list is more realistic and should be fixed with it.
- **Disposition:** RESOLVED in 95ecc3c. Tuple, list and starred targets are flattened.

## 40-U10 (P3) deprecated_docstring_without_warn accepts a warning that runs on one path only
- **Evidence:** `src/py_ci_shared/deprecated_docstring_without_warn.py` accepts any `warnings.warn` call in the body (AST walk). Probes: `def old(x): """Deprecated."""; if x: warnings.warn("x")` gives `n=0`; the same with `warn` only inside a nested `def g()` gives `n=0`; a `return` before a later `warn` (`if x: return 1` then `warn`) gives `n=0`.
- **Impact:** callers that take the other path get no warning; the docstring's stated purpose ("must warn at call time") is not met.
- **Alternative reading:** the docstring says the body "calls `warnings.warn`", which the gate meets. Whether a conditional warn counts is not stated; I rate this P3.
- **Proposed fix:** require a `warn` call that is a top-level statement of the function body (or precedes every return); a nested def does not count. BEHAVIOUR CHANGE: a consumer with a conditional warn turns red. Expected.
- **Verdict (skeptic):** PARTLY, P3. A `warnings.warn` that sits only inside a nested function that may never run is accepted. A conditional warn, or a warn after an early return, is accepted by the documented rule. Fix note: Exclude only nested def and lambda bodies. Requiring a top-level warn would turn legitimate code red: a warn-once guard (`if not _warned:`), a warn inside `with` or `try`, or a function where only one argument form is deprecated.
- **Disposition:** RESOLVED in 760f7c6. A `warnings.warn` in a nested function counts only when a part that runs names that function. A conditional warning stays accepted, as documented.

## 40-U11 (P3) thread_lifecycle does not see a threading.Thread subclass or threading.Timer
- **Evidence:** `src/py_ci_shared/thread_lifecycle.py` checks `threading.Thread(...)` call sites only. Probes: `class W(threading.Thread): def run(self): pass` then `W().start()` gives `n=0`; `threading.Timer(5, print).start()` gives `n=0`.
- **Impact:** a non-daemon `Timer` or a Thread subclass keeps the interpreter alive at exit, the pyutilz hang this gate was written for.
- **Alternative reading:** the docstring says "Each ``threading.Thread(...)`` call", so both are outside the literal scope. Timer is a Thread subclass, so I raise it as P3 only.
- **Proposed fix:** treat a class whose base resolves to `threading.Thread` as a Thread constructor site, and accept `threading.Timer` with the same rules. BEHAVIOUR CHANGE: a consumer with a non-daemon Timer turns red.
- **Verdict (skeptic):** PARTLY, P3. Thread subclasses and threading.Timer are outside the documented rule ('Each ``threading.Thread(...)`` call'). Covering them is a scope extension. Fix note: A subclass often sets the flag itself (`super().__init__(daemon=True)`, or `self.daemon = True` in `__init__`), so the fix must read the class body or it creates false positives. `Timer` takes no `daemon=` argument, so the accepted forms are `.daemon = True`, `.cancel()` and `.join()`.
- **Disposition:** RESOLVED in ac5cf2c. `threading.Timer` and the classes of the module that derive from `Thread` are judged; a subclass that sets `daemon` itself is accepted.


## 40-U12 (P2) hardcoded_seed_in_library misses a function that overwrites its own seed parameter with an int literal
- **Evidence:** `src/py_ci_shared/hardcoded_seed_in_library.py` (`find_hardcoded_seed_in_library`, line 366). Probe (`probe2/g6`, `g8`): `def split(X, y, random_state=None): random_state = 42; return train_test_split(X, y, random_state=random_state)` gives `n=0`. The same bug with the literal written in the call (`random_state=42`, the docstring's own example) gives `n=1`, and a local `s = 7; default_rng(s)` inside `def f(seed=None)` gives `n=1`.
- **Impact:** the caller's seed is discarded exactly as in the docstring's example: every call is the same split and a seed sweep measures nothing. The silent-bug class the gate exists for passes when the literal is assigned to the parameter name first.
- **Proposed fix:** treat an assignment of a foldable int constant to the seed parameter's name (unconditional, before the callee) as the literal reaching the callee; when the parameter is read again, the assigned value is the seed. BEHAVIOUR CHANGE: a consumer that reassigns its seed to a constant turns red. Expected.
- **Verdict (skeptic):** CONFIRMED, P2. Fix note: Count only an unconditional assignment in the function's own top-level body, before the callee, with no other rebind. `if random_state is None: random_state = 42` must stay clean (it gives n=0 today and is the standard default idiom); so must `seed = 42 if seed is None else seed`. Simply removing the `not in params` test would break the first form.
- **Disposition:** RESOLVED in f994a3d. Only an unconditional assignment in the function's own top-level body counts; `if random_state is None: random_state = 42` stays accepted.

## 40-U13 (P3) console_unicode does not read a keyword message argument
- **Evidence:** `src/py_ci_shared/code_audit/console_unicode.py` (`scan_console_unicode`, line 178; the docstring says "first string-literal argument"). Probe: `log.info(msg="✓ done")` with `log = logging.getLogger()` gives `n=0`. The positional `log.info("✓ done")` gives `n=1`.
- **Impact:** a non-ASCII message passed by keyword to a logger crashes on a cp1252 console, and the scan is silent. Rare in practice.
- **Alternative reading:** the docstring names the first positional string literal, so a keyword is outside the literal text. I raise it as P3.
- **Proposed fix:** also take the `msg=` keyword of a logger call (and the first string of `print`'s `*args`). BEHAVIOUR CHANGE: a consumer with such a call turns red.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Read `msg=` for logger methods and `message=` for click.echo. The impact text overstates: a logging handler catches the encode error and prints a traceback to stderr, so a logger call loses the message but does not crash the program. The proposed `print(*args)` part has no demonstration in the report; `print(*['✓'])` does give n=0.
- **Disposition:** RESOLVED in bbc8ec2. `msg=` of a logger method, `message=` of `click.echo` and an unpacked list are read.

## 40-U14 (P3) salted_hash_seed misses an aliased seed callee and a hash value that reaches the seed through a local name
- **Evidence:** `src/py_ci_shared/code_audit/salted_hash_seed.py` (`scan_salted_hash_seeds`, line 63; the seed callee set is line 21). Probes: `from random import seed as sd` then `sd(hash(n))` gives `n=0`; `s = hash(n)` then `random.seed(s)` gives `n=0`. The direct `random.seed(hash(n))` gives `n=1`.
- **Impact:** a per-process salted seed passes when the seed function is imported under another name (the same alias class fixed for other gates in 40-T13 and 40-T15), or when the hash is first stored in a local.
- **Alternative reading:** the docstring enumerates "a call's seed argument or keyword or an assignment to a seed-named target", so the local-name hop is not in the enumerated list. The alias case is the same callee and is in scope.
- **Proposed fix:** resolve the seed callee through `ImportAliases`; track a local name assigned from `hash(...)` into a later seed argument (one hop). BEHAVIOUR CHANGE: a consumer with such a seed turns red.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Compare the last segment of the resolved name in addition to the bare name, so spellings that match today keep matching. Keep the local hop to a name assigned once in the same function.
- **Disposition:** RESOLVED in bbc8ec2. The callee is resolved through its import, and one local name that is assigned once is followed.

## 40-U15 (P3) unread_declared_field does not see a dataclass decorator imported under an alias
- **Evidence:** `src/py_ci_shared/code_audit/unread_declared_field.py:34-40` (`_is_dataclass` accepts a bare `dataclass` name or a `.dataclass` attribute only). Probe: `from dataclasses import dataclass as dcl`, `@dcl class C: used: int = 0; dead: int = 0`, with `c.used` read: `n=0`. The same class with `@dataclass` gives `n=1` (`dead` reported).
- **Impact:** a dead field in an aliased dataclass passes. The docstring describes the rule for "public dataclass fields", which this class is.
- **Proposed fix:** resolve the decorator through the module's `ImportAliases`. BEHAVIOUR CHANGE: a consumer with an aliased dataclass and an unread field turns red.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Resolve the decorator through ImportAliases and keep the present name test as a fallback, so `pydantic.dataclasses.dataclass` and a re-exported `dataclass` stay covered.
- **Disposition:** RESOLVED in bbc8ec2. The decorator is resolved through its import; the name test stays as a fallback for a re-exported `dataclass`.

## 40-U16 (P3) missing_network_timeout does not see `socket.create_connection` without a timeout
- **Evidence:** `src/py_ci_shared/code_audit/network_timeout.py:169-172` (the docstring says "HTTP/socket calls" and lists HTTP callees only). Probe: `import socket; socket.create_connection(("h", 1))` gives `n=0`. `requests.get(url)` with the same shape gives `n=1`.
- **Impact:** an unbounded socket connect passes the gate that exists to stop hangs on an unresponsive network.
- **Alternative reading:** the list in the docstring names HTTP clients only; "socket" may refer to `requests`' socket behaviour. The word "socket" in the summary is the reason I raise it as P3.
- **Proposed fix:** add `socket.create_connection` (timeout is its second positional argument or the `timeout=` keyword) and `socket.socket(...).connect` on a socket built without `settimeout`. BEHAVIOUR CHANGE: a consumer with an unbounded socket connect turns red.
- **Verdict (skeptic):** PARTLY, P3. `socket.create_connection` without a timeout is not covered. The docstring lists the covered callees and all are HTTP clients, so this is a coverage extension. Fix note: Adding `socket.create_connection` is safe if the second positional argument is accepted as the timeout; the present `_has_timeout` reads keywords only. Leave out the proposed `socket.socket(...).connect` part: it needs flow analysis, and `socket.setdefaulttimeout` or non-blocking sockets would give false positives. Changing the word 'HTTP/socket' in the docstring is a cheaper alternative.
- **Disposition:** RESOLVED in 69e39ed. 14 callables of the standard library are covered, `socket.create_connection` among them. A timeout given by position and `socket.setdefaulttimeout` are accepted. Compared with the real signatures in the test.

## 40-U17 (P3) predictable_tmp_path misses gettempdir imported under an alias
- **Evidence:** `src/py_ci_shared/predictable_tmp_path.py:270` (`find_predictable_tmp_path`), the operand match on `gettempdir`. Probe: `from tempfile import gettempdir as g` then `LOCK = os.path.join(g(), "x.lock")` gives `n=0`. The same with `tempfile.gettempdir()` gives `n=1`.
- **Impact:** a predictable lock or cache name under the shared temp directory passes (the X-12 hijack this gate exists for).
- **Proposed fix:** resolve the callee through `ImportAliases`. BEHAVIOUR CHANGE: a consumer with such a path turns red.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Extend the `_mktemp_bindings` pattern to `gettempdir`. The source prefilter word `tempdir` still matches the import line, so the file is not skipped.
- **Disposition:** RESOLVED in 53079ae. `gettempdir` and `mktemp` are known under every import name, `tempfile.tempdir` too.

## 40-U18 (P3) possibly_unbound_local does not report a `for`/`while` binding or an `except ... as e` name read after the construct
- **Evidence:** `src/py_ci_shared/possibly_unbound_local.py` (`find_possibly_unbound_local`, line 493). Probes: `for x in xs: pass` then `return x` gives `n=0`; `while c: x = 1; c = False` then `return x` gives `n=0`; `try: pass` / `except ValueError as e: pass` then `return e` gives `n=0` (`e` is unbound when the try succeeds and is deleted after the handler). The `if`-arm form gives `n=1`.
- **Impact:** a zero-iteration loop or a try that succeeds raises `UnboundLocalError` (or `NameError`) on the path the gate does not model.
- **Alternative reading:** the docstring's parenthetical names "one `if`/`try`/`match` arm"; loops are not named, so the `for`/`while` half is a P3 scope question. The `except ... as e` case is a try arm and is in the stated scope.
- **Proposed fix:** treat a `for`/`while` body binding as possibly unbound after the loop, and treat an `except ... as name` as bound only on the handler path. BEHAVIOUR CHANGE: a consumer with such a read turns red.
- **Verdict (skeptic):** REFUTED, P3. Both halves are outside the rule. Loop bindings are excluded on purpose, and an `except ... as e` name is unbound on every path after the construct, not on some paths. Fix note: No change. The proposed loop rule would reverse a deliberate decision and turn green consumers red.
- **Disposition:** REFUTED. Loop bindings are left out on purpose, and an `except ... as e` name is unbound on every path after the construct. Nothing changed.

## Considered and not raised (second pass)
- `sql_where_mixed_and_or`: `$$` plpgsql bodies are not checked; the docstring blanks them. A marker word inside a SQL comment is not honoured (correct), and a marker without reason is a finding (probed).
- `sql_where_mixed_and_or`: empty root raises `EmptyScanError`; `min_files=0` opts out (documented).
- `thread_lifecycle`: a `join` in a nested function of the same function, and a join inside a lambda, is accepted; the docstring says "in the enclosing function", so I did not raise it.
- `thread_lifecycle`: `u = t; u.daemon = True` silences the check (an alias of the object, found). That is a false negative of the thread gate's FP direction and belongs to dimension 41; not raised here.
- `estimator_mixin_order`: a mixin after `BaseEstimator` in a base two levels up is not seen; the docstring says "v1 reads direct bases only".
- `fit_at_test_module_import`: `partial_fit`, a lambda body, and a `tests/helpers.py` module are not checked; the docstring names `.fit(` and the `test_*.py`/`*_test.py`/`conftest.py` scope.
- `required_call_kwargs`: a `**mapping` unpack is accepted (documented).
- `deprecated_docstring_without_warn`: a deprecated function nested in another function is not checked (not a public name); a `@dep(...)` alias of `typing_extensions.deprecated` is accepted and correct.
- `route_literal_after_catchall`: `router_names` must be given; an empty tuple is a usage error (documented).
- `pandas_frame_copy_default`: `copy=None` counts as given (accepted, docstring says "a copy= keyword").
- `pytest_defaults_declared`: a missing pyproject.toml raises `EmptyScanError` (loud), not a silent pass.
- `tool_config_dead_entries`: a DEP002 entry in PEP 503 form is accepted (correct); ruff, coverage and mypy dead globs are reported; an inline-table pyproject is read (correct).
- `console_unicode`: `from sys import stdout` and `import sys as s` with `reconfigure` are treated as exempt or not (probed: reported). `reconfigure` on stdout exempts stdout prints (correct).
- `credential_logging`: a `.split("@")` or `redact(...)` hint on the same line exempts (documented). The vocabulary does not include `creds`; that is a vocabulary choice, not raised.
- `network_timeout`: `urlopen(url, None, 5)` is reported though the third positional is the timeout. That is a false positive, dimension 41.
- `salted_hash_seed`: a name such as `rng_salt = hash(...)` is not a seed target (the docstring says seed-named).
- `unread_declared_field`: `getattr(c, "dead")` counts as a read (the field is not reported); that is the lenient side and not a documented exclusion, but it is correct behaviour (the field is read).
- `unsafe_deserialization`: `pickle.Unpickler(fh).load()` is reported, `joblib.load`, `dill`, `cloudpickle`, `marshal`, `torch.load` without weights_only and `np.load(allow_pickle=True)` are reported; a `find_class` allowing whole modules is reported.
- `machine_specific_paths`: a DSN with a password literal, a `C:\Users\...` path, a `/home/<user>/` path and a `D:/.cache/` path are reported; a path in a docstring is not (documented).
- `possibly_unbound_local`: `if c or (x := 1): return x` (read inside the guarded body, not after the construct) gives 0 findings. The docstring says "read after the construct"; raised as not in scope.
- `possibly_unbound_local`: `x = 1; del x; return x` gives 0; that is always-unbound, not a some-paths case, so outside the docstring.
- `tracked_env_packages`: an `Env/` directory (capital letter) is not reported, which matches the code_audit walk's case-sensitive prune; a `build/` package is reported; a non-Python file under `env/` is not reported (documented: Python files only). An untracked file under `env/` was reported in one probe (n=1 with only `src/pkg/a.py` tracked); that is the FP direction, not raised here.
- `optional_dep_test_import`: a guarded `try: import lightning` is accepted; a `conftest.py` and a non-`test_` module are out of the stated scope; `pytest.importorskip` after the import is reported (correct).
- `workflow_installs_pinned`: a `git clone` whose SHA is in a `$REF` shell variable is accepted (the checkout is a variable, documented as `${VAR}`-style); a `pip install -r requirements.txt` that carries a git line is out of scope ("in a line" of the workflow file).

## Not covered (second pass)
- Read, not run: `effect_assertion_parity` (940 lines), `unresolved_module_attributes` (662 lines), `ci_install_covers_entry_imports` (637 lines), `code_audit/getattr_unknown_attribute` (352 lines). Their `git diff 48e49b1..HEAD` was not walked line by line; no new exemption in them was probed.
- `git_dependency_pins`: every probe raised `SourceReadError` ("cannot read: Permission denied") in this sandbox, so no verdict was obtained; the failure is loud, not a silent pass. Not analysed further.
- `code_audit/network_timeout` and `console_unicode` diffs were checked only through the shapes listed above; the `git diff` exemption list was read for console_unicode, not for network_timeout.
- `machine_specific_paths`: the four rules were probed on one shape each (no multi-line string or f-string DSN beyond the ones listed).
- `hardcoded_seed_in_library`: the folded-constant shapes (`**`, `<<`) and the `from numpy.random import` alias were probed only in the earlier round (40-T20); not re-probed.
- The brief's shapes applied per gate are in the table below; a cell marked "not probed" was not run.

## Gate x shape table (what the second pass ran)
Columns: R = reported as expected, M = missed (finding above), D = documented limit or out of stated scope (not raised), NP = not probed.

| Gate | plain | keyword / alias / from-import | async, class body, nested, try | multi-line, quote, f-string | marker, string marker, no reason | empty / unparsable root | Verdict |
|---|---|---|---|---|---|---|---|
| sql_where_mixed_and_or | R | R (keyword arg) | R | R (lower case, implicit concat, comment, text(), f-string) | R (no-reason, string marker) | R (EmptyScanError; min_files=0 opts out) | parens M (U5); plpgsql D |
| thread_lifecycle | R | M alias-free only; subclass/Timer M (U11) | R | R | R | R (EmptyScanError) | U11 |
| route_literal_after_catchall | R | M keyword path (U4) | R | R (dquote, multiline); f-string M (U4) | R (marker, no reason) | R | U4 |
| global_write_via_reexport_alias | R | R (from-import sub) | R | R | NP | NP | tuple target M (U9); setattr D |
| required_call_kwargs | R | R (alias, from-alias) | R | R | R (marker, string) | R | timeout=None M (U6) |
| workflow_installs_pinned | R (block, flow, quoted key, folded) | NP | NP | R; git+ssh M (U7) | string marker M (U8); no-reason R | R (EmptyScanError) | U7, U8 |
| tool_config_dead_entries | R (ruff, deptry, mypy, coverage) | R (PEP 503 DEP002) | NP | R (coverage inline table) | NP | NP (git ls-files needed for the run; not probed for empty root) | none |
| tracked_env_packages | R (tracked env, build) | NP | NP | NP | NP | R (CorpusError) | none |
| deprecated_docstring_without_warn | R | R (from-import warn, warnings alias) | R (async) | NP | R (no reason) | R (EmptyScanError) | conditional/nested warn M (U10) |
| estimator_mixin_order | R | R (alias, from-alias, attr) | R (nested, try) | R (multiline) | R (waiver, no reason) | NP | two-level base D |
| fit_at_test_module_import | R | R (keyword call) | R (class body, default, decorator) | R (multiline) | NP | nonexistent root M (U3) | U3 |
| pandas_frame_copy_default | R | R (data=, from-import, alias) | R | R | NP | R (EmptyScanError) | none |
| pytest_defaults_declared | R | R (TOML array, inline, dotted) | NP | R | NP | R (loud) | none |
| code_audit/optional_dep_test_import | R (lightning) | R (from, alias) | R (in-try guard D) | NP | R (importorskip) | R (no tests: 0, no floor) | class body D |
| code_audit/salted_hash_seed | R | M alias callee, local hop (U14) | R | R | NP | NP | U14 |
| code_audit/unread_declared_field | R | M aliased decorator (U15) | R | R | R (short reason, 19+ rule) | NP | U15 |
| code_audit/console_unicode | R | M keyword msg (U13) | R | R (f-string, concat, multi-line) | NP (no marker in the module) | NP | U13 |
| code_audit/credential_logging | R | R (extra=, msg=) | R | R (multi-line, f-string, format) | R (redaction hint D) | NP | none |
| code_audit/network_timeout | R | R (alias, session, urlopen) | R (async) | R | NP | NP | socket M (U16); timeout=None R |
| code_audit/getattr_unknown_attribute | NP | NP | NP | NP | NP | NP | not covered |
| hardcoded_seed_in_library | R | R (keyword, alias callee) | R (method, async) | NP | NP | NP | seed reassigned M (U12) |
| machine_specific_paths | R (C:\Users, /home, D:, DSN) | NP | NP | R (DSN f-string D) | NP | NP | none |
| ci_install_covers_entry_imports | NP | NP | NP | NP | NP | NP | not covered |
| unresolved_module_attributes | NP | NP | NP | NP | NP | NP | not covered |
| possibly_unbound_local | R (if, try, match, import-in-if, finally) | NP | R (async) | NP | NP | NP | for/while and except-as M (U18); in-body walrus D |
| effect_assertion_parity | NP | NP | NP | NP | NP | NP | not covered |
| predictable_tmp_path | R (join, Path, f-string, concat, format) | M gettempdir alias (U17) | R | R (multi-line) | R (per-user exempt) | NP | U17 |
| git_dependency_pins | NP (SourceReadError, Permission denied in sandbox) | NP | NP | NP | NP | NP | not covered |
| unsafe_deserialization | R (pickle, load, loads, dill, cloudpickle, marshal, joblib, torch) | R (from-alias, module alias) | R (async, class body, try) | R (np.load multi-line) | NP | NP | none |

## Defects the skeptic found while verifying

## 40-U19 (P2) append_only_log_shrink passes silently on a shallow clone, which is the default checkout in CI
- **Evidence:** src/py_ci_shared/append_only_log_shrink.py `_commits` (the `if len(parts) >= 2` filter) and `find_append_only_log_shrinks`. Scratch repo with commit one (log.jsonl, 3 rows) and commit two (1 row). On the full clone the gate reports `log.jsonl shrank from 3 to 1 rows in commit 'two'`. On `git clone --depth 1 file:///...` of the same repo it returns [] and assert_append_only_log_shrink passes; `git rev-parse --is-shallow-repository` prints true. The boundary commit has no parent, so `_commits` drops it. actions/checkout uses fetch-depth 1 by default (from general knowledge, not run here), so a consumer that wires the gate with the default checkout compares nothing. Neither the module docstring, the registry summary nor the CHANGELOG entry mentions this, and tests/test_append_only_log_shrink.py has no shallow case. Sibling gates handle it: stale_comment_age refuses a shallow clone and names `fetch-depth: 0`, and version_tag_currency adds the same hint. Fix: raise when the repository is shallow, except when max_commits is fully covered by the available history. BEHAVIOUR CHANGE for a consumer on a shallow checkout. The report's `Considered and not raised` entry calls this gate clean, but it did not test this case.
- **Disposition:** RESOLVED in 0be7b25. A shallow clone is an error that names `fetch-depth: 0`.

## 40-U20 (P3) append_only_log_shrink: a `paths` pattern that matches no file passes silently
- **Evidence:** src/py_ci_shared/append_only_log_shrink.py `find_append_only_log_shrinks` (paths argument). On the scratch repo that has a real shrink, `find_append_only_log_shrinks(repo, paths=("*.josnl",))` returns []. A mistyped or stale path makes the gate check nothing, with no error. Alternative reading: a repo that uses DEFAULT_PATHS may legitimately have no JSONL file, so the check should apply only to paths the caller passes explicitly.
- **Disposition:** RESOLVED in 0be7b25. A configured path that no commit ever touched is an error.

## 40-U21 (P3) unpruned_tree_walk reports a non-recursive `repo_root.glob("*.toml")` and a narrow `repo_root.glob("src/**/*.py")` (false positives)
- **Evidence:** src/py_ci_shared/unpruned_tree_walk.py `_WALK_ATTRS` and `_walks` (the glob pattern is never inspected). Probe 40v/probe/pkg/more.py: `more.py:9 [unpruned-tree-walk] nonrec_glob walks the repository root repo_root without pruning .claude/worktrees` for `repo_root.glob("*.toml")`, and the same at line 13 for `repo_root.glob("src/**/*.py")`. Neither call can enter .claude/worktrees. This repo's own guard, tests/test_no_unpruned_tree_walk.py, has `for p in root.glob('*.py')` as an explicit clean case and flags glob only when the pattern starts with `**`. The gate docstring lists `p.glob` without this distinction. No current walk in the six repos checked is affected.
- **Disposition:** RESOLVED in 699d01d. A glob is judged by where it can reach: `*.toml` and `src/**/*.py` are left alone.

## 40-U22 (P3) unpruned_tree_walk reports a walk that correctly prunes the whole `.claude` directory
- **Evidence:** src/py_ci_shared/unpruned_tree_walk.py `_PRUNE_EVIDENCE = ("worktrees", "iter_files_pruned")`. Probe more.py:17: `[p for p in repo_root.rglob("*.py") if ".claude" not in p.parts]` is reported as `without pruning .claude/worktrees`, although every worktree path contains the part `.claude`. Alternative reading: the docstring says the source must name `worktrees`, so this follows the documented rule, but the message is false for this code. This repo's own pruned walkers drop `.claude` as a directory name, per the comment above HELPER_MODULES in tests/test_no_unpruned_tree_walk.py.
- **Disposition:** RESOLVED in 699d01d. Pruning `.claude` as a whole counts as pruning the worktrees in it.

## 40-U23 (P3) unpruned_tree_walk does not recognise a repository root documented in numpy style
- **Evidence:** src/py_ci_shared/unpruned_tree_walk.py `_documented_roots` (regex `[^.\n]*` between the name and the phrase). Probe `numpy_doc`: a docstring with `repo_root : Path` and `The repository root.` on the next line, plus an unpruned `repo_root.rglob("*.py")`, gives no finding. The regex needs the name and the phrase on one line. Alternative reading: the docstring says the phrase must be `next to the parameter's name`, which can mean the same line, so this is a coverage gap and not a contract breach.
- **Disposition:** RESOLVED in 699d01d. The parameter section of a numpy-style docstring is read.

## 40-U24 (P2) thread_lifecycle reports threads that are joined, when they are appended to a list or assigned with an annotation
- **Evidence:** src/py_ci_shared/thread_lifecycle.py:84-97 (_owner_of). False positive. `ts = []; ts.append(threading.Thread(target=print)); for x in ts: x.join()` in one function gives n=1. `t: threading.Thread = threading.Thread(target=print); t.start(); t.join()` gives n=1. `self.ts.append(threading.Thread(...))` with `for t in self.ts: t.join()` in stop() gives n=1. The docstring says a thread joined in the enclosing function is accepted. `_owner_of` knows only a plain Assign and a list comprehension.
- **Disposition:** RESOLVED in ac5cf2c. Threads kept in a list or a dict and joined in a loop, and threads assigned with an annotation, are accepted.

## 40-U25 (P2) workflow_installs_pinned reports a clone that is pinned with a quoted variable or with a checkout option
- **Evidence:** src/py_ci_shared/workflow_installs_pinned.py:42 (_PINNED_CHECKOUT). False positive. In one run block after `git clone`: `git -C p checkout "$SHA"`, `git -C p checkout "${SHA}"`, `git -C p checkout -q <40-hex>` and `git -C p checkout --detach <40-hex>` each give n=1. The unquoted `checkout ${SHA}` gives n=0. The regex needs the SHA or `$` directly after `checkout `. Quoting the variable is normal shell practice. `@${{ env.SHA }}` in a pip URL also gives n=1.
- **Disposition:** RESOLVED in 461c5a3. The command is split as the shell does it, so quotes, a checkout option and a pin held in a variable are understood. `$(command)` is no pin.

## 40-U26 (P3) required_call_kwargs: the preset's reason for asyncpg.connect is false, the bare call has a 60 s default timeout
- **Evidence:** src/py_ci_shared/required_call_kwargs.py:4 and :43. The docstring says '``asyncpg.connect(dsn)`` without ``timeout`` waits without bound'. inspect.signature on installed asyncpg 0.31.0 shows `timeout=60`, applied as `async with compat.timeout(timeout)`. So the preset reports a bounded call (n=1) and accepts the unbounded `timeout=None` (n=0). The `create_pool` / `command_timeout` row is right for connect's `command_timeout=None` default.
- **Disposition:** RESOLVED in eb01d6c. The reason of the preset names the 60 s default for connecting and what it does not cover.

## 40-U27 (P3) global_write_via_reexport_alias ignores an alias imported inside a function
- **Evidence:** src/py_ci_shared/global_write_via_reexport_alias.py:44 (_module_bindings reads tree.body only). `def f():\n    from . import facade as _f\n    _f._LIMIT = 5` gives n=0; the same with a module-level import gives n=1. The docstring sets no module-level limit on the import. Lazy imports that avoid an import cycle have this shape.
- **Disposition:** RESOLVED in 95ecc3c. Imports inside functions are read, each for its own function.

## 40-U28 (P3) route_literal_after_catchall does not treat a typed converter such as {s:str} as a parameter
- **Evidence:** src/py_ci_shared/route_literal_after_catchall.py:42 (_PARAM). `@router.get('/words/{s:str}')` before `@router.get('/words/search')` gives n=0; `{s}` gives n=1. `_PARAM` excludes every segment with a colon, while the docstring excludes only `{name:path}`. In Starlette `{s:str}` is the same as `{s}`. `{s:int}` must stay excluded for a non-numeric literal.
- **Disposition:** RESOLVED in 8fa7770. `{name:str}` is a parameter; a `:path` route stays outside the comparison in both directions, as documented.

## 40-U29 (P3) route_literal_after_catchall pairs routes of two different local routers with the same variable name
- **Evidence:** src/py_ci_shared/route_literal_after_catchall.py (_routes, owner is the bare name). False positive. `def mk1(): @router.get('/words/{s}') ...` and `def mk2(): @router.get('/words/search') ...` in one file give n=1, although each factory function would hold its own router. The docstring says 'Per router object'.
- **Disposition:** RESOLVED in 8fa7770. A router is known by the scope that binds it, not by its name.

## 40-U30 (P3) salted_hash_seed misses the keyword random_seed
- **Evidence:** src/py_ci_shared/code_audit/salted_hash_seed.py:22 (_SEED_KEYWORDS). `f(random_seed=hash(n))` gives n=0. `_SEED_KEYWORDS` holds only seed, random_state and rng_seed, while the sibling gate hardcoded_seed_in_library lists random_seed (CatBoost, added for 40-F3). `PCG64(hash(n))` also gives n=0.
- **Disposition:** RESOLVED in bbc8ec2. `random_seed=` is one of the seed keywords.

## 40-U31 (P3) predictable_tmp_path misses a percent-formatted path
- **Evidence:** src/py_ci_shared/predictable_tmp_path.py:87 (_builds_path accepts Div and Add only). `L = '%s/x.lock' % gettempdir()` gives n=0, while the f-string, `+` and `.format` forms are covered by the gate and its tests. `os.path.join(tf.tempdir, 'x.lock')` with `import tempfile as tf` also gives n=0, because the attribute test needs the literal name `tempfile`.
- **Disposition:** RESOLVED in 53079ae. A path built with `%` is read.

## 40-U32 (P3) workflow_installs_pinned misses `git -c <opt> clone`
- **Evidence:** src/py_ci_shared/workflow_installs_pinned.py:39 (_CLONE). `- run: git -c http.extraheader=x clone https://github.com/o/p` gives n=0. The regex needs `git clone` with only whitespace between the words. This form is used to pass an auth header for a private repo.
- **Disposition:** RESOLVED in 461c5a3. Options between `git` and `clone` are skipped with their values.
