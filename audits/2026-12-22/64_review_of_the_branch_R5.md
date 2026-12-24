# R5: the code audit, its shared base and the scanners m to z (9c77ed4..ba2919a)

Old is 9c77ed4, new is ba2919a. Every sample was run in both versions unless the entry says NOT RUN. All checks named here are on by default.
Paths are below src/py_ci_shared/code_audit/.

## R5-1 (P1, regression) test_asserts_against_production_constant.py:39: constants of the standard library count as constants of the code under test
Sample: `import signal`, `proc = run()`, `assert proc.returncode == -signal.SIGTERM` in a test.
Old: nothing. New: P2, "the expected value here is derived from `SIGTERM`, the same constant the code under test reads".
Also old 0, new 1: `== stat.S_IRUSR | stat.S_IWUSR`, `== logging.INFO + 5`, `== fcntl.LOCK_EX | fcntl.LOCK_NB`, `== subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP`.
With `from signal import SIGTERM` both versions report it.
Impact: ordinary assertions about exit codes, file modes and lock flags turn a ratchet red. No such line in finance_00, llm_bench_00 and pyutilz.
Fix: in `_production_constant` leave out every standard module (`sys.stdlib_module_names`, 3.10+), or accept only a module that `_base.file_in_tree(module, root)` finds.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

## R5-2 (P2, regression) mutable_defaults.py:233: a condition that changes is taken as unchanging, a caller mutation is missed
Sample: `for i in range(3): first = i == 0; if first: acc = rows; if not first: acc.append(i)`.
Old: P0 parameter_aliasing_mutation. New: nothing. The same for `if flag: y = x` / `flag = not flag` / `if not flag: y.append(2)` with a parameter `flag`,
for a loop over `first, batch` pairs, and for a parameter that the loop body sets to False.
Fix: `bound` (line 250) counts stores only. Count each parameter as a binding, and treat a name as changing when a binding of it sits in a loop.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

## R5-3 (P2, regression) nondiscriminating_test.py `_has_any_check` (finding made at line 182): an own assertion helper is judged by its name in the other module
Sample: `from helpers import check_all as assert_all`; the test calls `assert_all(r)`. Old: nothing. New: P1 "no-assert".
Fix: accept `final_name(node.func)` as well as `aliases.called(node)`.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

## R5-4 (P2, regression) machine_dependent_test.py:77: a test with its own fake clock is reported as depending on the machine
Sample: `t0 = clock.monotonic(); clock.advance(5); t1 = clock.monotonic(); assert t1 - t0 == 5`. Old: nothing. New: P2 wall_clock_assertion.
The inline form `clock.monotonic() - t0` is reported by both.
Fix: ask `(aliases.qualified_name(node) or "").startswith("time.")` for the attribute form too. `loop.time()` of an event loop then needs an entry of its own.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

## R5-5 (P2, regression) machine_dependent_test.py:276: an attribute bound only under `if` or `try` counts as present everywhere
Sample: pkg/compat.py binds `loads` under `if sys.version_info >= (3, 11):`; a test reads `pkg.compat.loads` and deletes it. Old: P1. New: nothing.
The same for `try: from tomllib import loads / except ImportError: pass` and `if os.name == 'nt': def loads`.
Fix: in `_is_always_there` count only names bound by direct statements of the module body.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

## R5-6 (P3, regression) resource_handle_safety.py (finding made at line 115): `from webbrowser import open as open_browser` is reported as an unclosed file
Old: nothing. New: P2. Fix: decide by the full name; `_OPENERS` in unpicklable_resource_state.py already lists the file openers.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

## R5-7 (P2) mutable_defaults.py:275: the two arms of one `if` inside a loop count as exclusive
Sample: `for i, part in enumerate(parts): if i == 0: acc = rows / else: acc.append(part)`. Old and new: nothing, although the second pass changes the caller's list.
As two statements (`if i == 0:`, `if i != 0:`) both versions report it.
Fix: arms are exclusive only when no loop encloses both statements, or when the names of the condition are bound outside that loop.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

## R5-8 (P3) unreachable_import_fallback.py:148: the guard around an own compiled submodule is called dead
Sample: pkg/__init__.py `VERSION = 1`; pkg/mod.py `from . import VERSION`, `try: from . import _speedups / except ImportError: _speedups = None`. Old and new: Low.
Fix: an own package makes a name certain only when its module binds that name.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

## R5-9 (P3, regression) salted_hash_seed.py: 0.70 s before, 6.62 s now on pyutilz
One pass, other jobs on the machine. All 68 scanners m to z: 68.1 s before, 91.8 s now; finance_00 7.7 and 10.8 s; llm_bench_00 10.3 and 7.5 s.
Cause not isolated: the first scanner that needs a shared index pays for it. Profile first.

- **Disposition:** RESOLVED in aad49b9. Only files that name `hash` are parsed.

## R5-10 (P3, NOT RUN) _base.py:385: a `#` inside the reason of an exemption cuts it off
By reading: `-- the C# client sends it that way` leaves `the C`, under 20 characters, so the marker stops working.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

## Leads that were not run
- `_base.is_cached` asks for `aliases.called(decorator)` alone: `from pkg.caching import disk_cache as cache` may no longer count as cached.
- per_call_state_on_shared_instance (opt-in): a class built inside `@cached_property`, `once` or `memoize` may now count as shared.
- `git_ignored`: one path that git refuses (a Windows junction) may make `git check-ignore` fail as a whole; then every ignored file is read.
- optional_dep_test_import: `importorskip` inside a method may count as a guard. The sample used cupy, which is not in the default list, so it showed nothing.

## Not reached
No test file was run. Crash input (BOM, CRLF, empty file, 3.12+ syntax, deep nesting) was not tried. The comparison over social (old version) and autopsia was not finished.
Read as a diff only: most scanners from skip_masking_except to write_count_from_input. Most tests of the slice were not read.
