# R2: the tools that a developer runs (range 9c77ed4..ba2919a)

Read in `review/` at ba2919a. Every finding was run (Windows 10, Python 3.11.5, git 2.52, pre-commit 3.6.1, black 26.5.1); "old" is 9c77ed4.
The probes lie in `audit_R/scratch/R2/` (`bash run.sh <probe>.py`); the name of the probe stands with each finding.
No P1. 21 findings: 10 P2, 11 P3. `safe_precommit` lost no saved line as long as runs wait for each other, also when a run is killed (see "Held"); two runs that go on beside each other do lose some, R2-21.

## R2-21 (P2, regression): two runs that go on beside each other can lose unstaged changes, without a message and without a copy
`src/py_ci_shared/_unstaged_files.py:277-290` (`_take_out`) and `:479` (`_give_back`); the way there is `safe_precommit.py:132-157` (`_turn`: after 60 s "This run goes on beside it")
- Run, step by step in one process (p8.py): F.py has an unstaged change and two runs have looked at the tree. Run 1 moves F.py away; before it places the index version, run 2 takes its turn, finds nothing there (notes the file as deleted) and places its index version. Run 1 cannot place, goes round its loop and calls `take_file(name, held)` again: `os.replace` writes the index version over `held`, the only copy of the change.
  Put back in the order 1, 2: F.py is GONE. In the order 2, 1: the message is "F.py was gone; its unstaged version is back", and F.py holds the index version. Both times `.git/safe-precommit-unrestored` is empty and removed, and there is no banner.
- Stress (s2.py, s3.py: 3-4 loops of runs that do not wait for each other, 8 files that are saved all the time, a line counts as lost when it is nowhere on the disk): lines lost in 2 of 5 rounds, 36 of 445 and 71 of 551 saved lines. None of the losses overlapped a save by the editor. The log of all moves shows the way above for one file and a second way for two others: a run that ends takes the file into `other`, a run that begins finds nothing and places its index version, `place_file(merged)` fails, and `_give_back` deletes `other`, with the lines that were saved meanwhile, because "a newer version" stands there. It is only the index version.
- The old version (p9.py, p10.py, the same two places): the change came back in 3 of 4 orders; in the fourth F.py was gone from the tree, but the patch was still in pre-commit's cache. So a copy was always on the disk.
- It needs two moves of the same file within some milliseconds, so it is rare; but it is the shared checkout that this module is made for: the hooks of a push take minutes, and each commit of another session goes on beside it after 60 s.
- Fix (tried: k3_child.py with `R2_FIX=1`, seeds 8, 9, 10: 145 runs, 1574 saves, nothing lost; without it seed 8 loses): a second, short lock around `take_out` and around `put_back` that every run takes, also one that goes on beside. And no overwriting: `_take_out` must not move onto a `held` that exists (move the newcomer to a free name, drop it when it looks like the index version, otherwise keep and name it); `_give_back` may delete `other` only when what stands there is not just the index version, otherwise keep it in `-replaced` and name it. A test can force the order as p8.py does.

- **Disposition:** RESOLVED in e2300f8. Fixed; the commit says how.

## R2-1 (P2): a commit by path goes through without the unstaged change that another run has out
`src/py_ci_shared/safe_precommit.py:193-196` (`_refuse_a_commit_without`)
- Run (p1.py): the hooks of a `git push` are at work and have the unstaged change of F.py out. Another session: `git commit -o F.py G.py -m B`. After the warning
  "another run (pid 6728) ... has the unstaged changes of F.py out of the working tree; a commit made now does not contain them. Waiting for it" the commit ends
  with exit 0 and holds G.py only; F.py is still ` M`. The same with `git commit -a` is refused (exit 1), as the docstring says.
- Why: only the index name `index.lock` counts. For a commit by path (`git commit <paths>`, `-o`) git sets `GIT_INDEX_FILE=.git/next-index-<pid>.lock`, and it read the named files from the working tree in the same way.
- Not a regression (the old version refused nothing). Tests cover `index.lock` only.
- Fix: accept `next-index-*.lock` too. `away` then has to be compared with what the commit was asked for; at least warn by name after the commit, or refuse when a file of `away` was named on the command line of the parent git.

- **Disposition:** RESOLVED in e2300f8. Fixed; the commit says how.

## R2-19 (P2): `black_filtered_apply` takes changes of the excluded classes when Black inserts a blank line nearby
`src/py_ci_shared/black_filtered_apply.py:377-395` (`_filter`)
- Run (al1.py, through `main`, line length 160):
  ```python
  def f(a, b):
      import os
      if a: return 1

      if b: return 2
  ```
  Black wants a blank line after the import and splits the two one-line ifs: both are excluded classes, and each alone is refused. Together `--check` exits 1, and `--write` splits both ifs. The same for `import os` / `a = 1; b = 2` / blank / `foo(a, b,)` (the semicolon line is split and the call explodes), for two one-line methods after a class attribute, for two one-line functions after an import, and for `def f(a, b,): return a` twice.
- Why: difflib may align the blank line between the two statements with the blank line that Black inserts above the first one. The first statement is then a "delete", which is always taken, and its new form stands in the hunk of the second one, whose text no longer equals the old one, so that hunk is taken whole.
- The hook blocks commits in four repositories whose rule is to keep such lines compact. Not a regression: the old version gives the same five answers. In code that already passes it is rare: 152 single edits of clean mlframe and autopsia files (one blank line taken away) did not hit it.
  It is also why a file can need `--write` twice (1 of 414 random layouts, fz2.py): the first round goes statement by statement and refuses, the second one goes by hunk and takes.
- Fix (tried in al3.py): no blank line as an anchor, `SequenceMatcher(lambda row: not row.strip(), orig_lines, fmt_lines, autojunk=False)`: all five files stay as they are, and 101 of 103 real files get the same result as now. `_by_statement` refuses all five too. The sentence "so is a non-blank deletion with nothing replacing it" deserves a test of its own.

- **Disposition:** RESOLVED in dac571e. Fixed; the commit says how.

## R2-2 (P3): `git commit -a` still loses a change when the other run ends before the hook's Python has started
`src/py_ci_shared/safe_precommit.py:132-157` (`_turn`), `193`
- Run (p3.py, the gap widened by a sleep at the top of the hook file): git reads the working tree for `-a` while F.py is out, the other run puts F.py back, then the hook starts. Nobody waits, `away` stays empty, exit 0, the commit lacks F.py. The gap is the start of the interpreter, 1 to 3 s here.
- Fix: a run that has put files back leaves their names, its tree and the time in the folder for a few seconds; `_turn` adds them to `away` when the index of this commit (its mtime) is older.

- **Disposition:** RESOLVED in e2300f8. Fixed; the commit says how.

## R2-3 (P2): a line that another session took out again comes back, without a warning and without a kept copy
`src/py_ci_shared/_unstaged_files.py:367-401` (`_fit`, `_merged`)
- Run (p2.py): F.py has 30 lines; unstaged are `line 5 WANTED` and a `print('debug')`. During the hooks a session that wrote those changes saves the whole file again without `print('debug')` and with a new line 28 (an agent that rewrites a file from memory does this). Afterwards `print('debug')` is back in the file. Nothing is said and nothing is kept. The same with `TIMEOUT = 0` that was put back to the original line: `TIMEOUT = 0` is back.
- Why: both sides are measured from the index version, so "taken out again" looks like "never changed here" and the merge is clean. `keep=False` then.
- Not a regression (the old version lost the whole save). The test `test_a_file_that_is_saved_again_with_more_changes_keeps_the_newest_version` covers "more changes" only.
- Fix: when the saved text already holds a hunk of the unstaged change, it was written from it: take the saved text as it is. Otherwise, whenever the merged text differs from the saved one inside a hunk of `held`, keep the saved version in `-replaced` and name it, as for a conflict.

- **Disposition:** RESOLVED in e2300f8. Fixed; the commit says how.

## R2-4 (P2): `bump_pin --write` eats the character behind a ref: broken YAML, a broken shell line, exit 0
`src/py_ci_shared/bump_pin.py:45-47` (`_PIN`, `_INPUT`)
- Run (b1.py, b2.py), target v1.24.0:
  - `with: {py-ci-shared-ref: v1.20.0, python-version: '3.12'}` becomes `with: {py-ci-shared-ref: v1.24.0 python-version: '3.12'}`; PyYAML: "while parsing a flow mapping".
  - `with: {py-ci-shared-ref: v1.20.0}` loses its `}`.
  - `run: pip install git+https://github.com/fingoldo/py-ci-shared@v1.20.0; py-ci-shared run-all` becomes `...@v1.24.0 py-ci-shared run-all`, one command.
  - The tool says "rewrote 1 file(s)" and exits 0.
- Not a regression. The reader beside it (`_adoption_pins._GIT_URL`) ends a ref at `;,])`.
- Fix: a ref is what `_REF` accepts, `[A-Za-z0-9._/\-]+`; and parse a YAML file again before it is written, a file that parsed before and does not now goes to `files.untouched`.

- **Disposition:** RESOLVED in bf3763f. Fixed; the commit says how.

## R2-5 (P2, regression): `bump_pin` moves the tag of ANOTHER package
`src/py_ci_shared/bump_pin.py:74-89, 107-109` (`_same_table`, `_rewrite_source`; commit 7c3f611)
- Run (b3.py, old version in b4.py):
  ```toml
  [tool.uv.sources]
  py-ci-shared.git = "https://github.com/fingoldo/py-ci-shared"
  py-ci-shared.tag = "v1.20.0"
  other.git = "https://github.com/acme/other"
  other.tag = "v0.5.0"
  ```
  becomes `other.tag = "v1.24.0"`, exit 0. The old version left both tags alone and named the pin. On one line, `sources = { other = {git=..., tag="v0.5.0"}, py-ci-shared = {git=..., tag="v1.20.0"} }`, the tag of `other` is moved and ours is not; of two py-ci-shared sources in one array only the first moves.
- Why: every `tag`/`rev`/`branch` of the table counts, and on one line the first one, whatever it stands beside.
- Fix: read the table with `_toml_compat.tomllib`, and change a line only when it has the same dotted prefix (or stands in the same braces) as the matching `git`. What cannot be told apart belongs in `files.untouched` ("change it by hand", exit 1).

- **Disposition:** RESOLVED in bf3763f. Fixed; the commit says how.

## R2-6 (P2): one read-only file ends `bump_pin --write` with a traceback after half of the files
`src/py_ci_shared/bump_pin.py:166, 177-182` (`_move_pins`)
- Run (b3.py): `a/requirements.txt`, `b/requirements.txt` (read-only), `c/requirements.txt`: `PermissionError: [Errno 13] the file is read-only: 'bp3\\b\\requirements.txt'`; a is moved, b and c are not, nothing is reported.
- `CHANGELOG.md:89` and the message of a38e37f promise the opposite ("names a pin file that it cannot read or write and goes on with the others"). There is no test for it.
- Why: only `FileChangedError` is caught, and `path.read_bytes()` stands outside the `try`.
- Fix: `except OSError as exc` around both, `files.untouched.append(f"{rel} cannot be changed ({exc})")`.

- **Disposition:** RESOLVED in bf3763f. Fixed; the commit says how.

## R2-7 (P2, regression): `wrap_prepush_hooks --write` breaks a config with a hook in flow style
`src/py_ci_shared/wrap_prepush_hooks.py:105-124` (`_edit`)
- Run (wp1.py and by hand): `- {id: tests, name: my tests, entry: python -m pytest tests -q -p no:randomly, language: system, stages: [pre-push], pass_filenames: false, always_run: true}` becomes
  ```yaml
  - {id: tests, name: my tests, entry: >-, language: system, ...}
                                  python -m host_gate_lock --label tests --min-headroom-gib 30 --
                                  python -m pytest tests -q -p no:randomly
  ```
  exit 0, "rewrote 1 hook(s)". `pre-commit validate-config`: "found character that cannot start any token", exit 1: no commit and no push works any more. The old version left such a hook alone. A flow entry over several lines breaks in the same way when it gets longer than 140 columns.
- Also broken by the same function: `entry : pytest -q` (a space before the colon; `after_key` is one too early) gives YAML that does not parse. And `entry: pytest -k "a  b"` loses one of the two spaces (`" ".join(entry.value.split())`), another test selection; the old version kept it.
- Fix: a block scalar cannot stand in a flow mapping: there keep the entry on its line whatever its length, or report it for a hand edit (`hook.flow_style`). Take `after_key` from the position of the `:`. Join only at line breaks. Before anything is returned, parse the new text and compare it with the old one (only `entry` may differ, and it must be wrapper + old command), else `skipped`.

- **Disposition:** RESOLVED in c9996d8. Fixed; the commit says how.

## R2-8 (P2): `safe-precommit --restore` writes a change twice into a file with repeated lines
`src/py_ci_shared/_unstaged_files.py:117-124` (`Patch.missing`), `318-326` (`_bring_back`)
- Run (k2.py; also hit by accident in 6 of 44 rounds of the kill test k1.py): `a_table.py` holds `GRID = [` + 5 equal rows + `]`, one equal row is added (unstaged); `b_other.py` has an unstaged change too. The run is killed when a_table.py is back and b_other.py is not. The next run names BOTH files as missing. The command of the banner says "2 of 2 file(s) have their unstaged changes back", exit 0, and a_table.py has 7 rows instead of 6.
- Why: "missing" means that `git apply --check` accepts the change once more. Git finds the three context lines at another place in a run of equal lines (rows of a table, a CSV, repeated JSON blocks), so a change that is there passes as missing, and because the complete file is not held any more, the patch is applied a second time.
- Not a regression (the old version had no `--restore`).
- Fix: decide by the files first. A file that is still in `-files` is missing. One that is not there and that looks like the version of `tree` (`_write_base`) was deleted from the folder by hand: apply the patch. Every other one is back. `git apply` is only needed for a patch without its folder, and there a file for which both directions apply should be named, not changed.

- **Disposition:** RESOLVED in e2300f8. Fixed; the commit says how.

## R2-9 (P2): `sync_and_push` cannot finish a merge that deletes a file, or a large one, once a hook has rewritten something
`src/py_ci_shared/sync_and_push.py:96-106` (`_restage_merge`)
- Run (y1.py): the commit that arrives deletes `gone.txt` and brings `a.txt` with CRLF; the hook of the merge commit rewrites a.txt and fails once. `python -m py_ci_shared.sync_and_push`: "could not commit the merge after 3 tries", exit 5, `MM a.txt`, the merge stays open. Without the deletion: exit 0.
  With 700 new files (44,806 characters of names) instead of the deletion: the same exit 5.
- Why: `git add -- <paths>` gets the deleted path too: "fatal: pathspec 'gone.txt' did not match any files", exit 128, and then nothing is staged. The long list does not fit into one Windows command line (WinError 206, reported by `run_git` as "git is not available"). The result of `_git(...)` is thrown away, so neither is said.
- Not a regression. The retry is what the module promises ("committing the merge, retrying the hook that rewrites line endings").
- Fix: `git diff --cached --name-only -z --diff-filter=d`, hand the names over with `git add --pathspec-from-file=- --pathspec-file-nul` (`_git` has a `stdin` for it), and say it when that fails.

- **Disposition:** RESOLVED in 6e40ff2. Fixed; the commit says how.

## R2-10 (P3): the line-ending retry of the push can never succeed
`src/py_ci_shared/sync_and_push.py:147-171`
- Run (y3.py): a committed a.txt with CRLF, pre-commit's `mixed line ending` hook at pre-push. "line-ending hook autofixed files; retrying" three times with `--max-attempts 3`, then "gave up", exit 1. The fix lies uncommitted in the working tree; the push checks the commit again each time (pre-commit takes the fix out before its hooks). With the default that is 6 runs of all pre-push gates.
- Not a regression. Fix: stop after the first one with "the hook fixed <files>: commit them, then push again" and `EXIT_HOOK_FAILED`.

- **Disposition:** RESOLVED in 6e40ff2. Fixed; the commit says how.

## R2-11 (P3): two `fetch()` at once: the second one deletes the binaries that the first has started
`src/py_ci_shared/embedded_postgres.py:434-448, 451-497` (`_make_room`, `fetch`)
- Run (e1.py, a small stand-in for the wheel, `postgres.exe` of the first one running): the second fetch raises `PermissionError: [WinError 5] Access is denied: ...\pginstall\bin\postgres.exe`; the first one's `bin` holds `postgres.exe` only, `initdb.exe` is gone, and `find_pg_bin()` falls back to another PostgreSQL of the machine. Two pytest-xdist workers or two gates with an empty cache are enough.
- Not a regression. Fix: `_core.file_lock.file_lock` in the cache folder around look, download and copy, and look for `initdb` again when the lock is there.

- **Disposition:** RESOLVED in e009227. Fixed; the commit says how.

## R2-12 (P3, regression): `stale_baseline_sweep --output` into a folder that is not there throws the whole sweep away
`src/py_ci_shared/stale_baseline_sweep.py:318-320`
- Run (st1.py, three consumers): new: `FileNotFoundError` after the FIRST consumer, nothing on stdout. Old: all three swept, the report printed, then the same error. One consumer may take half an hour.
- Fix: make the parent folder (or refuse the option) before the first consumer; an `OSError` of a write is a warning.

- **Disposition:** RESOLVED in c9996d8. Fixed; the commit says how.

## R2-13 (P3): `install_safe_hook --check` fails for ever in a clone whose config uses `pre-push` only, and an odd config ends `run-all`
`src/py_ci_shared/install_safe_hook.py:118-126, 176-184, 193-198`; `src/py_ci_shared/cli.py:207-220`
- Run (i1.py): `default_install_hook_types: [pre-push]`, `default_stages: [pre-push]`, the pre-push hook is installed and patched: "pre-commit does not exist: run `pre-commit install` first", exit 1, while `missing_hooks_problem` finds nothing missing. The docstring: exit 1 "when the clone lacks a git hook that .pre-commit-config.yaml uses". Not a regression.
- `repos:` with a left over `-` (an empty entry), `repos: abc`, `hooks: abc`: `AttributeError: 'NoneType' object has no attribute 'get'` out of `missing_hooks_problem`, which `py-ci-shared run-all` calls before its first gate since this branch, for a warning only. Run in a small repository with one gate: new version a traceback and exit 1, no gate runs; old version "1 passed", exit 0 (regression).
- Fix: ask for `pre-commit` only when `hook_types_in_use` names it; skip entries that are no mapping.

- **Disposition:** RESOLVED in c9996d8. Fixed; the commit says how.

## R2-14 (P3): the command of the banner does not run in PowerShell when the path of Python has a space
`src/py_ci_shared/_unstaged_files.py:532-549` (`_shell_word`, `print_banner`)
- Run (m1.py): `"D:/.../sp ace/tool.exe" -x a.b.c --restore "D:/x y/patch1"` in Windows PowerShell 5.1: parser error at `-x`. A quoted first word is a string there and needs `&` in front. `C:/Program Files/Python311/python.exe` is where the installer puts Python for all users. The docstring says that a POSIX shell and PowerShell share the spelling. This is the command that brings lost changes back.
- Fix: for such a path print two lines, one with `& ` for PowerShell.

- **Disposition:** RESOLVED in e2300f8. Fixed; the commit says how.

## R2-15 (P3): a second `resolved_in_a_copy` in the same work folder fails when the repository holds a read-only file
`src/py_ci_shared/checkout_resolution.py:83-85` (`_fresh_copy`)
- Run (c1.py): second call `PermissionError: [WinError 5] ... copy\locked.bin`; the marker is deleted by then, so the third call refuses the folder as "not made by this check".
- The first half is old, the wrong refusal is new. Fix: `_core.scratch.remove_tree`, which clears the read-only bit.

- **Disposition:** RESOLVED in 354c3fb. Fixed; the commit says how.

## R2-16 (P3): `black_filtered_apply --check` ends with a traceback when 200 paths do not fit into one command line
`src/py_ci_shared/black_filtered_apply.py:594-610` (`files_black_would_change`)
- Run (w2.py): 200 files, 48,400 characters: `FileNotFoundError: [WinError 206] The filename or extension is too long`. The docstring says that a batch that Black cannot run falls back to the full list. mlframe reaches 15,858 characters in a batch with relative paths, about 32,900 with an absolute root of 85 characters.
- Not a regression. Fix: end a batch at a length as well (about 24,000 characters), and take `OSError` as "black itself failed".

- **Disposition:** RESOLVED in dac571e. Fixed; the commit says how.

## R2-17 (P3): `bump_pin`: a "frozen" comment stays old, and a pre-commit entry in flow style is not seen
`src/py_ci_shared/bump_pin.py:58, 98-111`
- Run (b6.py): `rev: 0123...4567  # frozen: v1.20.0` (what `pre-commit autoupdate --freeze` writes) becomes `rev: v1.24.0  # frozen: v1.20.0`; the reader (`COMMENT_TAG`) does not see the mismatch either, exit 0. `- {repo: https://github.com/fingoldo/py-ci-shared, rev: v1.20.0, hooks: [...]}` stays at v1.20.0 with "no py-ci-shared pin was moved" and exit 0.
- Not a regression. Fix: `(?:frozen:\s*)?` in both comment patterns; read the pre-commit file with `yaml.compose` as `wrap_prepush_hooks` does, or name a file that mentions py-ci-shared and has no pin that was understood.

- **Disposition:** RESOLVED in bf3763f. Fixed; the commit says how.

## R2-18 (P3): `wrap_prepush_hooks` writes an id with a space without quotes
`src/py_ci_shared/wrap_prepush_hooks.py:101-102` (`_wrapper`)
- Run: `id: run tests` gives `--label run tests --min-headroom-gib 30 -- pytest -q`; the lock answers "unknown argument 'tests'", exit 2, on every push. Not a regression.
- Fix: `shlex.quote(hook_id)`.

- **Disposition:** RESOLVED in c9996d8. Fixed; the commit says how.

## R2-20 (P3): the test for a reused process number cannot fail
`tests/test_host_gate_lock.py:120-128` (`test_pid_reuse_with_other_create_time_is_stale`)
- `assert t.create_time is not None or True` is always true, and the next line compares with `t.create_time is not None`. The ticket of the made-up pid 11 has no start time (there is no such process), so the test asks "not stale is not stale".
- Run (mut1.py): with `HostGateLock._liveness = lambda self, t: self._ask(t.pid, None)`, a lock that never looks at the start time, all 69 tests of the file pass. What would be lost: a ticket whose pid belongs to another process by now closes the queue until its heartbeat is `stale_s` old.
- Older than the branch (7a9d378). Fix: give the ticket a start time (`monkeypatch.setattr(hgl, "_process_create_time", lambda pid: 100.0)`), then `assert b.is_stale(t)` with a probe that says False for that pid and time, and `not b.is_stale(t)` with one that says True.

- **Disposition:** RESOLVED in 354c3fb. Fixed; the commit says how.

## Held
- safe_precommit, killed at a random moment (k1.py, 44 rounds over 35 files: CRLF, autocrlf, binary, empty, no last line break, deleted, non-ASCII and spaced names): every byte was in the working tree or came back with `--restore`, except the repeated lines of R2-8. The next run always printed the banner. The index was never touched.
- safe_precommit under constant saves, runs that wait for each other (s1.py): 225 edits in 8 files at 0.4 to 2.5 s each during 30 runs in two loops: none lost, none doubled, nothing left over. 1358 edits at up to 50 a second: 3 files could not settle; they were kept in full and named in the banner.
- embedded_postgres (e2.py, PostgreSQL 15): two servers at once; one run is killed, a third one stops and deletes that server only, nothing is left at the end.
- safe_precommit: `git commit -a` during another run is refused; `git checkout -- f` by another session costs nothing; a push and a commit at once give every change back.
- host_gate_lock: 5 processes for 15 s, 89 rounds, no overlap and no ticket left (h1.py); a wrapper that is killed: the queue waits for its command and then goes on (h3.py). Tickets that are empty, half written or full of zero bytes are skipped (h2.py); one with bytes that are no UTF-8 blocks the queue as before, and the tool never writes one.
- packages/host_gate_lock is a byte copy of the module.
- black_filtered_apply over about 300 real files of five repositories at 88, 100 and 160 columns (bf1.py): no exception, the same result as the old version, stable. 23 odd files (CRLF, mixed line ends, BOM, latin-1, cp1251, form feed, lone CR, tabs, fmt: off) through `--write` and `--check` (b5.py). 414 random layouts (fz2.py): the old version broke the code of 59 of them, the new one of none; it refused 9 of those.
- `_core.scratch`: a folder of a killed run goes, read-only file included, a junction in it is removed and the folder behind it stays, the folder of a live run stays (sd1.py).
- mutation_teeth (read, not run): a `path` that leads out of the sandbox is refused; the cache leaves a file alone that is none of its own.
- install_safe_hook: a config that is not UTF-8, empty, or a list at the top gives a warning or an answer.
- sync_and_push: a remote with new commits is merged and pushed; so is a merge whose hook rewrites a file once.

## Not reached
- `_mutation_runner.py` below line 330 and `_mutation_operators.py` beyond the diff were not read.
- `mutation_rerun.py`, `format_warn.py`, `advisory_warn.py`, `vulture_warn.py`, `deprecated_docstring_without_warn.py`: only their diffs were read. `mutation_teeth.py` was read, not run (only its scratch folder, through `_core.scratch`).
- Linux and macOS branches (`setup_env`, modes, `os.link`) were read, not run.
