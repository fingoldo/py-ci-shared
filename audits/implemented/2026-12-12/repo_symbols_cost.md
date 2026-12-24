# `meta_test_utils._repo_symbols`: where the 58 s go and what was changed (2026-12-12)

Problem (autopsia, 3763 files): every pytest worker that runs `test_audit_dispositions_are_backed.py` pays 58 s in `_repo_symbols`
(parse 21 s of which `compile` 10.5 s, node index 34 s). The result for a file depends on that file alone.

## Method

`scripts/bench_repo_symbols.py --files 3000 --rounds 3`: a synthetic corpus (3002 files, 37.8 MiB: nested classes, decorated and async
functions, store targets, data-row keys, a latin-1 file), every variant in a FRESH interpreter (imports excluded from the timing),
interleaved rounds (A B C A B C), machine check before and after (other busy processes, whole-machine CPU, free RAM), and a VOID verdict
for a variant whose spread `(max-min)/median` exceeds 33%, or for every variant when the machine is not quiet.

## Verdict on the numbers: VOID

The host was NOT quiet during the run: whole-machine CPU 83.5% before and 76.6% after (other agent sessions, Defender, indexer), 16 busy
processes; the script therefore prints no median for any variant. Raw seconds, for the record only (3 rounds each, order of rounds as run):

| variant | raw seconds | spread | exact? |
|---|---|---|---|
| old (`parse_source` + 3x `nodes_of`) | 161.06, 43.12, 39.97 | 281% | reference |
| parse_only (`parse_source`, no walk) | 37.45, 39.31, 40.00 | 7% | - (the floor: parsing alone) |
| fastwalk (`parse_source` + one `_walk`) | 60.23, 77.11, 44.36 | 54% | identical |
| astparse_fast (read + `ast.parse`, no cache, `_walk`) | 48.84, 59.89, 50.05 | 22% | identical |
| tokenize (def/class names only) | 23.49, 22.05, 38.65 | 71% | NOT identical (-44,757 of 153,427 names) |
| regex (def/class names only) | 2.76, 3.67, 3.64 | 25% | NOT identical (same -44,757) |
| new_cold (memo empty, shipped code) | 57.31, 60.21, 76.80 | 32% | identical |
| new_warm (memo from an earlier run) | 0.79, 0.72, 1.29 | 72% | identical |
| new_warm_edit (warm, 1% of files rewritten) | 2.21, 1.95, 2.60 | 30% | identical |

What the raw numbers still support without a clean machine (an order-of-magnitude statement, not a measured figure): a warm memo
costs about 1 s against 40+ s for any variant that parses, a ratio far outside the noise (the slowest warm round is 30x below the
fastest parsing round of any variant). Nothing here supports a claim about the cold variants relative to each other: `parse_only`
(37-40 s) is the floor and several "cheaper" variants were slower than it, which is machine load, not code. Re-run
`python scripts/bench_repo_symbols.py` on a quiet machine before quoting a cold number.

## What was shipped and why

1. **Per-file on-disk memo** (`src/py_ci_shared/_repo_symbol_scan.py`): `(path, mtime_ns, size) -> sorted names` in one JSON file under
   `~/.cache/py-ci-shared/` (`PY_CI_SHARED_SYMBOL_CACHE_DIR` overrides), version key `SCAN_VERSION`, atomic write (temp file in the same
   directory, fsync, `replace_file`), merged with what another worker wrote meanwhile. Only a file older than 3 s when scanned is stored
   (the git racy-index rule), so a rewrite inside the timestamp granularity is never served stale. Damaged, foreign-version or
   wrong-shaped entries are ignored; any write failure falls back to parsing. This is the change that removes the per-worker cost: all
   workers after the first, and every later run, parse only files that changed.
2. **One direct walk** (`node_index._walk`) instead of three `nodes_of` index passes for a file that must be parsed. Exactness is pinned
   by tests; its speed advantage is NOT demonstrated (void run). It is kept because the three passes built whole per-type indexes for
   the sake of three node kinds; revert it if a quiet-machine run shows nothing.
3. The parse itself stays `parse_source`: same exception types and messages as before, and it shares the in-process parse cache with the other gates of the same worker.

## Rejected options (numbers from the void run, so indicative only)

* **tokenize / regex for def/class names**: 22-38 s and 2.8-3.7 s, but they return 44,757 fewer names (29%): `_repo_symbols` also holds
  every `Name`-in-`Store` id and every identifier-like string constant (data-row keys), which audit rows cite. NOT identical, rejected.
* **`ast.parse` without the parse cache** (`astparse_fast`, 48-60 s, `parse_source_uncached` prototype): not faster than `parse_source`
  within the noise, and it would stop sharing trees with other gates in the same worker. Rejected; the prototype was dropped.
* **Lazy node index / lazy per-name lookup**: answering `name in symbols` by grepping texts needs the parse anyway for string
  constants built by implicit concatenation (`'ab' 'cd'`), escapes and NFKC-normalised identifiers; a lazy set would also change the
  return type from `frozenset`. Not built. The memo already makes the whole set cheap.
* **Skipping `compile`**: `ast.parse` IS `compile(..., PyCF_ONLY_AST)`; the 10.5 s is the parser, not avoidable while the exact set is wanted.
* **Process-wide memo**: `_repo_symbols` is already `lru_cache`d per root within a process; the cost is per process (xdist worker), which only an on-disk memo removes.

## Behaviour notes

* **Latent defect kept as it was**: `_repo_symbols` catches `(SyntaxError, ValueError, OSError)`, but `parse_source` raises
  `SourceParseError`/`SourceReadError` (a `CoreError`, none of those), so a repository holding ONE unparsable or undecodable `.py`
  file makes the call raise, and the `unreadable` warning is dead code. The new code raises the same exception with the same message
  (pinned by `test_an_unparsable_file_fails_the_same_way_as_before`). Changing it is a decision for the owner: autopsia is green today,
  so it has no such file.
* The memo is trusted on (mtime, size) of settled files: a same-size rewrite that restores the old mtime goes unseen, the same
  residual risk `code_audit/_scan_cache.py` accepts.

## Tests

`tests/test_repo_symbol_scan.py` (reference copy of the old implementation vs the new one on a fixture tree with nested classes,
decorated and async functions, every store-target kind, a latin-1 cookie file, a BOM file; syntax error, NUL and undecodable bytes raise
the same error; a file edited between calls, with and without a settled mtime; deleted file; version key; damaged and poisoned memo;
unwritable directory; two writers merging) plus `tests/test_meta_test_utils.py`, `test_package_inventory.py`, `test_release_version.py`,
`test_changelog_*`: 740 passed.
