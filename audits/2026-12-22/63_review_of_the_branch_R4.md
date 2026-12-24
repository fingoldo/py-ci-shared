# R4: the code audit, first half of the scanners (a to l)

Reviewed at ba2919a against 9c77ed4 (its source exported to `audit_R/scratch/R4/old`). Every sample was run in both versions with `audit_R/scratch/R4/cmp.py <probe>`; the probes `f_*.py` hold the samples as they stand here.
"old" is 9c77ed4, "new" is ba2919a. Line numbers are those of `review/src/py_ci_shared`.

31 findings: 12 P2 (R4-1 to R4-4, R4-6 to R4-10, R4-19 to R4-21) and 19 P3. 8 are regressions of the branch: R4-1, R4-2, R4-3, R4-4, R4-10, R4-11, R4-17, R4-18. The rest is the same in both versions.
No P1: no consumer copy shows a wrong verdict that the branch brought. The common cause of R4-1, R4-11 and R4-17: `aliases.called(...)` gives the ORIGINAL name of an import, and the name in the file, which the old version read, is lost.

What was compared, old against new:
- the 26 scanners whose code changed, over finance_00, pyutilz, the package and `bench` of autopsia, production_scrapers, realtime_applications, dashboard, and mlframe chunks 00 to 05 in part: every difference was looked at, and each was right (list under "Held");
- the 14 whose code did not change, over pyutilz, production_scrapers and the package of autopsia: the same findings;
- the samples of the a to l tests in 10 further forms (body in `try`, in `with`, in a class, in a function, under a main guard, decorated, async, CRLF, BOM, comments between the statements): 7,500 scans in each version, no form that only the new one reacts to;
- the same samples with every free name bound by `from app_ import other as name`: 9 samples in 3 scanners change in the new version only (R4-11, R4-17).

The consumer copies hold no `.sql` file, so nothing there speaks for or against `column_no_write_path`.

One run broke the rule "small and short, one at a time": the first scan of `whole/social` ran 175 s in the background with probes beside it. It was stopped (my own task), and all later runs were split into parts of less than a minute; one of these pairs
ran about two minutes together. Nothing was written outside `audit_R`.

## Findings

### R4-1 (P2, REGRESSION, false positive): a foreign class with the last name of a class of the tree is taken for that class
`_core/shared_helpers.py:196` (`annotated_class`) and `aliases.called(call)` give only the last name of a class, as its own module spells it. `getattr_literal_on_known_dataclass.py:74`, `:76`, `:94`, `:109` and
`getattr_unknown_attribute.py:225`, `:231`, `:232` compare it with the names of the classes of the tree. The old version compared the name as written, so an alias or a dotted name kept a foreign class apart.
- Sample: `models.py`: `@dataclass class Message: text: str`; `conv.py`: `from anthropic.types import Message as AnthropicMessage` / `from models import Message` / `def convert(m: AnthropicMessage) -> Message:`
  `return Message(getattr(m, 'stop_reason', None))`. The alias is written exactly because the tree has a `Message` of its own.
- Observed: both scanners old 0, new 1: "m is a 'Message' instance and 'Message' has no attribute named 'stop_reason' (['text'] are its known attributes, inherited ones included) - this call can only ever return the default."
  The same (0 to 1 in both) for `def cost(u: anthropic.types.Usage)` beside a dataclass `Usage`, and for `o = ort.SessionOptions()` beside a dataclass `SessionOptions` (`f_getattr.py` A1 to A3).
- Expected: 0. The docstring: "Anything this cannot resolve is left alone rather than guessed at".
- The same cause in a base (`code_audit/_class_bases.py:33`, `base_names`): `base.py` with `class Base:`, `w.py` with `from lib import Base as LibBase` / `class W(LibBase):` / `def f(self): return getattr(self, 'x', None)`: `getattr_unknown_attribute`
  1 in both versions, also for `lib.Base`. The branch made this form silent ("a base from another package can bring any attribute": old 1, new 0 without `base.py`), and a namesake anywhere in the tree undoes it.
- In the consumer copies classes of the tree do have foreign namesakes that the same tree uses (production_scrapers: `log_redaction.py:266` derives from `logging.Filter`, and `marketplace_axes.py:15` is a dataclass `Filter`; `pyutilz.web.proxy.ProxyConfig`,
  `rich.progress.Progress`; pyutilz: `dash_bootstrap_components.Container`, `claude_code_sdk.TextBlock`); none of them meets a `getattr` with a literal name today, so both checks have 0 findings there.
- Fix: compare the qualified name. Accept a class only when it is defined in this file, or when the import of its first name resolves to a module of the tree (`file_in_tree` of `_core`); leave every other alone.

- **Disposition:** RESOLVED in 914f157. Fixed; the commit says how.

### R4-2 (P2, REGRESSION, false positive): the column scanner cuts a statement from its column names wherever a comment or two top-level statements stand between them
`code_audit/column_no_write_path.py:123` reads the text through `code_text`, which puts a blank line between two statements and blanks every comment and docstring line. `_written_names` (`:89`) and `_select_names` (`:98`) split
the text at blank lines (`re.split(r";|\n\s*\n", text)`): so the cut now falls between a statement and the names it writes.
- Sample A: `sql/a.sql` with `CREATE TABLE runs (id bigint PRIMARY KEY, retries integer);` (one column a line), a reader `cur.execute('SELECT retries FROM runs')`, and the writer
  `_COLS = "id, retries"` / `_INSERT = f"INSERT INTO runs ({_COLS}) VALUES (%s, %s)"`. old 0, new 1.
- Sample B: the writer `def save(cur, row):` / `values = {"retries": row.retries}` / `# one row per run` / `cur.execute(f"INSERT INTO runs ({', '.join(values)}) VALUES (%s)", tuple(values.values()))`. old 0, new 1; without the comment
  line 0 in both.
- Observed: "`runs.retries` is declared with no default and no statement anywhere in this tree writes it, while something reads it. It is NULL forever" at severity P1. The statement stands in the next line.
- The other direction: `_COLS = "id, retries"` / `_PANEL = f"SELECT {_COLS} FROM runs"` and no writer: old 1, new 0, the column counts as read by nobody (`f_column.py` a, b, c, f).
- Expected: 0, 0, 1. The comment above the rule: "The search is textual and deliberately generous: any mention of the column name inside a statement that writes ... counts as a write path."
- Impact: a comment above an INSERT turns the gate red on a column that is written. The consumer copies hold no `.sql` file, so the check is silent there by construction and their 0 findings say nothing. The size of the loss was
  measured without tables: over production_scrapers (380 files with SQL) the new cut loses 42 of the 2,675 names that a SELECT reads; by their spelling they are functions, parameters and catalogue names. A large tree names a column in
  several writes and hides the defect; a small one, or a new column with one writer, meets it.
- Fix: split by the tree and not by blank lines: one chunk for each function, and one for the module's own statements together (`code_text(source, node)` for each, with its result joined into ONE chunk, `;` as the only separator).

- **Disposition:** RESOLVED in 914f157. Fixed; the commit says how.

### R4-3 (P2, REGRESSION, crash): a python file in another encoding stops the column scanner
`code_audit/column_no_write_path.py:122` reads the file as UTF-8 with `errors="replace"`, while `_safe_parse` honours the coding cookie. The byte columns of that tree do not fit the text, and `segment` (`_core/source.py:137`) decodes a
slice that ends inside a character.
- Sample: `sql/a.sql` as above and `w.py`, written as cp1251: `# -*- coding: cp1251 -*-` / `TITLE = 'привет, мир'` / `Q = 'INSERT INTO runs (retries) VALUES (1)'`.
- Observed: old 0 findings; new `UnicodeDecodeError: 'utf-8' codec can't decode byte 0xef in position 29: unexpected end of data`. The command line (`python -m py_ci_shared.code_audit.cli <folder>`) leaves with 0 in the old version and with 1 and
  "the check column_no_write_path crashed, so its findings are not known" in the new one. As UTF-8 the same file gives 0 in both.
- Expected: 0 findings. PEP 263 allows the file, and the parser reads it.
- Impact: one such file anywhere below the root (it needs no SQL) costs the whole check, for every column. The consumer copies hold no file with another cookie today.
- Fix: take text and tree from one read: `source, tree = parse_source(py)` (`_core/source.py:395`), or `read_source(py)` in place of `py.read_text(...)`.

- **Disposition:** RESOLVED in 914f157. Fixed; the commit says how.

### R4-4 (P2, REGRESSION, false positive): SQL in a decorator is not read
`code_audit/column_no_write_path.py:123` with `segment` (`_core/source.py:127`): the position of a function or class begins at `def`/`class`, so the text of its decorators is lost.
- Sample: `@query("UPDATE runs SET retries = $1")` / `def finish(retries): ...` with table and reader as above: old 0, new 1 ("no statement anywhere in this tree writes it"). As a call in the body: 0 in both.
- Expected: 0. The docstring of `_collect_py_corpus` says "Every .py source text under root without its comments and docstrings".
- Impact: the libraries that bind a statement to a function by a decorator (aiosql style, `@query`, `@db.sql`) lose their writes and their reads.
- Fix: in `segment`/`code_text` begin at the first decorator (`min(d.lineno for d in node.decorator_list)`, less the `@`). The other callers of `code_text` with a function (`vacuous_matching`, `partial_fix`, `oof_buffer_zero_init`, `ordinal_rank_scatter`,
  `unpruned_tree_walk`) lose the decorators in the same way.

- **Disposition:** RESOLVED in 914f157. Fixed; the commit says how.

### R4-5 (P3, no regression, false positive): the write forms the column scanner promises and does not know
`code_audit/column_no_write_path.py:52` (`_WRITES`) knows `INSERT INTO`, `UPDATE x`, `SET x`, `EXCLUDED.`. The comment above it and the docstring of `_written_names` say that ORM writes count ("Demanding a parsed INSERT would miss every ORM").
- Samples (table and reader as above), each 1 finding in both versions: `s.execute(insert(runs).values(retries=n))`; `s.add(Run(retries=n))`; `cur.copy("COPY runs (id, retries) FROM STDIN")`; a trigger with `NEW.retries := 1;` in a `.sql` file;
  `"INSERT OR REPLACE INTO runs (retries) VALUES (1)"` and `"REPLACE INTO runs (retries) VALUES (1)"` (SQLite).
- Expected: 0 for each.
- Fix: add `INSERT\s+OR\s+\w+\s+INTO`, `REPLACE\s+INTO`, `COPY\s+[\w.\"]+\s*\([^)]*\)\s*FROM`, `NEW\.\w+\s*:?=`, `\binsert\(`, `\.values\(` to `_WRITES`, and count the keyword names of a call as written names.

- **Disposition:** RESOLVED in 49138c6. Fixed; the commit says how.

### R4-6 (P2, no regression, false positive): a dict of limiters, a conditional lock and a cached factory are called "private to every call"
`code_audit/async_primitive_reinit.py:133` (`direct.add(value)`) and `:176` (`_fanout_limiter_calls`) exempt a primitive only when the call itself is the assigned value. Inside `x or Lock()`, `Lock() if n else None`, a dict or a list it is
reported, although the target is `self` or the fan-out of this call. `_base.is_cached` exists and the scanner does not ask it.
- Samples (`f_async.py`; each 1 finding in both versions, severity P1):
  - `async def run_round(cfg, jobs):` / `sems = {op: asyncio.Semaphore(n) for op, n in cfg.items()}` / `async def one(job):` `async with sems[job.op]: return await job()` / `return await asyncio.gather(*[one(j) for j in jobs])`; with ONE
    semaphore in place of the dict: 0;
  - in `__init__`: `self._s = asyncio.Semaphore(n) if n else None`; `self._l = lock or asyncio.Lock()`; `self._ls = {k: asyncio.Lock() for k in ks}`; plain `self._s = asyncio.Semaphore(n)`: 0;
  - `@functools.lru_cache(maxsize=None)` / `def get_lock(): return asyncio.Lock()`: the message of this very finding recommends "a cached factory";
  - `await asyncio.Event().wait()`, the idiom for "wait until cancelled" (pyutilz `tests/test_general_audit_20260926.py:528`, `tests/test_llm_domain_extra.py:99`).
- Expected: 0 for each. The docstring names all of them as right: "a class attribute set in `__init__`, or via a module-level `functools.cache`/`lru_cache`-wrapped factory", "the bounded-gather idiom".
- In the consumer copies: `llm_bench_00/src/llm_bench/runner/round_runner.py:112` is the first sample, and it is the only finding of the check in that repository. (llm_bench does not run the gate today.)
- Fix: exempt a primitive when any part of the value holds it (`walk_nodes(value)` up to a nested function) for a persistent target and for a name the closures read; skip a function for which `is_cached(func)` holds; skip `Event().wait()`
  used as an expression of its own.

- **Disposition:** RESOLVED in 737e29d. Fixed; the commit says how.

### R4-7 (P2, no regression, false positive): the count-then-fetch rule takes one row, one branch or another database for the whole table
`code_audit/count_then_fetch_same_table.py:133` (`_takes_one_row`) knows `cur.execute(...).fetchone()` and `cur.fetchone()` after it. The docstring (`:177`) promises silence when "the code takes one row of it".
- Samples (`f_count.py` a to f and h to j; each 1 finding in both versions; COUNT is `SELECT count(*) FROM t`, ROWS is `SELECT a FROM t`, both written into the call):
  - one row: `result = await db.execute(ROWS)` / `result.fetchone()`; `(await db.execute(ROWS)).first()`; `db.execute(ROWS).scalars().first()`; `db.execute(ROWS).mappings().first()`; `next(cur.execute(ROWS), None)`; `cur.fetchmany(50)`;
  - one of two branches: `if count_only: return <COUNT>` and `return <ROWS>`;
  - two databases: `src.execute(COUNT)` and `dst.execute(ROWS)`, a check that a copy is complete;
  - a `DELETE FROM t` between the two.
- Observed: "this COUNT over `t` is answered by the unpaginated fetch of the same table ...: `len(rows)` is the count exactly". In each sample it is not.
- Impact: SQLAlchemy and asyncpg code meets the first group (`await` and `.scalars()` stand between `execute` and the row). The consumer copies have no finding of this check left (the branch removed the last 9: autopsia 5, production_scrapers 3, realtime_applications 1, each rightly).
- Fix: in `_takes_one_row` look through `ast.Await` and through `.scalars()`, `.mappings()`, `.unique()`; add `fetchmany` and `next(...)`; compare the receivers of the two calls; skip a pair whose calls lie in two arms of one `if`
  (or the first arm leaves, `shared_helpers.leaves`) and a pair with a writing statement between them.

- **Disposition:** RESOLVED in 737e29d. Fixed; the commit says how.

### R4-8 (P2, no regression, false positive): a class is taken for fully known although it gets attributes that the scanners do not read
Both getattr scanners report at severity P1 "this call can only ever return the default". Four everyday forms make that false (`f_getattr.py` C1, C2, D1, E1, E2, F1); each is reported in both versions.
- `object.__setattr__(self, '_digest', got)` in a frozen dataclass and `getattr(self, '_digest', None)`: `getattr_unknown_attribute` reports the cache that is written two lines below. `_base.py:163` (`setattr_names`) takes the call name `setattr`
  only; with `setattr(self, '_digest', got)` the branch brought 2 findings to 0. mlframe writes like this in 19 places (chunks 00 to 10: `src/mlframe/training/_calibration_models.py:107`, `logging_transformers.py:135` ...).
- `class Proxy:` with `def __getattr__(self, name): return getattr(self._inner, name)` and `getattr(p, 'colour', None)` for `p: Proxy`. The consumer copies hold 49 `def __getattr__(self` (social 19, mlframe chunks 00 to 10 17, autopsia 8, pyutilz 5).
- `class Thread(threading.Thread)` and `getattr(self, '_target', None)`; `@dataclass class Config(lib.Config)`. The docstring says that a class "with a base from another package" does not count, and `class Worker(threading.Thread)` is silent now. A
  class with the NAME of its foreign base is not: `_class_bases.py:33` (`base_names`) keeps the last name, `Thread`, which then is the class itself.
- `getattr_literal_on_known_dataclass.py:47` (`_known_members`) asks `families.is_known(cls)` without the classes that set computed names: a dataclass with `for k, v in d.items(): setattr(self, k, v)` is reported there, and not by its sibling, which
  passes `_dynamic_attribute_classes`.
- Fix: `setattr_names`: `final_name(call.func) in ("setattr", "__setattr__")`; count a class with `__getattr__` or `__getattribute__` among the dynamic ones, and give `_known_members` the same set; in `base_names` return `COMPUTED` for a base
  whose name is imported and equals the class's own name.

- **Disposition:** RESOLVED in 737e29d. Fixed; the commit says how.

### R4-9 (P2, no regression, false positive): output that is already UTF-8, or that never reaches a console, is reported as a crash on Windows
`code_audit/console_unicode.py:42` counts every `print(..., file=x)` as stdout unless `x` is `sys.stderr`, and `:113` (`_live_reconfigured_streams`) knows only the call `sys.stdout.reconfigure(encoding=...)` spelled on that very name.
- Samples (`f_console.py`; each 1 finding in both versions):
  - `with open(p, 'w', encoding='utf-8') as fh: print('a → b', file=fh)`; `buf = io.StringIO()` / `print('a → b', file=buf)`; `def f(out): print('a → b', file=out)`;
  - `for stream in (sys.stdout, sys.stderr): stream.reconfigure(encoding='utf-8')` / `print('a → b')` (each stream on a line of its own: 0);
  - `sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')` / `print('a → b')`;
  - `sys.stdout.reconfigure(errors='backslashreplace')` / `print('a → b')`: nothing can raise there.
- Observed: "print()/logger.*() call emits a non-ASCII string literal; crashes with UnicodeEncodeError on Windows cp1251/cp1252 stdout."
- Expected: 0. The docstring: "Skips files that already call `sys.stdout.reconfigure(encoding=...)` ... the established fix for this exact failure mode".
- In the consumer copies: 874 of the 1,178 findings of social lie in 33 files that write `sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", ...)` above the first print (all below `upwork/new_scraper/exploratory_scripts`,
  e.g. `crawl_token_scopes.py` with 315; the two gates of that repository do not scan the folder, a run of the command line over the tree does). autopsia writes the loop (`autopsia/ingest/pipeline.py:845`, `bench/_console.py:19`).
- Fix: with `file=` report only `sys.stdout`, `sys.stderr` and `None`; in `_live_reconfigured_streams` take the loop variable of a `for` over a tuple of the two streams for both of them, accept `errors=` as well as `encoding=`, and an assignment to
  `sys.stdout`/`sys.stderr` whose value has an `encoding=` keyword.

- **Disposition:** RESOLVED in 737e29d. Fixed; the commit says how.

### R4-10 (P2, REGRESSION, false positive): a parameter that is rebound keeps the class of its annotation, now for every optional parameter
`getattr_literal_on_known_dataclass.py:94` and `getattr_unknown_attribute.py:225` read `Config | None`, `Optional[Config]` and `"Config | None"` since the branch. Neither looks whether the function binds the name again. `p = lib.wrap(p)` below
`p: Config | None = None` is the everyday place for that: an optional argument is replaced by a default object.
- Sample: `models.py` with `@dataclass class Config: alpha: int`; `use.py`: `import lib` / `from models import Config` / `def f(p: Config | None = None):` / `p = lib.wrap(p)` / `return getattr(p, 'zeta', None)`.
- Observed: both scanners old 0, new 1 (severity P1): "p is a 'Config' instance and 'Config' has no attribute named 'zeta' ... this call can only ever return the default". With `p: Config` it is 1 in both versions.
- Expected: 0. The docstring: "Anything this cannot resolve is left alone rather than guessed at, by design".
- No consumer copy shows it today (autopsia, pyutilz, social and mlframe chunks 00 to 04 have 0 findings of both checks).
- Fix: drop a parameter that the function binds again to something else than a constructor of the class (`assigned_names` over the function), in `_local_dataclass_types` and `_open_function`.

- **Disposition:** RESOLVED in 914f157. Fixed; the commit says how.

### R4-11 (P3, REGRESSION, false positive): a logger that an import names `logger` is no logger
`code_audit/effect_flag_outside_its_effect.py:134` takes the receiver from `aliases.qualified_name(call)`, so the name in the code is lost, and compares it with `{"log", "logger", "logging", "_log", "_logger"}` in lower case.
- Sample: `from app.log import LOG as logger` / `def run(names, verbose=False):` / `seen = set()` / `for name in names:` / `if verbose:` `logger.info(name)` / `seen.add(name)`. old 0, new 1: "a set membership recording `name` is set here,
  outside the `if` at line 6 that guards the work it records". The same (0 to 1) for `from app.log import root_logger as log` and `import app.logging_setup as logger`.
- Expected: 0 (`_only_logs`: "Does this block do nothing but log? Then it is not the work a following record records").
- `LOG = logging.getLogger(__name__)` with `LOG.info(name)` is reported in both versions, for the same list.
- Fix: accept the receiver by the name in the code OR by the original name, and by the rule of `credential_logging._is_logger_receiver` (lower case, ends in `log` or `logger`). R3-2 found the same loss for `cupy`.

- **Disposition:** RESOLVED in 914f157. Fixed; the commit says how.

### R4-12 (P3, no regression, false positive): "no test can reach" stands on a constant that a test patches
`code_audit/guard_decidable_from_constants.py:110` (`_collect_call_writes`) reads the strings given to `setattr`, but keeps `'mod._ENABLED'` as one name, and does not know `patch`/`patch.object`.
- Samples: `mod.py`: `_ENABLED = True` / `def f():` / `if not _ENABLED: return None` / `return 1`; the test: `monkeypatch.setattr('mod._ENABLED', False)`, or `@patch('mod._ENABLED', False)`, or `with patch.object(mod, '_ENABLED', False):`.
- Observed (both versions, all three): "`_ENABLED` is bound once in this module to the literal True and nothing can rebind it. One arm is dead code no test can reach". `monkeypatch.setattr(mod, '_ENABLED', False)`: 0.
- Expected: 0. The docstring of `_externally_written_names` lists "with setattr/monkeypatch".
- The string forms are common (26 upper case names in autopsia, 23 in pyutilz, 43 in social); no finding of the check exists in the copies today.
- Fix: `written.add(text.rpartition(".")[2])`, and add `patch`, `object`, `multiple` to the names.

- **Disposition:** RESOLVED in 49138c6. Fixed; the commit says how.

### R4-13 (P3, no regression, false positive): an import that is used is called dead
`code_audit/dead_import.py:136` counts `Name` nodes only and leaves out every name on the line of an import; `:152` looks for `__all__` among the first level statements.
- Samples (`f_misc.py` DI; each 1 finding "looks genuinely unused ... Remove it" in both versions): `from .a import Foo` / `def f(x: 'Foo | None') -> None: ...` (without the quotes 0); `import os; HOME = os.getcwd()`; `__all__ = []` /
  `__all__.extend(['foo'])` (with `+=` 0); `__all__ = ['foo']` in both arms of an `if`; `from .a import foo as foo`, the spelling PEP 484 gives to a re-export; `from fixtures import db` in a `conftest.py` whose tests take `db`.
- Expected: 0 for each. Who follows the advice breaks `typing.get_type_hints`, `from pkg import *` or the tests.
- In the copies: pyutilz has one finding of the check, and it is wrong: `tests/test_dev_signature_models.py:7`, `import typing`, used in a quoted annotation.
- Fix: parse the quoted annotations of the file (`parse_expression`, as `union_members` does) and add their names; compare the node (inside an import or not) and not its line; walk `module_statements(tree.body)` for `__all__` and read
  `__all__.extend/append`; skip `X as X`.

- **Disposition:** RESOLVED in 49138c6. Fixed; the commit says how.

### R4-14 (P3, no regression, false positive): a comment that names a private callable held by an object or a parameter
`code_audit/comment_names_missing_symbol.py:58` (`_defined_names`) collects functions, classes, imports and assigned names. It does not collect attributes that are stored, nor parameters.
- Samples: `class A:` / a comment with `_run()` in backticks / `def __init__(self, run): self._run = run`; `def f(_cb):` / a comment with `_cb()` in backticks / `_cb()`.
- Observed (both versions): "prose here cites `_run()`, which is defined nowhere in this tree". Expected: 0.
- No finding of the consumer copies is of this kind (4 names in pyutilz and social, none is held in such a form).
- Fix: add `node.attr` of stored attributes and `ast.arg.arg` to the names.

- **Disposition:** RESOLVED in 49138c6. Fixed; the commit says how.

### R4-15 (P3, no regression, crash): one file with a very long expression ends the whole run
`code_audit/registry.py:816` (`_unparsable_findings`) catches `SourceReadError` and `SourceParseError`. The parser raises `RecursionError` for an expression of more than about 3,000 links, which `_safe_parse` handles ("skipped, parser resources exhausted").
- Sample: `table.py` with `SQL = ('row 0, ' + 'row 1, ' + ... )`, 3,100 terms, beside a file `bug.py` with `def f(a): return a or 5`; `python -m py_ci_shared.code_audit.cli <folder>`.
- Observed (both versions, python 3.11): a traceback, `RecursionError: maximum recursion depth exceeded during ast construction`, exit code 1 and no report; the finding in `bug.py` is not shown. With 2,000 terms it is.
- Expected: an `unparsable` finding for `table.py` and the report of the rest ("one unparsable file must not stop the scan of the others", the comment on that very line).
- Fix: catch `RecursionError` and `MemoryError` there as well (or let `_parse_text` turn both into `SourceParseError`).

- **Disposition:** RESOLVED in 49138c6. Fixed; the commit says how.

### R4-16 (P3, no regression, silent pass): the command line says "No findings" when it read no file
`code_audit/cli.py:114`: `python -m py_ci_shared.code_audit.cli <folder without python files>` prints `_No findings._` and leaves with 0, also when `--exclude-dir` covers everything. The gate got `min_files` for this in commit 8db33e5 ("says when it read
nothing"); the command line, which its docstring offers to CI ("so CI can gate on the result"), did not.
- Sample: an empty folder; observed: `_No findings._`, exit code 0 (both versions). Expected: a line on stderr and a code other than 0.
- Fix: count `_iter_py_files(root, exclude_dirs)` once and `parser.error("no python file below ...")` at 0.

- **Disposition:** RESOLVED in 49138c6. Fixed; the commit says how.

### R4-17 (P3, REGRESSION, miss): a configuration object imported under the name `config`, `settings` or `cfg` is no configuration
`code_audit/docstring_numbers_moved_to_config.py:110` (`_callee_names`) and `:118` ask `aliases.called(...)`, the name in the other module, and compare it with `{"cfg", "config", "settings", ...}`. The local name, which says what the object is, is lost.
- Sample: `from app.conf import CONF as config` / `def prune(rows):` / `"""Stops after 25 rows."""` / `limit = config['limit']` / `return rows[:limit]`. old 1 ("`prune`'s docstring states threshold value(s) ['25'], but the body contains no numeric
  literals"), new 0. The same (1 to 0) for `from app.conf import CONF as settings`, `import app_settings as settings` with `settings.get('limit')`, and `from app import load_cfg as cfg` with `cfg().get('limit')`.
- The same loss at `code_audit/dead_endpoint_params.py:34`: `from app.params import QueryParam as Query` / `@router.get('/x')` / `def f(a: int, limit: int = Query(10)): return a`: old 1, new 0.
- The same loss at `code_audit/llm_max_tokens_cap.py:40`: `from app.llm import build as get_llm_provider` / `m = get_llm_provider('x')` / `return m.generate(p)`: old 1, new 0.
- Expected: 1, as for `from app import cfg`.
- In the copies four files import something under such a name (social 2, pyutilz 1, mlframe 1), all tests; no finding of today is lost.
- Fix: test both names (`{aliases.called(target), head_name(target)}`), as for R4-11. A rewrite for `tests/_canary_spellings.py` that binds each free name of a sample by `from app_ import other as name` finds all of these places at once.

- **Disposition:** RESOLVED in 914f157. Fixed; the commit says how.

### R4-18 (P3, REGRESSION, miss): a comment or `FOR UPDATE` in one of the two statements hides a count that the fetch answers
`code_audit/count_then_fetch_same_table.py:123` compares all words from `FROM` up to `ORDER BY` and all words in front of `SELECT`. `_words` (`:74`) does not take SQL comments out, and a locking clause counts as part of the row set.
- Samples: `cur.execute('SELECT count(*) FROM t').fetchone()[0]`, then `cur.execute(...).fetchall()` with `SELECT a\n FROM t  -- one row per day`, with `/* rows */ SELECT a FROM t`, or with `SELECT a FROM t FOR UPDATE` (`f_count.py` t, u, l): each old 1, new 0.
- Expected: 1; the rows are the same.
- Fix: strip comments first (`_strip_sql_comments` of `code_audit/sql_migrations.py:77` does it; it would have to move to a shared module), and end the compared part at `for` as well as at `order`.

- **Disposition:** RESOLVED in 914f157. Fixed; the commit says how.


### R4-19 (P2, no regression, false positive): `object=globals()` is reported as a write that never arrives, and it does arrive
`code_audit/locals_globals_output.py:46-57` treats `globals()` like `locals()`: "globals() inside an ordinary function scope is a DISCONNECTED SNAPSHOT dict in CPython; ... they never will" (severity P1, so the command line leaves with 1). That is true
of `locals()` in a function. `globals()` is the live dict of the module, and at module level `locals()` is the same dict.
- Sample: `from cfg import read_config_file` / `read_config_file('a.ini', object=globals())`. Observed: 1 finding P1 in both versions; the same for `object=locals()` at module level, and for a function with `global KEY` that calls
  `read_config_file('a.ini', object=globals())` and returns `KEY`.
- Run in CPython 3.11: after `def fill(object): object["x"] = 1` and `fill(object=globals())`, `x` is 1; the function with `global KEY` returns the value that the callee wrote.
- Expected: 0. The one defect of this form is that the FUNCTION binds the asked name itself (a parameter or a local), as in the `connect_to_s3` of the header comment.
- In the consumer copies 28 of the 30 P1 findings are `globals()` (finance_00 6: `alphavantage.py:20`, `moex.py:111`, `tinkoff.py:38` ...; social 22: `fb.py:64`, `instagram.py:76`, `upwork/upwork.py` 10). 9 stand at module level, 15 in a function that binds
  none of the names in `variables='...'`; 4 give no list of names. None is the defect. (None lies in the folders that the gates of social scan.)
- Fix: for `globals()` report only inside a function that binds, without `global`, a name that the call spells in a string argument (`assigned_names` and `_arg_names`); report `locals()` only inside a function; correct the message and the docstring.

- **Disposition:** RESOLVED in 54e889b. Fixed; the commit says how.

### R4-20 (P2, no regression, false positive): "the docstring names a caller that does not call" does not read "not", the past, a handed-over function or a renamed import
`code_audit/docstring_names_a_caller_that_does_not_call.py:43` (`_CLAIM`) finds `called from X` inside any sentence; `:51` (`_calls_made_by`) counts only `X()` under the original name.
- Samples (`f_rest2.py` DC; `helper` has the docstring, `run` is the named function, `go` calls `helper()`); each 1 finding in both versions:
  - `"""Not called by `run()`, only by `go()`."""`, `"""Must never be called from `run()`: it holds the lock."""`, `"""No longer called from `run()`."""`;
  - `def run(): threading.Thread(target=helper).start()` and `def run(pool, xs): return pool.map(helper, xs)` with `"""Called from `run()` ..."""`;
  - `from a import helper as h` / `def run(): h()` in another file with `"""Called from `run()`."""`.
- Observed: "this docstring says `helper` is called from `run`, and `run` contains no call to it. ... Name the real caller, or drop the sentence." In the first group the docstring says the opposite and is right.
- In the consumer copies: the only finding of the check is wrong in this way, `upwork/new_scraper/dashboard/scraper_data.py:896` ("this was `load_time_to_hire(dimension, dim_key)`, one query per key, called from `_facts_line` once per CARD": the past, and
  another function).
- Expected: 0 for each.
- Fix: skip a match with `not`, `never`, `no longer`, `was`, `were`, `used to` in the same sentence before it; count as a call every `Name`/`Attribute` of the function that is loaded in the body (as `dead_wiring._names_mentioned` does), and ask
  `ImportAliases.called` for the original name.

- **Disposition:** RESOLVED in 54e889b. Fixed; the commit says how.

### R4-21 (P2, no regression, both directions): late-binding closures, judged by the first statement of the loop body only
`code_audit/closures.py:167-182` (`_closure_escapes_iteration`) looks at the direct child of the loop body that holds the lambda. An `if`, `try` or `with` around the store is that child, so the store is not seen. `ast.Yield` (`:177`) is an expression and never a
statement, so a yielded closure is never reported, although the docstring and the message name it. `:245` (`_comprehension_lambda_findings`) asks nothing at all.
- Missed (0 in both versions), with `out = {}` / `for x in xs:`: `if x: out[x] = lambda: x`; `try: out[x] = lambda: x`; `yield lambda: x`. Without the `if`: 1.
- Wrongly reported (1 in both versions, severity P1): `[sorted(ws, key=lambda w: w[x]) for x in xs]`, `[list(map(lambda w: w + x, ws)) for x in xs]`, `[df.apply(lambda r: r[x]) for x in xs]` (the call uses the lambda up before `x` moves on; in a `for`
  loop the scanner knows that); `return lambda: x` in the loop, which ends it; `same = lambda w: w == x` used in the next line of the same iteration; `out.append(lambda ys: [x for x in ys])`, whose `x` is its own.
- Expected: 1, 1, 1 and 0 for each of the second group. "every lambda in the comprehension shares the same post-iteration binding" is not true of a sort key.
- No consumer copy has a finding of the check.
- Fix: take the innermost statement of the chain (the last `ast.stmt` in `_ancestor_chain`), and `ast.Yield`/`ast.YieldFrom` from the chain; use `_enclosing_call`/`_call_escape_verdict` for comprehensions too, with "no call" as escape; drop `Return`; subtract
  the names that the closure binds itself (`assigned_names`, comprehension targets).

- **Disposition:** RESOLVED in 54e889b. Fixed; the commit says how.

### R4-22 (P3, no regression, false positive): the guard rule compares a method with itself, `conn.transaction()` with itself, and `__init__` with the rest
`code_audit/asymmetric_resource_guard.py:193-196` collects guarded and bare uses for each method and does not take out the ones of the same method; `:33` lists `transaction` among the operations, which is also a guard; `:185` keeps `__init__`.
- Samples (each 1 finding, severity P0, in both versions):
  - one method with `with self.conn.transaction(): self.conn.execute('insert')` and then `return self.conn.execute('select')`: "is guard-wrapped in ['a'] but NOT in ['a']";
  - `async with conn.transaction(): await conn.fetch('x')` in one method, and `tx = conn.transaction()` / `await tx.start()` / `await tx.commit()` in another: "operation `conn.transaction` is guard-wrapped in ['a'] but NOT in ['b']", for the very guard;
  - `__init__` with `self.db.execute('pragma x')` before any other thread can hold the object, and `with self._lock: self.db.execute('x')` elsewhere.
- Expected: 0. The docstring: "performed UNGUARDED in at least one sibling method of the SAME class".
- No consumer copy has a finding of the check.
- Fix: keep only bare uses in methods without a guarded one; take `transaction` out of the default operations; skip `__init__` and `__post_init__`.

- **Disposition:** RESOLVED in 5acb100. Fixed; the commit says how.

### R4-23 (P3, no regression, false positive): `contextlib.suppress` around the recovery call counts as no guard
`code_audit/asymmetric_except_siblings.py:74` (`_recovery_calls`) knows only a nested `try`.
- Sample: a class with two methods that both `except OSError:`; one has `try: self.c.rollback()` / `except Exception: pass`, the other `with contextlib.suppress(Exception): self.c.rollback()`. Observed (both versions): 1, "`A.b` calls `rollback` bare inside
  `except OSError`, while its sibling `a` wraps the identical call. A failure in the recovery then escapes the handler". It does not.
- Expected: 0; both forms do the same, and ruff SIM105 rewrites the first into the second.
- Fix: count the body of a `with` whose context is `contextlib.suppress(...)` (`aliases.called(call) == "suppress"`) with a catch-all or a matching name as wrapped.

- **Disposition:** RESOLVED in 5acb100. Fixed; the commit says how.

### R4-24 (P3, no regression, both directions): an assert in a loop that does not stop the loop, and an `async for`
`code_audit/assert_in_loop.py:94` takes every `assert` below a `for`.
- Samples: `for row in rows():` / `with self.subTest(row=row): assert row` (or `with subtests.test(row=row):`); `try: assert row` / `except AssertionError: bad = bad + 1`. Observed (both versions): 1 each, "the run stops at the FIRST failing item". `subTest`
  and the handler exist so that it does not. Expected 0.
- `async for row in rows(): assert row`: 0 in both versions, expected 1 (`ast.For` only).
- No finding of the consumer copies (pyutilz 26, social 62) stands in a `subTest` or a `try`.
- Fix: skip an assert inside a `with` whose call ends in `subTest` or whose receiver is `subtests`, and one inside a `try` that catches `AssertionError` or more; take `ast.AsyncFor` as well.

- **Disposition:** RESOLVED in 5acb100. Fixed; the commit says how.

### R4-25 (P3, no regression, false positive): a callable that a dotted string names is "dead"
`code_audit/dead_wiring.py:41` adds the whole string constant to the names, so `'job'` keeps `job` alive and `'app:create_app'` does not keep `create_app`.
- Samples: `def create_app(): ...` / `def main(): uvicorn.run('app:create_app', factory=True)`; `JOBS = {'a': 'app.job'}` with `def job(): ...`. Observed (both versions): 1 each, "is not reachable from any module body, entry point ... Wire it or delete it".
- Expected: 0. "String constants count because dispatch tables and `getattr(mod, "screen")` reference by name."
- Fix: for a constant that is a dotted path (`re.fullmatch(r"[\w.]+(?::[\w.]+)?", value)`) add its last part too.

- **Disposition:** RESOLVED in 5acb100. Fixed; the commit says how.

### R4-26 (P3, no regression, false positive): parameters that an `Args:` section names in one of seven other spellings are "omitted"
`code_audit/docstring_args.py:25` (`_ARG_NAME_RE`) wants 4 to 8 blanks, one bare name, a blank in front of the type.
- Samples, `def f(a, b)` (or `*args, **kwargs`) with an `Args:` section that names every parameter; each 1 finding in both versions, "omits parameter(s) ['a', 'b']" (or `['args', 'kwargs']`): entries indented by two blanks (the indent of Google's own code); `a, b: the two sides.`;
  `*args, **kwargs: passed on.`; `\*args: rest.` (the form Sphinx needs); `a(int): one.`; the name in backticks; `- a: one.`.
- Expected: 0. The finding is meant for "a stale subset from before a signature change".
- pyutilz (72 such sections) and llm_bench (3) use only the form that is read.
- Fix: read names at the smallest indent of the section, split the part in front of the colon at `,` and `/`, take off `\`, `*`, backticks, a leading `- ` and a bracket with or without a blank.

- **Disposition:** RESOLVED in 5acb100. Fixed; the commit says how.

### R4-27 (P3, no regression, miss): the credential pattern scanner still asks for the spelling `re.compile("...")`, and the harness leaves it out
`code_audit/duplicate_credential_regex.py:71-75` compares `node.func.value.id == "re"` and wants a string constant as first positional argument.
- Samples: `import re as _re; P = _re.compile(r'password=\S+')`; `from re import compile as rc`; `re.compile(pattern=r'password=\S+')`; `PAT = r'password=\S+'` / `re.compile(PAT)`; an f-string. Observed: 0 in both versions; the plain form: 1.
- The branch gives each sample of a scanner's tests to the scanner again in such spellings. This scanner is the only one of 108 that is left out: `tests/code_audit/_same_verdict.py` (`registered`) skips every `functools.partial` of the registry, and
  `registry.py:237` binds the canonical paths with one. Run by hand, the rewrites `alias`, `from-as` and `keyword` turn the sample of `test_duplicate_credential_regex_flagged` from 1 to 0.
- Expected: 1 for each, and a harness that covers the scanner.
- The copies hold no aliased form; `realtime_applications/prompt_safety.py:203` and `exploratory_scripts/parse_nuxt_configs.py:63` build the pattern from parts.
- Fix: `aliases.qualified_name(node.func) == "re.compile"`, the argument by position or as `pattern=`, its text through `constant_of`; in `registered()` unwrap a partial (`scanner.func`) and patch that function too.

- **Disposition:** OPEN. The scanner reads every spelling since commit 140; the rewrite check still skips scanners that the registry binds arguments to.

### R4-28 (P3, no regression, false positive): an `elif` that calls the same function again is "unreachable"
`code_audit/duplicate_conditions.py:103` does not ask `_contains_bare_function_call`, which `:69` asks for `or`/`and`.
- Sample: `if attempt(): return 1` / `elif attempt(): return 2`. Observed (both versions): 1, "this branch is unreachable dead code (the earlier branch always wins)". `return attempt() or attempt()`: 0. The same for `elif (m := next(q)):`.
- Expected: 0, for the reason that the helper gives ("purity can't be determined statically, so this operand shape is skipped").
- Fix: skip a test with such a call in `_elif_chain_findings`, or make the text say "unless the call has an effect".

- **Disposition:** RESOLVED in 5acb100. Fixed; the commit says how.

### R4-29 (P3, no regression, false positive): a token cap that arrives through `**`
`code_audit/llm_max_tokens_cap.py:94` looks for a keyword of the name `max_tokens`.
- Samples: `m = get_llm_provider('x')` / `m.generate(p, **{'max_tokens': 2000})`; `opts = {'max_tokens': 2000}` / `m.generate(p, **opts)`. Observed (both versions): 1 each, "has no explicit, non-zero max_tokens". Expected: 0.
- Also: a parameter `m` of ANOTHER function (`def g(m, p): return m.generate(p)`) is taken for the provider that `def make(): m = get_llm_provider('x')` binds: 1.
- No consumer copy has a finding of the check.
- Fix: read `**` of a dict display through `value_behind`, and say nothing for a `**name` that cannot be read; collect the provider names per function.

- **Disposition:** OPEN. Not fixed: a cap passed through `**` and a provider name of another function are still reported.

### R4-30 (P3, no regression, false positive): a flag whose own action does the work is a dead flag
`code_audit/dead_cli_flags.py:59` (`_is_self_handling_action`) knows the built-in actions `version` and `help` and no other, so not an `argparse.Action` subclass that acts in `__call__`.
- Sample: `class ListModels(argparse.Action):` with `def __call__(self, parser, namespace, values, option_string=None): print('x'); parser.exit()` and `p.add_argument('--list-models', action=ListModels, nargs=0)`. Observed (both versions): 1. Expected: 0; nothing
  has to read `args.list_models`.
- Fix: treat an action as self-handling when its class (in this file) has a `__call__` that does not write to the namespace.

- **Disposition:** RESOLVED in 5acb100. Fixed; the commit says how.

### R4-31 (P3, no regression, false positive): an accumulator of one class "owned" by a helper of an unrelated class
`code_audit/accumulator_helper_bypassed.py:228` (`_bypasses_in`) matches the structure by its bare attribute name over the whole tree.
- Sample: `a.py`: `class A` with `self.errors = {}`, `def _inc(self, key): self.errors[key] = self.errors.get(key, 0) + 1`, `def run(self): self._inc('x')`; `b.py`: an unrelated `class B` with `self.errors = {}` and `def run(self, name): self.errors[name] += 1`.
- Observed (both versions): 1, "`run` accumulates into `errors` directly, while `_inc` (a.py) owns it". `B` has no `_inc` and cannot use the one of `A`. Expected: 0. The reason for the wide match (a mixin and its sibling) needs a class that has both.
- No consumer copy has a finding of the check.
- Fix: for `self.x` accept an owner only in a class of the same family (`ClassFamilies`: a common subclass or base), for a module-level name only one that the module imports or defines.

- **Disposition:** RESOLVED in 5acb100. Fixed; the commit says how.

## Held
- Names and scopes: `constant_of`/`value_behind` with a parameter, loop, comprehension, `with`, `except`, `global`, class attribute, import, annotated or second binding of the same name.
- broad_except: log receivers that are calls, subscripts, bind chains, `(a or b)`; `warn` imported by name; `except*`; best-effort calls on any receiver. locals_get follows a name only when it is bound once. log_throttle without the text filter.
- dead_cli_flags: comments and docstrings are no evidence; `vars()` through a local, `attrgetter`, `{args.x=}`, BOM. dead_endpoint_params: `pathlib.Path` against `fastapi.Path`, `Query as Q`.
- additive_epsilon_denominator, asymmetric_except_siblings, claimed_invariants, duplicate_function_body, hardcoded_test_path, import_cycles, constructor_param_overwritten, credential_logging, lazy_log_assertion: no difference between the versions in any sample.
- column_no_write_path: BOM, CRLF, a lone CR, form feed, U+2028, U+0085, an unparsable and an empty file.
- The command line: missing root, a file as root, unknown check, BOM, CRLF, empty file, NUL byte, newer syntax, unparsable file: no crash, right exit codes.
- Consumers: production_scrapers 178 to 159, realtime_applications 113 to 88, autopsia 68 to 63, dashboard 137 to 136: each finding that went was wrong; console_unicode +2 in finance, +4 in production_scrapers, +2 in autopsia/bench, locals_get +5 in
  mlframe chunk 02 (`g = globals()`): each new one follows the rule.
- Speed: 15 changed scanners over pyutilz/src, warm: 4.5 s old, 4.7 s new.
- The harness of the branch (`tests/code_audit/_same_verdict.py`): it can fail, and is tested itself; no assertion of an a to l test was taken out or weakened.

## Not reached
- All 40 files were read. `near`-complete only: `closures` beyond its `for` and comprehension rules, `import_cycles` as a wrapper (the finder itself belongs to another slice).
- mlframe chunks 06 to 20 and social outside `upwork/new_scraper` were not compared old against new.
- Of the tests, those of the changed scanners were read (`test_count_then_fetch_same_table`, `test_column_no_write_path` in part, `test_everyday_forms` in part, `test_console_unicode`, `test_default_via_or`, `test_cli` as a diff); the others only through their samples.
