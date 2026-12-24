# 43 registry_docs_parity: round 2026-12-22 (U)

Commit audited: `9c77ed4` (v1.23.27). Scope: README, CLAUDE.md, WRITING_TESTS.md, `packages/host_gate_lock/README.md`, CHANGELOG 1.23.20 to 1.23.27,
`registry.toml` and `registry.INTERNAL_MODULES` against the code.

Method: 11 parity test files in one process (`test_package_inventory`, `test_changelog_mentions_new_gates`, `test_changelog_actions`,
`test_registry_since`, `test_registry_summaries`, `test_host_gate_lock_package`, `test_docs_inventory_parity`, `test_changelog_promise_parity`,
`test_tracker_summary_parity`, `test_tool_pin_docs`, `test_readme_env_var_parity`): 1070 passed. A script that looks up every backticked
snake_case or CONSTANT_CASE name, `--flag` and file name of the four documents in the tracked code. A per-module check of README row, CHANGELOG
mention and `since` for every public module added since 48e49b1. The commits of v1.23.23 to v1.23.27 were read against their CHANGELOG sections.

Not covered: whether the prose of each README gate section describes the gate's current rules (only names, flags and versions were checked).

## 43-U1 (P3) README and CLAUDE.md still describe Python 3.14 as a preview leg and the local release matrix as 3.9 to 3.13
- **Evidence:** README.md:7: "Supported Python: 3.9 to 3.13 and 3.15 (the blocking self-ci legs ...). 3.14 runs in CI as a preview leg that cannot
  fail a release until it has run green once." CLAUDE.md:69: "the whole suite on Python 3.9 to 3.13". The code since dc6449b (1.23.23):
  `self-ci.yml:44` `python: ["3.9", ..., "3.14", "3.15"]`, `release_local.py:42` `PYTHONS = ("3.9", ..., "3.14", "3.15")`, and `pyproject.toml` has the
  3.14 classifier. The README sentence also says that the classifiers list the same versions, which is now wrong.
- **Impact:** a consumer on 3.14 reads that a red 3.14 does not block a release, while it does.
- **Proposed fix:** correct both sentences, and add a test that compares the versions named in them with `release_local.PYTHONS`.
- **Verdict (skeptic):** CONFIRMED, P3. As reported. One addition: the CLAUDE.md:69 range was already stale before dc6449b, because 523aa4c (2026-11-13) added 3.15 to release_local.PYTHONS. It is now missing two versions, not one. Fix note: Correct both sentences to 3.9 to 3.15. Put the new check in the existing tests/test_python_classifiers_match_ci.py, which already computes the blocking set and pins the classifiers to it but never reads README. The test must expand a range such as '3.9 to 3.15', or it will not see 3.10 to 3.14. Alternatively, let CLAUDE.md say 'every Python of self-ci's matrix', as the release_local docstring does, so that there is nothing to drift. No consumer is affected.
- **Disposition:** RESOLVED in 7253dc9. Both documents name 3.9 to 3.15 and 3.14 as blocking; tests/test_python_classifiers_match_ci.py compares the README with the matrix.

## 43-U2 (P3) two comments still say that GitHub Actions cannot run on this account
- **Evidence:** `.pre-commit-config.yaml:103` "which cannot run on this account (no Actions)"; `.github/scripts/release_local.py:3` "GitHub Actions cannot
  run on this account (every job fails to start on billing)". CLAUDE.md "Before pushing" says that Actions runs on this public repo, and CI run
  50954872477 of 2026-12-22 ran its matrix.
- **Impact:** a reader, human or agent, treats a red CI as noise. That is a costly mistake in the repo whose release job depends on self-ci.
- **Proposed fix:** say what is true: Actions runs; the local script is the fallback for when it is down.
- **Verdict (skeptic):** CONFIRMED, P3. Four places say it, not two: .pre-commit-config.yaml:103, .github/scripts/release_local.py:3-4, and also tests/test_release_local.py:1 ('the release path while GitHub Actions cannot run on this account') and :166 ('The workflow jobs that cannot run on this account'). The release_local.py docstring makes two more false statements: that release.yml and the self-ci run 'never happen', and in step 5 'Only this script moves v1'. The cited run 50954872477 did run its matrix, but it ended in failure. Fix note: Reword all four places and the 'Only this script moves v1' line in one pass. Leave CHANGELOG.md:458 as history. README.md:696 and .pre-commit-config.yaml:12 are conditional ('When Actions cannot run') and are correct. Text only, no behaviour risk. The stated impact is somewhat overstated, because CLAUDE.md, which agents read first, already says the right thing.
- **Disposition:** RESOLVED in 7253dc9. All four places are reworded: Actions does run, `release_local.py` is the path for the time when it does not. The entry in the CHANGELOG stays, it was true when written.

## 43-U3 (P3) four user-facing tools are in no user-facing document
- **Evidence:** `host_gate_lock`, `sync_and_push`, `wrap_prepush_hooks` and `host_load` are registered only in `registry.INTERNAL_MODULES`
  (`registry.py:77-80`), whose own reasons call the first three CLI tools, one of them for consumers ("puts a consumer's heavy pre-push hooks behind the
  host gate lock"). `git grep -E "host_gate_lock|sync_and_push|wrap_prepush_hooks" -- README.md CLAUDE.md WRITING_TESTS.md` finds nothing.
  The CHANGELOG and `packages/host_gate_lock/README.md` are the only prose about them.
- **Impact:** a consumer cannot find the tools, and their options and exit codes are part of no stated promise.
- **Alternative reading:** "internal" may be meant as "no stability promise". Then the README should say that in one line.
- **Proposed fix:** a short README section "Tools for a shared developer machine" with the command line of each, and a note about their stability.
- **Verdict (skeptic):** PARTLY, P3. Two command-line tools, sync_and_push and wrap_prepush_hooks, have no usage text in any README. host_gate_lock is documented, with its command line, in packages/host_gate_lock/README.md, but the main README never links to it. host_load is not a user-facing tool: it is a library module with no main. The real contract gap is that wrap_prepush_hooks exports assert_pre_push_hooks_under_lock, which a consumer already imports, while the registry lists the module as 'not part of the public surface' and README's compatibility promise covers only registered modules. Fix note: A short hand-written README section for host_gate_lock (linking to its package README), sync_and_push and wrap_prepush_hooks, plus one sentence on stability, is enough. Leave host_load out. Keep the section outside the generated gate catalogue, which release_guard prepare rewrites. For wrap_prepush_hooks a better fix may be to register it, as install_safe_hook is registered with kind 'cli', because a consumer depends on its assert_* function. That costs a registry.toml row with since and summary, a catalogue row and removal from INTERNAL_MODULES, or the inventory tests fail.
- **Disposition:** RESOLVED in f297fd8. The README has a section for `host_gate_lock`, `wrap_prepush_hooks` and `sync_and_push`; the last two are registered. tests/test_documented_surface.py fails for a command line that no document names.

## Considered and not raised
- Names in the four documents that are absent from the code: ten hits, all explained. README.md:18, 572, 713 and 935 name files of consumer repos;
  the CLAUDE.md hits are test files that exist.
- `optional_dep_test_import`, `salted_hash_seed` and `unread_declared_field` have no README row: they are `code_audit` scanners, which README does not list one by one.
- CHANGELOG 1.23.23 to 1.23.27: every commit that a consumer can notice has an entry.

## Defects the skeptic found while verifying

## 43-U4 (P2) The audited commit fails the repo's own blocking ruff check, so release v1.23.27 was tagged but never published, while the README install line and the CHANGELOG present it as released
- **Evidence:** src/py_ci_shared/cuda_hw_tuned_literals.py:37. Line 37 is `from typing import Iterator, Optional, Union`. `uvx ruff@0.16.10 check --no-cache src tests` (the RUFF_VERSION pin) at 9c77ed4 reports 'Found 1 error', on this line; the CI log names it as UP035. This is the run that 43-U2 cites as proof that CI works: 50954872477 concluded failure. Its three integration-ruff-blocking jobs and all four 3.11 test legs failed, although pytest passed in each of those legs (for example '13775 passed' on ubuntu-24.04). The v1.23.27 release run 50954883067 then failed its verify job with 'self-ci did not succeed for this commit: failure'. `git ls-remote`: tag v1.23.27 points at 9c77ed4, but v1 is still at 8939f86, which is v1.23.26. `gh release view v1.23.27` says 'release not found'. So @v1 consumers do not get 1.23.27, including the new cuda_hw_tuned_literals gate, although README.md:14 installs @v1.23.27 and CHANGELOG has the heading. Fix: import Iterator from collections.abc and release the next version, since CLAUDE.md says a pushed tag is never moved.
- **Disposition:** RESOLVED in 7f62754. The errors are gone, and the version text says which release is the newest published one. The dead tag stays, so the fix ships as 1.23.28.

## 43-U5 (P3) CHANGELOG 1.23.18 carries the same 'Heavy gates are sized and queued by live machine load' entry twice
- **Evidence:** CHANGELOG.md:186-187. Both lines sit under the '## 1.23.18' heading (line 158) and share their opening and most of their text, from 'Heavy gates are sized and queued by live machine load' to 'offers `assert_pre_push_hooks_under_lock` for a consumer's meta test'. Line 187 (1523 bytes, blame 6781c735) adds the standalone host-gate-lock package; line 186 (1194 bytes, blame db4494a7) is the earlier wording that was left behind. Fix: delete line 186, after moving into 187 any closing sentence that 187 lacks.
- **Disposition:** RESOLVED in 79e0d26. The older of the two lines is deleted; everything it says stands in the other one.
