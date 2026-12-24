# 51 security_supply_chain: round 2026-12-22 (U)

Commit audited: 9c77ed4 (v1.23.27). Scope: changes since 48e49b1 in tracked_secret_shapes.py, secret_assertion_operands.py,
embedded_postgres.py, bump_pin.py, sync_and_push.py, .github/scripts/release_guard.py and the workflow diffs, plus the standing
dimension checks (token scope, injection, pins, subprocess, eval/pickle/yaml, cache trust).
Method: read the code with line numbers; ran small demos in scratchpad `audit_U/51/` (demo_a.py to demo_e.py, a throwaway git repo
`repo/` and `repo2/`). Every demo output quoted below was produced by that run. No repo file was edited, no git write, no network write.
Prior reports read: audits/2026-11-16/51_security_supply_chain.md. TRACKER rows 51-*, 51-R1..R5, 51-F1..F9 were not re-raised.

## 51-U1 (P2) Required-literal prefilter misses regex hex and unicode escapes, so the secret gate reports a committed match as clean
- **Evidence:** src/py_ci_shared/tracked_secret_shapes.py:219-232 (`_atom`): for a backslash it returns `(i + 2, literal-or-None)`, so the
  escape `\x41` consumes only `\x`, and the digits `41` are then read as plain literal characters. `required_literal` (line 242) then
  returns `41suffix` for `prefix\x41suffix`. Demo (demo_d.py, demo_e.py):
  `prefilter literals: ['41suffix']`, `regex matches the line: True`, `gate findings: []` on a repo whose a.txt holds `x = "prefixAsuffix"`.
  The same line with the prefilter bypassed gives `hexesc shape matched (13 chars, column 6); text withheld`.
- **Impact:** `_prefiltered_contents` (line 307-341) only reads blobs that contain the literal, so a blob that matches the regex but not
  its literal is never judged. The gate returns green for a committed secret. Realistic only when a consumer writes `\x`, `\u`, `\U`
  or `\N` escapes in a shape regex (for example `\x2d`); the common `[0-9a-f]` and `\-` forms are handled. Fail-open in a secret gate.
- **Proposed fix:** in `_atom`, treat only the single-character escapes as atoms with no literal (`\d \D \w \W \s \S \b \B \A \Z`, and
  `\n \t \r \f \v \a`); return None for `x`, `u`, `U`, `N`, `c` and any digit (octal or backreference), so the whole pattern falls back to
  reading every blob. Add a test: `prefix\x41suffix` must find `prefixAsuffix`. BEHAVIOUR CHANGE (narrow): a consumer shape with such an
  escape that was silently green can turn red when the real match is found; the CHANGELOG entry should say so.
- **Verdict (skeptic):** PARTLY, P3. The whole-index route is falsely green when a shape contains a \x, \u, \U or octal (\101) escape AND the bogus run that starts with the escape's digits is the longest literal run (3 characters or more). \N{...} is not affected: the `{` makes required_literal return None, so every blob is read. The pre-commit (named files) route is not affected either, because it has no prefilter. No consumer shape found has such an escape, so this is P3, not P2. Fix note: The proposed fix is right: in _atom return None for x, u, U, N and any digit after a backslash, so the pattern falls back to reading every blob. `\c` needs no handling because re refuses it at compile time. The only cost is a slower full read for such a shape. Add test cases for \x, \u and octal, plus one end-to-end index scan. Existing test_required_literal cases (\d, \.) keep their results.
- **Disposition:** RESOLVED in e89416e. An escape with a number behind it gives no required literal, so such a shape is matched against every file.

## 51-U2 (P3) The operand gate prints the literal credential from the test source
- **Evidence:** src/py_ci_shared/secret_assertion_operands.py:329 `Finding(parsed.rel, line, RULE, f"{qual}: `{expr}`", ...)` with `expr`
  from `unparse_stable(hit)` (line 291). Demo (demo_c.py) on this test file:
  `def test_a(): dsn = os.environ.get("PS_DSN"); assert (dsn or "postgresql://svc:Pw9xQ7kLm2Zt@db.internal/prod") == "FAKE"` gives
  `[('test_a', 5, "dsn or 'postgresql://svc:Pw9xQ7kLm2Zt@db.internal/prod'")]`.
- **Impact:** the gate exists so that secret values do not reach test output, but its own failure line reprints a literal from the
  source into the CI log. The literal is already committed, so the exposure is the log copy, which can be wider than the repo. Rare
  (needs a literal secret inside a tainted operand). Contrast tracked_secret_shapes, which withholds the text.
- **Proposed fix:** print the operand's shape (`dsn or <str literal, N chars>`) and not `unparse_stable` of a `Constant` node; keep the
  full expression for names and calls. Additive, no consumer turns red.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Do not mask every Constant: that would hide the variable name in os.environ.get('PS_DSN'), which is the useful part of the message. Keep the first argument or subscript key of an environment read and mask the other str and bytes constants, including the text parts of f-strings. offenders_in_source is public and returns the expression text, so mask there or note the change. Finding keys are rel::qualname, so allowlists do not move.
- **Disposition:** RESOLVED in 349250d. Literal text is printed as `<N characters>`; the name of a variable stays readable. The keys of the allowlist do not move.

## 51-U3 (P3) The pre-commit route of tracked_secret_shapes follows a symlink and reads the file it points to
- **Evidence:** tracked_secret_shapes.py:382 `data = (item if item.is_absolute() else root / item).read_bytes()` in `_scan_files`, with no
  `is_symlink` or regular-file check. `_scan_index` (the whole-index route) reads blobs and drops symlink modes (`_SKIPPED_MODES`), so
  the two routes disagree. Demo (demo_b.py): a staged name `link.py` that is a symlink to `outside_secret.txt` (outside the repo) gives
  `link.py:1: [tracked-secret-shape] upwork_bearer shape matched (33 chars, column 6); text withheld`. The text is not printed.
  This is the same defect class as 51-T1 (fixed in iter_files_pruned).
- **Impact:** a committer who stages a symlink to a file elsewhere on the machine gets a presence and location oracle on that file
  (shape name, length, line, column). No content is printed. Same user, same trust, so P3. A symlink to a FIFO would block the hook on
  `read_bytes` (read, not run: Windows host).
- **Proposed fix:** in `_scan_files`, report a symlink as skipped (count it in `skipped_excluded` or a new counter) and read only regular
  files. BEHAVIOUR CHANGE (none for regular files).
- **Verdict (skeptic):** PARTLY, P3. _scan_files follows a symlink only when the module is run by hand, or by a script, with that link as an explicit file argument. The documented pre-commit hook never passes a symlink, so the stated impact (a committer who stages a symlink gets an oracle, or a FIFO link blocks the hook) does not occur with that hook. What remains is an inconsistency between the CLI's files mode and the index mode. Fix note: Harmless and optional: skip a path when is_symlink() is true and count it. Do not turn it into an 'unreadable' entry, because _enforce raises CorpusError for those and the call would exit 2. Low priority.
- **Disposition:** RESOLVED in e89416e. A link is counted as skipped in both routes.

## 51-U4 (P3) `_published_release` falls back to local tags although its docstring forbids it
- **Evidence:** .github/scripts/release_guard.py:241-248: docstring "No fallback to local tags: a tag that was never published would be
  blamed as the newest release." Code line 248: `return highest(names) or highest(tags) or "v0.0.0"`. Demo (demo_a.py) with the API
  returning no releases and local tags `["v1.2.0"]`: `published (no releases, local tags v1.2.0): v1.2.0`.
- **Impact:** the release guard's "published" baseline (used by prepare and rollback, release_guard.py:422) comes from a local tag that
  was never published, which is the case the docstring says is refused. Needs a repository with zero GitHub releases, so realistic only
  at the first release or after a release listing is emptied. Release-path correctness, not a credential leak.
- **Proposed fix:** return `highest(names) or "v0.0.0"` when the API answered (an empty list is an answer), and keep `None` for an
  unreadable API, as the docstring says. BEHAVIOUR CHANGE for a repo with no releases and local tags: the baseline becomes v0.0.0.
- **Verdict (skeptic):** PARTLY, P3. When the releases API answers with an empty list, `_published_release` returns the newest local tag, against its docstring. Only `prepare` uses this function. `rollback` uses `_release_names` and is not affected. The proposed `v0.0.0` baseline would be worse than the bug. Fix note: Do not return v0.0.0 when tags exist: `prepare --write` would then rewrite the `since` of every module, and `prepare --check` in the release verify job would fail. Return None (refuse and ask for --published) when the release list has no vX.Y.Z name but local release tags exist, and keep v0.0.0 only when there are no tags either. The None message says 'cannot read the GitHub releases', so its wording needs a second case. Correct the docstring in the same change.
- **Disposition:** RESOLVED in 1697196. No listed release but existing tags gives "unknown", with a message, and never a local tag.

## 51-U5 (P3) bump_pin accepts a ref with a trailing newline and writes it into the pin line
- **Evidence:** src/py_ci_shared/bump_pin.py:39 `_REF = re.compile(r"^[A-Za-z0-9._/\-]+$")`: `$` matches before a final newline. Demo
  (demo_a.py): `REF accepted: True` for `"v1.23.11\n"`; `rewrite("uses: fingoldo/py-ci-shared/.github/workflows/x.yml@v1.23.1 # v1.23.1\n", "v1.23.11\n")`
  returns the pin line followed by a new line `' # v1.23.11'` and a blank line. A ref with an inner newline is refused (`False`).
- **Impact:** the ref comes from the person who runs the tool, so the harm is a malformed line and a diff, not an injection. Filed because
  the guard's stated purpose ("only letters, digits ...") is not what the regex enforces.
- **Proposed fix:** use `re.fullmatch` (or `\Z`) in `_REF`. No behaviour change for valid refs.
- **Verdict (skeptic):** CONFIRMED, P3. Fix note: Use _REF.fullmatch(ref) in main and add 'v1.23.11\n' to the refusal test. No risk for valid refs. A more important defect in the same tool, the pre-commit `rev:` that is never moved, is already filed as 57-U4 (reproduced here too), so fix both together.
- **Disposition:** RESOLVED in 7c3f611. `fullmatch`, with the refusal in the test.

## Considered and not raised
- `~/.cache/py-ci-shared` trust: `find_pg_bin` (embedded_postgres.py:73-86) runs `initdb`/`pg_ctl` from the cache without re-verifying
  them. The directory is writable only by the same user, who already runs the code, so it is not a boundary. The download path is verified:
  `_verified_wheel` checks SHA-256 before `zipfile.extractall`, and `zipfile` strips `..` from member names.
- `fetch` and `_install_timezone_database` use fixed argv, no shell, pinned digests for pgserver and tzdata. No issue.
- `sync_and_push --branch` passed to `git fetch origin <branch>` without `--`: a leading dash is an option. The user types the argument
  locally and git refuses branch names starting with `-`, so there is no untrusted source.
- `pip install -e <PY_CI_SHARED_DIR>/packages/host_gate_lock` (sync_and_push.py:187): the env var is local trust, the same as the checkout.
- `allow_marker` exempts the whole line (tracked_secret_shapes.py:187): documented design, the same marker detect-secrets uses.
- Workflow diffs since 48e49b1 (ruff-blocking default ref, self-ci matrix, the step-scoped CONSUMER_READ_TOKEN from 51-T3): no
  `${{ github.event.* }}` in run, no pull_request_target, no new secret exposure.
- release_guard `_github`: the same-host redirect handler (`_SameHostRedirects`) is in place (51-R1 re-confirmed by reading, not raised).
- No new `shell=True`, `eval`, `exec`, `pickle.load` or unsafe `yaml.load` in the changed modules (grep plus reading).
- Gate prefilter, other shapes checked by demo_d.py: `int_key_[A-Za-z0-9]{32}`, `abcdef{2}ghi`, `xyz*uvw`, `foo\.bar{0}baz`,
  `tok\-abc[0-9]+end`, `aaa+bbb`, `qwe\d+rty`, `ab.{3}cd` and alternations all stay sound. Only the hex/unicode escape is wrong (51-U1).

## Summary
| id | sev | title |
|----|-----|-------|
| 51-U1 | P2 | prefilter misses \x and \u escapes, so the secret gate is green on a real match |
| 51-U2 | P3 | operand gate reprints a literal credential from test source into the CI log |
| 51-U3 | P3 | pre-commit route follows symlinks and reads the target outside the repo |
| 51-U4 | P3 | _published_release falls back to local tags against its own docstring |
| 51-U5 | P3 | bump_pin ref guard accepts a trailing newline |

## Not covered
- Read, not run: the FIFO hang in 51-U3 (Windows host), the workflow files beyond their diffs (permissions blocks of unchanged workflows
  were covered by 51-R/51-F history only), the GitHub settings (no gh write, no fresh API GETs this round).
- Not run: the full test suites (per the rules, only single files), so whether tests/test_tracked_secret_shapes.py already covers the
  hex escape was not checked; the grep for it timed out and was stopped.
- Not checked: whether `git push` output in sync_and_push logs echoes a credential embedded in a remote URL.
- Not checked: ReDoS of consumer-supplied shape regexes (same-trust config), and the `api_floor` / `_scan_cache` JSON caches under the user home directory (read only as far as their loaders; JSON, not code).
- Not run: the gate's own tests for 51-U2 and 51-U4.

## Defects the skeptic found while verifying

## 51-U6 (P3) release_guard counts a DRAFT GitHub release as published, so rollback and prepare can accept a tag that was never published
- **Evidence:** .github/scripts/release_guard.py:226-238 (_release_tag_names), used by _published_release (241) and _release_names. _release_tag_names keeps every entry's tag_name and never looks at `draft` (or `prerelease`). Demo (audit_U/51v/demo3.py) with an API answer of v1.18.0 (draft false) and v1.19.0 (draft true): `rollback v1.19.0 --repo o/n` prints 'v1.19.0: ok to move v1 to it' and returns 0, and _published_release returns v1.19.0. GitHub's documentation says drafts are listed for callers with push access (from knowledge, not run). The rollback job has `contents: write` and passes github.token, and an owner running `prepare` locally may have such a token. The verify job has only `contents: read`. No draft was among the 5 newest releases, and release.yml creates releases without --draft, so this needs a draft made by hand. Fix: skip entries with r.get('draft') in _release_tag_names, but keep counting the full batch length for the paging test.
- **Disposition:** RESOLVED in 1697196. Drafts and pre-releases are not published releases.
