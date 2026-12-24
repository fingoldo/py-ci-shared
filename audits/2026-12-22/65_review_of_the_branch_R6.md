# R6: gates, first part

Reviewed at ba2919a against 9c77ed4 (its source exported to `audit_R/scratch/R6/old`). Every sample was run in both versions with `audit_R/scratch/R6/cmp.py <probe>`; the probes `p_*.py` hold the samples as they stand here.
"old" is 9c77ed4, "new" is ba2919a. Paths are below `src/py_ci_shared/`. DRAFT, findings are added as they are confirmed.

## Findings

### R6-1 (P1, REGRESSION, false positive): one test that replaces `connect` makes every other test of the file no evidence
`_effect_inspections.py:678` (`replaces_the_driver`), asked at `effect_assertion_parity.py:625`. The answer is given for the whole file, and the new version knows `monkeypatch.setattr` and `patch.object(store, "connect")` as well. So one test with a
failing `connect`, a spy around the real `connect`, or a `connect` of the module itself that is turned to a temporary file removes the credit of all the tests that run on a real database.
- Samples (`p_eff1.py`): `store.py` opens `sqlite3.connect(path)`, inserts and commits. `tests/test_store.py`: (a) `store.save(tmp_path / "x.db", 1); assert store.load(...) == [(1,)]` in one test and `monkeypatch.setattr(sqlite3, "connect", locked)`
  with `pytest.raises(sqlite3.OperationalError)` in a second one; (b) a spy: `monkeypatch.setattr(sqlite3, "connect", spy)`, where `spy` calls the real one; (c) `store.py` has its own `def connect(path=PATH): return sqlite3.connect(path)` and the test
  does `real = store.connect; monkeypatch.setattr(store, "connect", lambda *a: real(tmp_path / "x.db"))`.
- Observed: old 0, new 2 in each: "store.py calls `commit(...)` and none of its 1 importing test(s) ever inspects that call, so deleting it would not fail a single one". Deleting it fails the test that reads the row back.
- Expected: 0. The docstring of `_owns_its_connection`: such tests "read the rows back through the module's own reader, which is better evidence".
- In the consumer copies three test files of autopsia hold a spy of this kind: `tests/test_vocab.py:1226`, `tests/test_track_a_reverse_queue.py:129`, `tests/test_patient_data_and_parsing_hardening.py:137`.
- Fix: ask per test function, as `runs_on_a_database` does: the module is run for real when ONE test calls into it and neither this test, its fixtures nor its class replaces the driver. Count `store.connect` only when the module imports `connect` from a
  driver (`ImportAliases.qualified_name` in the module's tree), and take no replacement for a mock whose function calls the real `connect` (`real = sqlite3.connect`).

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

### R6-2 (P1, REGRESSION, silent pass): an exit for ANY old Python guards the rest of the block, also when the floor is above it
`api_floor.py:141` (`_known_when_false`) returns `{"*"}` for every comparison with `sys.version_info`, whatever the version in it. `:173` (`_after_exit_spans`) then marks all the statements behind the exit as guarded.
- Samples (`p_api1.py`, floor `>=3.8`): `if sys.version_info < (3, 8): raise RuntimeError('Python 3.8 or later is needed')` at the top of a module and `hashlib.md5(b, usedforsecurity=False)` (3.9) below it: old 1, new 0. `if sys.version_info[0] < 3: sys.exit(...)`
  at the top and `ast.unparse(n)` below: old 1, new 0. `if sys.version_info < (3, 6): sys.exit(...)` in `main` and `ast.unparse(n)`: old 1, new 0. `@pytest.mark.skipif(sys.version_info < (3, 8), ...)` over a test with `ast.unparse`: old 1, new 0.
- Expected: 1 each. Behind an exit for 3.7 the code runs on 3.8, which has none of these.
- Impact: one such line at the top of a module, a common one in an `__init__.py`, a `setup.py` or a script, takes the whole module out of the gate and nothing says so. The consumer of the gate, pyutilz (floor 3.8), has six files with an exit for `< (3, 9)`
  (`tests/conftest.py:9`, `tests/test_llm_no_artificial_output_cap.py:15`, `tests/test_printed_advice_coverage_meta.py:35`, three under `tests/test_meta/`): behind these every 3.10 to 3.14 API passes now.
- Fix: keep the version of the comparison (`ast.literal_eval` of the other side; an index `[0]` or `.major` compares the first number only) and let the span guard only features whose `minimum` is not above it; `_findings` has the `minimum` of each hit.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

### R6-3 (P1, REGRESSION, false positive): a function of the repository that has the name of a new method is taken for that method
`api_floor.py:374` (`_method_hits`) judges every `x.removeprefix(...)`, `x.is_relative_to(...)`, `x.with_stem(...)`, `x.read_text(a, b, c)` by the name alone, whatever `x` is.
- Samples (`p_api1.py`, floor `>=3.8`), each old 0, new 1:
  - `from pkg import compat` / `compat.removeprefix(name, 'x')`, where `pkg/compat.py` defines `def removeprefix(text, prefix)`: "'str.removeprefix' member requires Python 3.9, above the floor 3.8; guard it";
  - `from pkg import paths` / `paths.is_relative_to(p, root)` with a function of `pkg/paths.py`;
  - `class Url: def is_relative_to(self, other)` and `Url().is_relative_to('x')`; `self.removeprefix('x')` in a class that defines it;
  - `from importlib import resources` / `resources.read_text('pkg', 'schema.sql', 'utf-8')`: "'pathlib.Path.read_text(newline)' requires Python 3.13". The function is in every Python 3.7 to 3.14 and takes the encoding as its third argument.
  - `b'abc'.removeprefix(b'a')` gives two findings for one call ('bytes.removeprefix' of vermin and 'str.removeprefix' of the gate), so a baseline that holds the first one goes red.
- Expected: 0 for the first four, 1 for the last. A helper in a compat module is what a project with an old floor writes, and the message tells it to guard that helper.
- Fix: leave out a receiver that an import binds to a module (`ImportAliases.from_tree(tree, scoped=True)`: the root of the chain is imported), a name or `self` whose class or module in the tree defines the method, and a call with more positional
  arguments than the method takes (`removeprefix`, `removesuffix`, `with_stem`, `hardlink_to` take one). Compare a hit of the gate with vermin's by path, line and method name, not by the whole feature text.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

### R6-4 (P2, REGRESSION, false negative): a switch in the inner bracket of a condition is no longer seen
`env_flag_parsing.py:168` (`_tested`) and `:187` (`_boolean_shapes`): the last operand of an `and`/`or` is judged only by way of the test it closes. A bracket that is not itself the last operand has a last operand that nobody judges.
- Samples (`p_env1.py`, prefix `MY_`), each old 1, new 0: `if (a or os.environ.get("MY_F")) and b:`; `if (a and os.environ.get("MY_F")) or b:`; `bool((a or os.environ.get("MY_F")) and b)`; `return not ((a or os.environ.get("MY_F")) and b)`.
  With the operands turned round, `if (os.environ.get("MY_F") or a) and b:`, both versions report it.
- Expected: 1 ("truthiness in and/or"): `MY_F=0` turns the switch on. The comment at `:168` says "the other operands are judged with that node", which holds for no last operand of an inner bracket.
- Fix: in the `ast.BoolOp` arm of `_boolean_shapes` pass each operand but the last through `_tested(value, "truthiness in and/or", ctx)` and not through `ctx.read` alone: an operand that is a bracket is tested as a whole, so its last operand is.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

### R6-5 (P2, new check, false positive): a message that is built with `%` or `.format`, collected or returned, is called "without a word"
`env_flag_parsing.py:243` (`_answers`) takes an f-string, a `raise`, an `assert` and a call with a telling name for an answer. The docstring promises "a message that is built, in the handler".
- Samples (`p_env1.py`), `raw = os.environ.get("MY_N")` and `return int(raw)` in the `try`, each new 1 "the handler takes another value without a word": `except ValueError: errors.append("MY_N=%r is no number" % raw)`;
  `errors.append("MY_N={} is no number".format(raw))`; `return 4, "MY_N must be a whole number"`; `_bad_setting("MY_N", raw, exc)`. The first one as an f-string: 0.
- Expected: 0 for the first three at least; `ruff`'s UP031/UP032 is no part of this gate.
- Fix: count `ast.BinOp` with `ast.Mod` and a string on the left, `.format(...)` of a string, and a string constant in the handler that names the variable (`var in constant.value`); also a call that is handed the variable's name as a constant.

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.

### R6-6 (P2, new gate, false positive): a command whose parameter is the parsed namespace is reported although its options work
`entry_points_read_argv.py:192` (`_reads_it`) looks for the text `sys.argv` alone, and `:199` (`_handed_on`) for a call that is GIVEN the `None`. `parse_args()` without an argument reads `sys.argv` too, and so does a function that calls it.
- Samples (`p_argv1.py`), each 1 finding ("main() is started without an argument and nothing puts sys.argv into its parameter args, so an option typed in a shell has no effect"):
  - `def parse_args(): p = argparse.ArgumentParser(); p.add_argument('--x'); return p.parse_args()` / `def main(args=None): if args is None: args = parse_args()` / `print(args.x)` / `if __name__ == '__main__': main()`.
    Run as `python mod.py --x 5` it prints `5`;
  - the same with `args = p.parse_args()` in `main`, with `args = args or parse_args()`, with `parse_args` imported from another module, and with `args = args if args is not None else get_args()`;
  - `if isinstance(argv, str): argv = shlex.split(argv)` or `if argv is not None: argv = [str(a) for a in argv]` above `parse_args(argv)`: started without an argument the branch does not run, and `parse_args(None)` reads the command line. `:206` stops at the first
    line that stores the name, also when a condition on the parameter itself stands before it.
- Expected: 0 for each. None of 14 consumer copies that were run has the form today.
- Fix: in `_reads_it` count a call of `_PARSERS` with no argument (and `docopt(__doc__)`, `getopt` stays out), and a value that `main` gives the parameter when it is `None` and that comes from a function of another module, as the docstring does for one that is
  handed the `None`; in `_handed_on` leave out a store in a branch that does not run while the parameter is `None` (`true_when_none(test, names) is False`, `isinstance(<name>, ...)`).

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.


### R6-7 (P2, REGRESSION, false positive): of `cache_key, payload = str(k), json.dumps(v)` the gate takes the dump for the key
`hash_key_determinism.py:150` (`_sink_reason`) goes over every pair of the unpacked assignment (`assigned_names(parent)`) and not over the one whose value holds the `dumps` call; `:181` (`_is_exact_bytes`) does the same with the names that are sent.
- Samples (`p_hash.py`), each old 0, new 1: `cache_key, payload = str(k), json.dumps(v)`: "`json.dumps(v)` without key sorting is assigned to key variable `cache_key`"; `digest, text = v["digest"], json.dumps(v)`;
  `key, value = row.key, json.dumps(row.value)`; `name, text = s.name, json.dumps(v)` with `hashlib.md5(name.encode())` below: "reaches hashlib.md5(...) through `name`".
- Expected: 0. The dump is bound to `payload`, `text` or `value`, and none of them is a key or is hashed.
- The other way round (`a, key = 1, json.dumps(v)`, `s.send(a)`, `hashlib.md5(key.encode())`) the sent name `a` clears the hashed dump: 0 in both versions, expected 1.
- Fix: in both loops skip the pairs whose value does not hold the node the climb came from (`value is node`: the climb goes through every parent, so the value of the right pair is `node`, or the tuple is).

- **Disposition:** RESOLVED in ea4798e. Fixed; the commit says how.
