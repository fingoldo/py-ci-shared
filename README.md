# py-ci-shared

[![CI](https://github.com/fingoldo/py-ci-shared/workflows/CI/badge.svg)](https://github.com/fingoldo/py-ci-shared/actions/workflows/self-ci.yml)
[![Config drift check](https://github.com/fingoldo/py-ci-shared/actions/workflows/config-drift-check.yml/badge.svg)](https://github.com/fingoldo/py-ci-shared/actions/workflows/config-drift-check.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Supported Python: 3.9 to 3.15 (the blocking self-ci legs; the package's classifiers list the same versions).

Shared CI/lint tooling for fingoldo Python projects (`mlframe`, `pyutilz`, and future repos). Single source of truth for the CI/lint conventions that used to be independently duplicated (and drift) across each project's `.github/workflows/`, `scripts/`, and `pyproject.toml`.

Two things live here, each solving a different half of the duplication:

1. **Reusable GitHub Actions workflows** (`.github/workflows/*.yml`, invoked via `workflow_call`) for the pieces of CI that are identical in *behavior* across repos: the blocking ruff gate, the filtered Black check, the mypy strict-mode-beachhead pattern, the mypy-full advisory pass, the blocking lint bundle (`lint-blocking.yml`: codespell, yamllint, bandit, actionlint, zizmor, vulture, interrogate, deptry), the advisory bundle (`lint-advisory.yml`: full ruff, mccabe complexity, pip-audit of the calling project, import-linter, pydoclint, semgrep), and the MkDocs docs build/deploy.
2. **An installable package** (`py_ci_shared`, installed with `pip install "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared.git@v1.23.34"`) for the pieces that are identical in *code*: over a hundred gates (listed in the [Gate catalogue](#gate-catalogue)), the command-line tools such as `black_filtered_apply` and the warn-only pre-commit wrappers, a pytest plugin that runs the gates a repo enables in `[tool.py_ci_shared]`, and the `py-ci-shared` command.

Plus `configs/ruff-base.toml`: the shared `[tool.ruff.lint] select`/`ignore` superset, pulled into each consuming repo's own `pyproject.toml` via ruff's native `extend` mechanism (a real config-merge, not copy-paste) — see below.

**Deliberately NOT here:** anything whose shared surface is small relative to the parametrization cost (`sklearn-matrix-ci.yml`, `gpu-matrix.yml`, a shared `release.yml`, `numba-coverage.yml`'s hardcoded test-path lists; this repo's own `.github/workflows/release.yml` releases py-ci-shared itself and is not meant to be called), and anything inherently project-specific (vulture whitelists, per-repo meta-test suites, the `test`/`build` jobs in each repo's own `ci.yml`). Those stay local to each repo.

## Writing tests: [WRITING_TESTS.md](WRITING_TESTS.md)

A convention for every project that consumes this package, derived from what a mutation sweep of a
3,676-test suite actually found: five shapes of test that a one-step change to the code slips past,
and the habit that closes each. Written that way in the first place, a sweep has nothing to report --
which matters because a sweep costs hours and the habits cost nothing.

## Why a separate repo, not part of `pyutilz`

`pyutilz` is a runtime dependency (real library code other repos `import`). Bundling CI tooling into it would couple tooling-script releases to runtime-code releases, and `pyutilz`'s own meta-tests (import-cycle checks, docstring-coverage snapshots, etc.) are specific to *its own* codebase structure — not generic/reusable against arbitrary consumer repos. Keeping this concern separate keeps both repos' release history clean.

## Adopting in a new repo

In this order (every consumer today pins a release SHA, see [Pinning and releases](#pinning-and-releases)):

1. Add py-ci-shared as a dev dependency pinned to a release commit, with the release in a trailing comment: `py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared.git@<release-sha>  # vX.Y.Z`.
2. Enable gates in `[tool.py_ci_shared]` (one gate to start; see [Configuring gates](#configuring-gates-tool-py_ci_shared)).
3. Add the pre-commit hooks `py-ci-shared-run-all` and `pinned-tool-versions` from `.pre-commit-hooks.yaml`, pinned to the same release.
4. Run `python -m py_ci_shared.install_safe_hook` once per clone after `pre-commit install`, and `python -m py_ci_shared.install_safe_hook --check` to confirm it stayed patched.
5. Set up the ruff shared config with `setup_env` (see [Using the shared ruff config](#using-the-shared-ruff-config)).
6. Wrap each reusable workflow you use, pinned to the same release SHA with its `# vX.Y.Z` comment. Every SHA a bump changes is listed under [Pinning and releases](#pinning-and-releases).

## Using the reusable workflows

A consuming repo's own workflow file becomes a thin wrapper, pinned to a release commit (`@v1` also works, see below):

```yaml
# .github/workflows/black-filtered.yml
name: Black
on:
  push: {branches: [main, master]}
  pull_request: {branches: [main, master]}
jobs:
  black:
    uses: fingoldo/py-ci-shared/.github/workflows/black-filtered.yml@<release-sha>  # vX.Y.Z
    with:
      check-path: src/mlframe
```

See each workflow file's header comment for its full input list. Available workflows: `ruff-blocking.yml`, `black-filtered.yml`, `mypy-beachhead.yml`, `mypy-full.yml`, `lint-blocking.yml`, `lint-advisory.yml`, `docs.yml`, `gates.yml` (runs `py-ci-shared run-all` for the gates the repo lists under `[tool.py_ci_shared]`; off unless the caller passes `enabled: true`).

**The moving `@v1` tag is also allowed (2026-08-22 policy change), though no consumer uses it today.** `v1` always points at the latest `v1.x`
release, so cutting a release here propagates to every consumer at once — no per-repo SHA bump.
Pushing a `vX.Y.Z` tag runs `.github/workflows/release.yml`, which moves `v1` to it (see
[Pinning and releases](#pinning-and-releases)); nobody re-points it by hand.

**Compatibility promise for `@v1`.** Tracking a moving tag is only safe if what moves under it is bounded:

- *Stable within v1* (removed or changed incompatibly only in a v2): the names in `py_ci_shared._core.__all__`;
  every registered module's `find_*`/`assert_*` functions and their existing keyword arguments (new keywords arrive
  with defaults that keep the old behaviour); the `[tool.py_ci_shared]` keys; the `py-ci-shared` subcommands, their
  flags and exit codes (0 pass, 1 findings, 2 usage or configuration error); the baseline file formats a gate reads;
  the reusable workflows' inputs.
- *May change within v1*: a gate may get STRICTER when that fixes a defect (a case it missed, a file it skipped, a
  malformed config it accepted), so a consumer can go red after a release with no change of its own; anything
  private (`_`-prefixed modules and names), message wording, and module internals.
- *How a change is announced*: every entry in `CHANGELOG.md` that can turn a green consumer red, or that changes what
  a refresh writes (1.18.0 made `refresh` shrink-only, which broke CI that seeded baselines with `--refresh-*`), starts
  with **Behaviour change** and says what to do. Refresh semantics change only that way, never silently.

This replaces the previous "pin every consumer to an exact tag/SHA" rule, which did not survive
contact with reality: consumers drifted onto *different* pins of the same workflow (`algopacksimple`
held three distinct SHAs across its own workflow files, `llm_bench` two), and the manual bump was
skipped often enough that most satellites sat many releases behind. The old rule's stated benefit —
"a behavior change is a reviewable diff, not an invisible side effect" — assumed CI actually runs
and gates on every consumer; for private repos out of free GitHub Actions minutes that review gate
was fictional, so the pin bought toil without buying safety.

Still pin to a full SHA when *you* are not the owner of the upstream: the threat a SHA pin defends
against is an upstream maintainer moving a tag under you, which does not apply to a first-party
repo (whoever could move this tag could equally push to the consumer directly).

`@main` specifically never resolves at all — this repo's default branch is `master` — and GitHub
does not fall back to the actual default branch when a `uses:` ref doesn't resolve; a stale/wrong
ref fails the whole calling workflow at parse time with "reference to workflow should be either a
valid branch, tag, or commit" and zero jobs ever run, which is easy to lose time to since the error
never shows up in any job log.

## Using the installable package

```bash
pip install "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared.git@<release-tag>"
```

An unpinned install tracks master and changes without a commit in your repo: install a release tag.

To hack on this repo itself, install a local clone in editable mode instead, so edits under `src/py_ci_shared` take effect without reinstalling. The `[dev]` extra pulls in everything the test suite imports (`pytest`, `black`, `ruff`, `pydantic`, `pyutilz`, `pre-commit`, `numpy`, `sqlalchemy`, `pytest-cov`, `pytest-timeout` ...), so no test skips for a missing package; drop it for a runtime-only install:

```bash
git clone https://github.com/fingoldo/py-ci-shared.git
cd py-ci-shared
python -m pip install -e ".[dev]"
python -m pip install -e packages/host_gate_lock    # the pre-push hooks start it
```

Quote the argument: unquoted `[dev]` is glob syntax in most shells (and `pip install -e .[dev]` fails outright in zsh). On Windows, call the interpreter explicitly (`python.exe -m pip install -e ".[dev]"`) so the install lands in the environment you expect. The console scripts (`py-ci-shared`, `safe-precommit`, `py-ci-install-safe-hook`, `py-ci-setup-env`) are on `PATH` right after this, and `python -m py_ci_shared.setup_env` will point `PY_CI_SHARED_DIR` at the clone.

Then, in place of the old `python scripts/black_filtered_apply.py ...`:

```bash
python -m py_ci_shared.black_filtered_apply --config pyproject.toml --check src/mlframe
```

### pytest-randomly and thinc: "Seed must be between 0 and 2**32 - 1"

On an interpreter that has both pytest-randomly and spaCy (which brings thinc), roughly half of all tests error at setup
and teardown with `ValueError: Seed must be between 0 and 2**32 - 1`, in any repository. pytest-randomly (4.0.1 through
5.0.0, checked 2026-09-24) seeds each test with `randomly_seed + crc32(node id)`, which passes 2**32 about half the time;
it reduces the value for its own numpy call but hands it raw to every `pytest_randomly.random_seeder` entry point, and
thinc registers `fix_random_seed`, which calls `numpy.random.seed` with it. Upgrading pytest-randomly does not help, and
`-p no:randomly` only hides it by throwing away test-order randomisation.

`py_ci_shared.randomly_seed_guard.bound_randomly_reseeders()` reduces the seed the same way pytest-randomly already does
for numpy, so ordering and per-test determinism are unchanged. The package's pytest plugin calls it in `pytest_configure`;
a repository that does not load the plugin calls it from its own `conftest.py`:

```python
from py_ci_shared.randomly_seed_guard import bound_randomly_reseeders

def pytest_configure(config):
    bound_randomly_reseeders()
```

glossum, pyutilz and mlframe each carry an older copy of this fix in their `conftest.py` (a wrapper around
`thinc.api.fix_random_seed`); they work, and can be replaced by the call above.

`format_warn.py` is already fully generic. `bandit_warn.py` and `vulture_warn.py` take `--src-path src/mlframe` (required; the `PY_CI_SHARED_SRC_PATH` environment variable is the fallback), and `vulture_warn.py` also takes `--whitelist scripts/vulture_whitelist.py` (optional; `PY_CI_SHARED_VULTURE_WHITELIST` is its fallback). Pass them as the hook's `args:` in `.pre-commit-config.yaml`: pre-commit has no per-hook `env:` key, so the environment variables only help when the caller's shell exports them. Each of the three, and `advisory_warn`, exits 0 whatever it finds and 2 on a command line it cannot use, such as a misspelled `--src-path`: it would scan nothing, and pre-commit does not show the output of a hook that exits 0.

## Gate catalogue

Every public module, generated from [`py_ci_shared.registry`](src/py_ci_shared/registry.py) by
`py-ci-shared list --markdown`; `tests/test_package_inventory.py` fails when this table, the registry, the
modules on disk or their test files disagree. `kind` is `gate` (an `assert_*` function you call from a test or
enable in `[tool.py_ci_shared]`), `cli` (run with `py-ci-shared tool <name>`) or `library` (scanners you wrap). A module
with both an `assert_*` entry and a `main` is a `gate` with `cli = true`: `kind` says how a consumer uses it, `cli` that it also runs from the command line.
`mutation_teeth` and `teeth_sweep` are explained in [WRITING_TESTS.md](WRITING_TESTS.md).

<!-- gate-catalogue:start (generated by `py-ci-shared list --markdown`; do not edit by hand) -->

| module | kind | since | entry | what it checks |
|---|---|---|---|---|
| [`adoption_matrix`](src/py_ci_shared/adoption_matrix.py) | cli | 1.17.0 | `main` | Which consumer repos run which modules, whether their py-ci-shared pins agree or move, and where a gate skips itself |
| [`adoption_sha_ref`](src/py_ci_shared/adoption_sha_ref.py) | cli | 1.23.10 | `main` | Flags a consumer workflow that pins a between-release SHA of the reusable workflows without py-ci-shared-ref (report only) |
| [`advisory_warn`](src/py_ci_shared/advisory_warn.py) | cli | 1.0.0 | `main` | Warn-only advisory-taste check for the pre-commit hook |
| [`alembic_concurrently`](src/py_ci_shared/alembic_concurrently.py) | gate | 1.8.0 | `assert_concurrently_is_in_autocommit_blocks` | An Alembic migration runs ``CONCURRENTLY`` only inside ``autocommit_block()`` |
| [`answer_invariants`](src/py_ci_shared/answer_invariants.py) | gate | 1.23.28 | `assert_same_answer_in_every_language` (+5) | Assertions over the functions of a service that answers people: what may change an answer, and what may not |
| [`api_floor`](src/py_ci_shared/api_floor.py) | gate | 1.20.0 | `assert_api_floor` | Standard-library API newer than the ``requires-python`` floor, outside a version guard (vermin, guard-aware) |
| [`append_only_log_shrink`](src/py_ci_shared/append_only_log_shrink.py) | gate | 1.23.17 | `assert_append_only_log_shrink` | A first-parent commit may not leave an append-only data file (JSONL, gzipped JSONL) with fewer rows than its parent; waived by an Append-Only-Shrink: trailer |
| [`arb_checks`](src/py_ci_shared/arb_checks.py) | gate | 1.3.6 | `assert_arb_catalogues_are_sound` | Shared checks over Flutter ``.arb`` localization catalogues |
| [`array_copy_for_size`](src/py_ci_shared/array_copy_for_size.py) | gate | 1.23.32 | `assert_no_array_copy_for_size` | An array converted with np.asarray only to read its size is copied for nothing |
| [`atomic_write_staging`](src/py_ci_shared/atomic_write_staging.py) | gate | 1.17.0 | `assert_atomic_write_staging` | Write-then-rename staging that does not stage what it renames, and cache/baseline files rewritten in place |
| [`audit_disposition_parity`](src/py_ci_shared/audit_disposition_parity.py) | gate | 1.4.0 | `assert_dispositions_name_real_artefacts` | A finding marked RESOLVED names artefacts that exist |
| [`audit_path_references`](src/py_ci_shared/audit_path_references.py) | gate | 1.17.0 | `assert_no_open_round_paths` | Code never pins the path of an OPEN audit round |
| [`audit_round_format`](src/py_ci_shared/audit_round_format.py) | gate | 1.9.0 | `assert_tracker_statuses_countable` (+4) | An audit tracker and its round files stay countable by machine |
| [`audit_wave_filenames`](src/py_ci_shared/audit_wave_filenames.py) | gate | 1.7.0 | `assert_no_new_audit_wave_filenames` | A test file is named after what it covers, not after the audit wave that produced it |
| [`bandit_warn`](src/py_ci_shared/bandit_warn.py) | cli | 1.0.0 | `main` | Warn-only security-lint check for the pre-commit hook |
| [`banned_names_exist`](src/py_ci_shared/banned_names_exist.py) | gate | 1.23.28 | `assert_guard_greps_tell_an_error` (+1) | A guard against forbidden names forbids names that exist, and its ``grep`` tells "not found" from "could not look" |
| [`baseline_hygiene`](src/py_ci_shared/baseline_hygiene.py) | gate | 1.3.6 | `assert_baseline_is_honest` | A baseline of accepted violations stays a decision, not a landfill |
| [`baseline_ratchet`](src/py_ci_shared/baseline_ratchet.py) | library | 1.3.6 |  | Shared ratchet for structural checks with a pre-existing backlog |
| [`baseline_trend`](src/py_ci_shared/baseline_trend.py) | cli | 1.3.6 | `main` | How each baselined rule's count has moved over time, read out of git history |
| [`black_filtered_apply`](src/py_ci_shared/black_filtered_apply.py) | cli | 1.0.0 | `main` | Apply Black's reformatting to a file, EXCEPT for opcodes matching excluded classes |
| [`blind_decorator`](src/py_ci_shared/blind_decorator.py) | gate | 1.23.31 | `assert_blind_decorator` | A public decorator whose wrapper takes a coroutine or generator function, or a partial, for a plain function |
| [`bump_pin`](src/py_ci_shared/bump_pin.py) | cli | 1.23.17 | `main` | Dry-run-by-default move of one consumer checkout's py-ci-shared pins (workflow uses, ref inputs, checkout refs, pre-commit rev, clone commands, requirements and pyproject sources) to a single ref; exits 1 when a pin is left behind |
| [`cache_key_sensitivity`](src/py_ci_shared/cache_key_sensitivity.py) | gate | 1.23.8 | `assert_key_sensitive` | Every input that changes a memoised result must change its cache key, and nothing else may |
| [`caller_frame_mutation`](src/py_ci_shared/caller_frame_mutation.py) | gate | 1.23.8 | `assert_caller_frame_mutation` | Advisory (warns by default): a function that mutates a DataFrame parameter in place (X[col]=..., X.columns=..., inplace=True) without copying it |
| [`cancellation_prone_moments`](src/py_ci_shared/cancellation_prone_moments.py) | gate | 1.22.3 | `assert_cancellation_prone_moments` | Variance, skewness and kurtosis built from raw power sums cancel catastrophically on large-offset data |
| [`changelog_promise_parity`](src/py_ci_shared/changelog_promise_parity.py) | gate | 1.3.1 | `assert_changelog_bullets_satisfy_pattern` | Shared checks for the "a CHANGELOG bullet promises something, does the promise ever get kept" consistency pattern |
| [`check_scripts_do_not_write`](src/py_ci_shared/check_scripts_do_not_write.py) | gate | 1.23.28 | `assert_check_scripts_do_not_write` | A script called check... writes no tracked file, unless an option such as --record asks for it |
| [`check_then_act_outside_lock`](src/py_ci_shared/check_then_act_outside_lock.py) | gate | 1.22.12 | `assert_no_check_then_act_outside_lock` | A membership test or get on a shared dict, then a write to it, with no lock held across both |
| [`checkout_resolution`](src/py_ci_shared/checkout_resolution.py) | gate | 1.7.0 | `assert_modules_resolve_to_checkout` (+1) | The suite examines the code in THIS checkout, not a copy installed somewhere else |
| [`checkpoint_isolation`](src/py_ci_shared/checkpoint_isolation.py) | gate | 1.4.0 | `assert_outside` | Assert that no test reads or writes the on-disk state a real run of the program uses |
| [`child_process_limits`](src/py_ci_shared/child_process_limits.py) | gate | 1.23.31 | `assert_child_process_limits` | A child process with no time limit, or with output decoded with the code page of the locale |
| [`ci_default_branch_never_cancelled`](src/py_ci_shared/ci_default_branch_never_cancelled.py) | gate | 1.22.3 | `assert_ci_default_branch_never_cancelled` | A workflow that runs on a push to the default branch must never let a newer push cancel it |
| [`ci_health`](src/py_ci_shared/ci_health.py) | cli | 1.20.0 | `main` | How long each consumer repo's CI workflows have been red, with billing-blocked runs reported apart from failures |
| [`ci_install_covers_conftest`](src/py_ci_shared/ci_install_covers_conftest.py) | gate | 1.20.0 | `assert_ci_install_covers_conftest` | Every CI job that runs pytest installs the third-party packages its conftest.py files import at collection |
| [`ci_install_covers_entry_imports`](src/py_ci_shared/ci_install_covers_entry_imports.py) | gate | 1.22.3 | `assert_ci_install_covers_entry_imports` (+1) | The extras a CI job installs must cover the module-level third-party imports of the python -m or script entry it runs |
| [`ci_installs_skipped_imports`](src/py_ci_shared/ci_installs_skipped_imports.py) | gate | 1.23.31 | `assert_ci_installs_skipped_imports` | A package the tests skip on is installed by some CI job that runs pytest |
| [`ci_pin_version_skew`](src/py_ci_shared/ci_pin_version_skew.py) | gate | 1.22.0 | `assert_installed_matches_ci_pin` | The py-ci-shared version a consumer's workflows pin (the trailing # vX.Y.Z) differs from the installed one the local hooks run |
| [`ci_test_dir_reachability`](src/py_ci_shared/ci_test_dir_reachability.py) | gate | 1.3.1 | `assert_every_test_subdir_reachable` | Every subdirectory under a consumer repo's ``tests/`` must be reachable by at least one CI job -- or be explicitly whitelisted as intentionally |
| [`ci_workflow_gate`](src/py_ci_shared/ci_workflow_gate.py) | gate | 1.3.0 | `assert_continue_on_error_is_reviewed` (+1) | Every ``continue-on-error: true`` in a CI workflow file is either genuinely advisory (explicitly allowlisted) or a gate-defeating accident |
| [`ci_workflow_paths`](src/py_ci_shared/ci_workflow_paths.py) | gate | 1.3.6 | `assert_workflow_paths_exist` | A CI workflow does not name paths that do not exist, and declares its permissions |
| [`ci_workflow_timeout_gate`](src/py_ci_shared/ci_workflow_timeout_gate.py) | gate | 1.3.1 | `assert_all_jobs_have_timeout` | Every job in a CI workflow file declares ``timeout-minutes`` |
| [`cli_flag_spelling`](src/py_ci_shared/cli_flag_spelling.py) | gate | 1.23.8 | `assert_cli_flag_spelling` | The same CLI flag stem registered as both --a-b and --a_b across scripts |
| [`clock_day_boundary`](src/py_ci_shared/clock_day_boundary.py) | gate | 1.17.0 | `assert_no_clock_day_boundary` | A test that reads the real clock and shifts it by part of a day fails for part of every day |
| [`closed_audit_rounds`](src/py_ci_shared/closed_audit_rounds.py) | gate | 1.20.0 | `assert_closed_audit_rounds_append_only` | Files of a closed audit round (``audits/implemented/``) only gain lines over a revision range; edits need an ``Audit-Edit:`` trailer |
| [`code_audit_meta`](src/py_ci_shared/code_audit_meta.py) | gate | 1.1.0 | `assert_no_new_code_audit_findings` | Shared harness for the "code-audit baseline" meta-test pattern |
| [`command_parity`](src/py_ci_shared/command_parity.py) | gate | 1.23.28 | `assert_command_parity` | One command written in several places has the same parts in all of them: Dockerfile, scripts, package.json and documents |
| [`comment_repo_paths`](src/py_ci_shared/comment_repo_paths.py) | gate | 1.22.12 | `assert_comment_repo_paths` | A comment naming a tool/, scripts/ or .githooks/ path names a file that exists |
| [`commit_metadata`](src/py_ci_shared/commit_metadata.py) | gate | 1.20.0 | `assert_commit_metadata` | No commit subject starting with a BOM or invisible character, and no trailer from the repo's forbidden list (empty by default) |
| [`committed_line_endings`](src/py_ci_shared/committed_line_endings.py) | gate | 1.20.0 | `assert_committed_line_endings` | Committed (index) blobs with bare CR, mixed CRLF/LF or CRLF line endings |
| [`complexity_ratchet`](src/py_ci_shared/complexity_ratchet.py) | gate | 1.18.0 | `assert_complexity_does_not_grow` | No NEW function over the cyclomatic-complexity limit (ruff C901), and the ones already over it may not grow |
| [`conceded_defect_pins`](src/py_ci_shared/conceded_defect_pins.py) | library | 1.17.0 |  | Tests that say the behaviour is wrong and then pin it exactly |
| [`config_call_site_parity`](src/py_ci_shared/config_call_site_parity.py) | gate | 1.3.0 | `assert_every_cfg_get_call_resolves_to_a_schema_field` (+4) | Shared checks for the "``cfg().get(section, key, default, type_)`` call-site vs Pydantic schema" consistency pattern |
| [`config_drift_check`](src/py_ci_shared/config_drift_check.py) | cli | 1.1.1 | `main` | Reports [tool.ruff]/[tool.mypy] config divergence across consumer repos |
| [`config_getattr_default_parity`](src/py_ci_shared/config_getattr_default_parity.py) | gate | 1.17.0 | `assert_getattr_defaults_match_schema` | ``getattr(cfg, "field", <literal>)`` whose literal disagrees with the field's own default |
| [`connect_error_echo`](src/py_ci_shared/connect_error_echo.py) | gate | 1.21.0 | `assert_no_connect_error_echo` | Database connect failures whose exception text is printed: libpq echoes the connection string, password included |
| [`connection_liveness_kwargs`](src/py_ci_shared/connection_liveness_kwargs.py) | gate | 1.21.1 | `assert_every_connection_has_liveness_kwargs` | Every call that opens a network database connection sets TCP keepalives |
| [`constant_fallback_cache_key`](src/py_ci_shared/constant_fallback_cache_key.py) | gate | 1.22.3 | `assert_constant_fallback_cache_key` | A digest or cache-key builder whose except handler returns a literal constant, so every failing input shares one key |
| [`constant_relations`](src/py_ci_shared/constant_relations.py) | gate | 1.21.0 | `assert_constant_relations` | A declared relation between numeric constants and config defaults across packages holds |
| [`consumer_import_census`](src/py_ci_shared/consumer_import_census.py) | gate | 1.20.0 | `assert_consumer_imports_resolve` (+1) | A library checkout still resolves every name its consumer repos import from it, honouring its module alias map |
| [`container_builds_are_pinned`](src/py_ci_shared/container_builds_are_pinned.py) | gate | 1.23.28 | `assert_container_builds_are_pinned` | A Dockerfile names what it takes from outside by its content: digests, checksums, commits and lock files |
| [`content_hash_version_bump_gate`](src/py_ci_shared/content_hash_version_bump_gate.py) | gate | 1.3.1 | `assert_version_bumped_with_content` | Shared harness for the "N files feed a version/cache-key constant that must be bumped by hand whenever those files change" meta-test pattern |
| [`contract_ledger`](src/py_ci_shared/contract_ledger.py) | gate | 1.23.2 | `assert_fixture_fresh` (+2) | Committed ledgers of what an API may emit (literals, status codes, promise strings, value shapes), a stale-fixture check, full-document equality that names added and removed paths, and a before/after writer probe |
| [`core_only_import`](src/py_ci_shared/core_only_import.py) | gate | 1.23.31 | `assert_core_only_import` | With no extra installed every module imports or names the extra it needs |
| [`corpus_drift`](src/py_ci_shared/corpus_drift.py) | cli | 1.18.0 | `main` | Per-gate finding counts over real consumer repos, and the nightly jumps, drops to zero and new errors between them |
| [`cors_exposed_headers`](src/py_ci_shared/cors_exposed_headers.py) | gate | 1.23.28 | `assert_cors_headers_are_exposed` | A header that a service sets for its browser client is named in ``expose_headers`` of ``CORSMiddleware`` |
| [`coverage_config_parity`](src/py_ci_shared/coverage_config_parity.py) | gate | 1.17.0 | `assert_coverage_config_parity` | Coverage config that a CI run inherits without meaning to: a whole-suite ``fail_under`` on a narrow run, and njit bodies no run can see |
| [`cross_package_private_names`](src/py_ci_shared/cross_package_private_names.py) | gate | 1.21.1 | `assert_cross_package_private_names` | A package does not import or reach underscore-private names of another package's modules (by bare module name, from-import or alias) |
| [`cuda_atomic_determinism`](src/py_ci_shared/cuda_atomic_determinism.py) | gate | 1.23.17 | `assert_cuda_atomic_determinism` | Every CUDA kernel with a floating-point atomicAdd carries a written determinism note, because a float atomic sum is order-dependent while integer counts are exact |
| [`cuda_barrier_divergence`](src/py_ci_shared/cuda_barrier_divergence.py) | gate | 1.23.17 | `assert_cuda_barrier_divergence` | CUDA kernel strings place no __syncthreads() inside thread-dependent control flow (advisory: nor after a thread-dependent return) |
| [`cuda_block_slack_declared`](src/py_ci_shared/cuda_block_slack_declared.py) | gate | 1.23.24 | `assert_cuda_block_slack_declared` | A column-block sizing call in a function that sorts on the device declares the scratch the sort needs (slack=), as the arrays it keeps are not the whole peak |
| [`cuda_clang_tidy`](src/py_ci_shared/cuda_clang_tidy.py) | cli | 1.23.17 | `main` | Runs the CUDA.md 17 clang-tidy pass over the CUDA kernel strings of a package (placeholders resolved, unresolved ones reported, absence of clang-tidy a loud skip) |
| [`cuda_coalesced_reads`](src/py_ci_shared/cuda_coalesced_reads.py) | gate | 1.23.10 | `assert_cuda_coalesced_reads` | A CUDA kernel reads global memory coalesced: no thread-derived row times a stride, no thread-derived run of a run table, unless a coalescing-ok reason says why |
| [`cuda_const_restrict`](src/py_ci_shared/cuda_const_restrict.py) | gate | 1.23.17 | `assert_cuda_const_restrict` | A CUDA kernel pointer parameter the kernel never writes through is declared const (and __restrict__ where it does not alias) |
| [`cuda_device_idioms`](src/py_ci_shared/cuda_device_idioms.py) | gate | 1.23.17 | `assert_cuda_device_idioms` | Three CUDA device idioms, each one line with a documented replacement and a regression to catch when it is written: literal device ids, small-integer cupy power, direct axis-0 device sorts |
| [`cuda_fallback_logged`](src/py_ci_shared/cuda_fallback_logged.py) | gate | 1.23.17 | `assert_cuda_fallback_logged` | A CUDA handler that catches a device failure and silently finishes on the CPU hides a slowdown: say so with a log, a throttled warning, or re-raise |
| [`cuda_grid_caps`](src/py_ci_shared/cuda_grid_caps.py) | gate | 1.23.17 | `assert_cuda_grid_caps` | A CUDA launch grid is not capped by a literal tuned on one card (min(64, ...), a *_BLOCKS constant of 16..512 used in a grid) instead of following SM count x resident blocks x waves |
| [`cuda_hw_tuned_literals`](src/py_ci_shared/cuda_hw_tuned_literals.py) | gate | 1.23.28 | `assert_cuda_hw_tuned_literals` | GPU code reads the card it runs on: no shared-memory byte literals (48 * 1024), non-opt-in MaxSharedMemoryPerBlock reads, assumed device values (.get("MultiProcessorCount", 16), sms = 8) or literals scaling an SM count or L2 size |
| [`cuda_kernel_factories`](src/py_ci_shared/cuda_kernel_factories.py) | gate | 1.23.10 | `assert_cuda_kernel_factories` | A kernel factory kernel(cp, real) that the register-pressure registry does not list is a kernel whose spills nobody checks on a device |
| [`cuda_kernel_fp_types`](src/py_ci_shared/cuda_kernel_fp_types.py) | gate | 1.23.17 | `assert_cuda_kernel_fp_types` | A type-generic CUDA kernel source ({REAL}/{ACC}) contains no bare double or float, and no unsuffixed FP64 literal on a REAL value (advisory) |
| [`cuda_kernel_integer_width`](src/py_ci_shared/cuda_kernel_integer_width.py) | gate | 1.22.3 | `assert_cuda_kernel_integer_width` | CUDA kernel source strings use 64-bit integer types: no platform-width long, no int-typed products of two sizes |
| [`cuda_kernel_names`](src/py_ci_shared/cuda_kernel_names.py) | gate | 1.23.10 | `assert_cuda_kernel_names` | Every __global__ kernel name written in a source file appears in a kernel source the offline compile check built for that file, so a dropped kernel is a finding, not a pass |
| [`cuda_kernel_pointer_types`](src/py_ci_shared/cuda_kernel_pointer_types.py) | gate | 1.23.8 | `assert_cuda_kernel_pointer_types` | CUDA kernel pointer parameters are type-templated, not a bare double* / float*: a float32 buffer bound to a double* is read past its end |
| [`cuda_kernel_sources`](src/py_ci_shared/cuda_kernel_sources.py) | library | 1.23.11 |  | AST extraction of the CUDA kernel source strings of a package: every assignment whose value holds a __global__ string (plain, wrapped, concatenated or f-string) and a module-level string constant by name |
| [`cuda_ktc_residency`](src/py_ci_shared/cuda_ktc_residency.py) | gate | 1.23.17 | `assert_cuda_ktc_residency` | A GPU-capable kernel-tuning-cache registration (kernel_tuner with gpu_capable) declares its residency scenarios (residencies=, a module _SWEEP_RESIDENCIES) or states the single boundary with a reasoned marker |
| [`cuda_launch_bounds_literal`](src/py_ci_shared/cuda_launch_bounds_literal.py) | gate | 1.23.17 | `assert_cuda_launch_bounds_literal` | A __launch_bounds__(threads, minBlocks) must not hard-code minBlocks as a number tuned on one card |
| [`cuda_launch_geometry`](src/py_ci_shared/cuda_launch_geometry.py) | gate | 1.23.8 | `assert_cuda_launch_geometry` | A CUDA kernel launch takes its block size from the device (occupancy, registers, shared memory), not from a literal tuned on one card |
| [`cuda_memory_share_gates`](src/py_ci_shared/cuda_memory_share_gates.py) | gate | 1.23.24 | `assert_cuda_memory_share_gates` | A device or host memory gate is sized from the bytes the operation needs plus a margin, not from a fraction of the card or of the free memory (free * 0.25, room // 5, a *_FRACTION constant) |
| [`cuda_nvrtc_headers`](src/py_ci_shared/cuda_nvrtc_headers.py) | gate | 1.23.17 | `assert_cuda_nvrtc_headers` | No CUDA kernel source uses a host-header macro (INFINITY, NAN, FLT_MAX, INT_MAX, ...) that NVRTC leaves undefined |
| [`cuda_offline_arch`](src/py_ci_shared/cuda_offline_arch.py) | library | 1.23.17 |  | The generic body of an offline per-architecture CUDA kernel test: which architectures, whether the toolchain is there, and what a ptxas result must satisfy |
| [`cuda_offline_report`](src/py_ci_shared/cuda_offline_report.py) | library | 1.23.10 |  | Offline NVRTC to ptxas build of a CUDA kernel source and its per-entry resource report (registers, spills, shared memory, launch bounds, occupancy) with a per-architecture failure table |
| [`cuda_optout_allocations`](src/py_ci_shared/cuda_optout_allocations.py) | gate | 1.23.17 | `assert_no_device_allocations` (+1) | Allocation-counting harness for a GPU opt-out (cupy allocator and numba device arrays, frame-walk probe allowlist) plus a check that the opt-out variables are honoured |
| [`cuda_parity_test_shape`](src/py_ci_shared/cuda_parity_test_shape.py) | gate | 1.23.17 | `assert_cuda_parity_test_shape` | A GPU-versus-host parity test runs on two or more independent seeds or datasets |
| [`cuda_profile_records`](src/py_ci_shared/cuda_profile_records.py) | gate | 1.23.17 | `assert_cuda_profile_records` | Every module that defines a CUDA kernel has a profile record with the contract's required fields, and the known-missing records may only shrink |
| [`cuda_tree_reduction_block`](src/py_ci_shared/cuda_tree_reduction_block.py) | gate | 1.23.17 | `assert_cuda_tree_reduction_block` | A block-size helper whose result feeds a CUDA tree-reduction kernel must return a power of two |
| [`cuda_warp_intrinsics`](src/py_ci_shared/cuda_warp_intrinsics.py) | gate | 1.23.17 | `assert_cuda_warp_intrinsics` | CUDA kernel strings use no legacy unmasked __shfl* (undefined on sm_70+) and never call a _sync intrinsic with the full warp mask inside a thread-dependent if |
| [`cuda_wide_load_alignment`](src/py_ci_shared/cuda_wide_load_alignment.py) | gate | 1.23.17 | `assert_cuda_wide_load_alignment` | A CUDA kernel that casts a byte pointer to a wider type must declare a stride, pitch, pad or ld parameter for the alignment |
| [`cwd_program_lookup`](src/py_ci_shared/cwd_program_lookup.py) | gate | 1.23.31 | `assert_cwd_program_lookup` | ``shutil.which``, which on Windows looks in the current folder before ``PATH`` |
| [`dart_doc_examples`](src/py_ci_shared/dart_doc_examples.py) | gate | 1.23.28 | `assert_dart_doc_examples_compile` | The Dart examples in documents and doc comments still fit the code they show |
| [`dart_library_reachability`](src/py_ci_shared/dart_library_reachability.py) | gate | 1.23.28 | `assert_library_files_are_reached` | Every file under lib/ is reached from main.dart, or from a public library of a package, through import, export and part |
| [`dart_scanners`](src/py_ci_shared/dart_scanners.py) | library | 1.3.6 |  | Shared structural scanners over Dart/Flutter source |
| [`dart_statement_deletion`](src/py_ci_shared/dart_statement_deletion.py) | cli | 1.23.28 | `main` | Delete one statement of a Dart file at a time and see whether a test fails |
| [`dart_untested_members`](src/py_ci_shared/dart_untested_members.py) | gate | 1.23.28 | `assert_dart_members_are_tested` | No public function, method or getter of a Dart package that no test ever runs, by the coverage of flutter test --coverage |
| [`dataclass_case_completeness`](src/py_ci_shared/dataclass_case_completeness.py) | gate | 1.5.0 | `assert_every_dataclass_has_a_case` | Every dataclass of a given kind has a test case, or an exemption with a reason |
| [`db_transaction_completeness`](src/py_ci_shared/db_transaction_completeness.py) | gate | 1.17.0 | `assert_no_new_incomplete_transaction` | A function that runs a statement on a database-handle parameter must also close the transaction it opened -- a ``commit()`` or ``rollback()`` on |
| [`ddl_lock_safety`](src/py_ci_shared/ddl_lock_safety.py) | gate | 1.22.0 | `assert_ddl_files_lock_safe` | Plain SQL files that change a live table bound their lock wait and add constraints and indexes without a blocking scan |
| [`deferred_drift`](src/py_ci_shared/deferred_drift.py) | gate | 1.12.0 | `assert_deferred_lists_not_grown` | Deferred-debt lists in a meta-test directory may not grow, and a list that shrank must say so |
| [`deferred_entries`](src/py_ci_shared/deferred_entries.py) | library | 1.23.3 |  | Counts the entries of each deferred-debt collection in a meta-test directory, the input of deferred_drift |
| [`definition_after_entry_guard`](src/py_ci_shared/definition_after_entry_guard.py) | gate | 1.23.8 | `assert_definition_after_entry_guard` | A top-level def or class that follows the script's if __name__ == '__main__' entry guard |
| [`deletion_gates`](src/py_ci_shared/deletion_gates.py) | library | 1.4.0 |  | Assert that something an audit deliberately REMOVED has not come back |
| [`deprecated_docstring_without_warn`](src/py_ci_shared/deprecated_docstring_without_warn.py) | gate | 1.23.17 | `assert_deprecated_docstrings_warn` | A public function whose docstring says it is deprecated must call warnings.warn or carry a deprecated decorator |
| [`destructive_tests_throwaway_only`](src/py_ci_shared/destructive_tests_throwaway_only.py) | gate | 1.21.1 | `assert_destructive_tests_are_throwaway_only` | A test that writes SQL must reach only a throwaway server and be run by an embedded_postgres hook |
| [`discarded_model_copy`](src/py_ci_shared/discarded_model_copy.py) | gate | 1.17.0 | `assert_no_discarded_model_copy` | A config rebuilt with ``model_copy(update=...)`` into a local must reach something, or the override is lost |
| [`disposition_test_references`](src/py_ci_shared/disposition_test_references.py) | gate | 1.17.0 | `assert_disposition_tests_exist` | A test an audit disposition names must exist |
| [`doc_identifier_parity`](src/py_ci_shared/doc_identifier_parity.py) | gate | 1.17.0 | `assert_doc_identifiers_exist` | A flag or identifier a document names in backticks must exist somewhere in the code |
| [`docs_inventory_parity`](src/py_ci_shared/docs_inventory_parity.py) | gate | 1.3.6 | `assert_no_inventory_drift` | A documented inventory is computed from the thing it documents |
| [`drifted_duplicate_functions`](src/py_ci_shared/drifted_duplicate_functions.py) | gate | 1.4.0 | `assert_no_drifted_duplicate_functions` | Copies of one function that have drifted apart |
| [`drifted_duplicate_literals`](src/py_ci_shared/drifted_duplicate_literals.py) | gate | 1.21.0 | `assert_no_drifted_duplicate_literals` | One set of numbers written out in several modules: the literal analogue of drifted_duplicate_functions |
| [`dup_baseline_percent_key`](src/py_ci_shared/dup_baseline_percent_key.py) | gate | 1.22.8 | `assert_no_percent_only_duplicate_entries` | A duplicate-body baseline lists one pair twice because only its similarity percentage moved (opt-in ratchet) |
| [`duplicate_test_body`](src/py_ci_shared/duplicate_test_body.py) | gate | 1.23.8 | `assert_no_duplicate_test_bodies` | Two test functions in one file with identical bodies, decorators and signature |
| [`eager_log_format`](src/py_ci_shared/eager_log_format.py) | gate | 1.23.32 | `assert_no_eager_log_format` | A logger.debug or logger.info call formats its message before the level is checked |
| [`edge_function_hygiene`](src/py_ci_shared/edge_function_hygiene.py) | gate | 1.3.6 | `assert_edge_functions_are_sound` | A serverless edge function is not a hole in the product's own back end |
| [`effect_assertion_parity`](src/py_ci_shared/effect_assertion_parity.py) | gate | 1.4.0 | `assert_effects_are_asserted` (+1) | A side effect the code performs must be one some test actually inspects |
| [`embedded_postgres`](src/py_ci_shared/embedded_postgres.py) | cli | 1.17.0 | `main` | Run a command against a throwaway local Postgres, and find the main checkout's ``.env`` from a worktree |
| [`emitted_vocabulary_literals`](src/py_ci_shared/emitted_vocabulary_literals.py) | gate | 1.22.7 | `assert_emitted_vocabulary_literals` | Every value a backend can put in a closed-vocabulary field is in the vocabulary it publishes, and every published member is something the code can emit |
| [`entry_points_read_argv`](src/py_ci_shared/entry_points_read_argv.py) | gate | 1.23.28 | `assert_entry_points_read_argv` | A command that takes an ``argv`` parameter and is started without one reads ``sys.argv``, so its options work in a shell too |
| [`entry_points_resolvable`](src/py_ci_shared/entry_points_resolvable.py) | gate | 1.3.1 | `assert_all_entry_points_resolvable` | Every ``[project.scripts]``/``[project.entry-points.*]`` entry in pyproject.toml actually resolves (module imports, attribute exists) |
| [`env_example_round_trip`](src/py_ci_shared/env_example_round_trip.py) | gate | 1.17.0 | `assert_env_example_loads` | Every value a `.env.example` documents can actually be loaded by the settings class |
| [`env_flag_parsing`](src/py_ci_shared/env_flag_parsing.py) | gate | 1.17.0 | `assert_env_flags_use_one_parser` (+1) | Switches and numbers from the environment, each read by hand with its own idea of what a typo means |
| [`env_write_restore`](src/py_ci_shared/env_write_restore.py) | gate | 1.22.3 | `assert_env_write_restore` | A test restores every os.environ write it makes |
| [`epsilon_padded_denominators`](src/py_ci_shared/epsilon_padded_denominators.py) | gate | 1.4.0 | `assert_no_epsilon_padded_power_denominators` | An additive epsilon must not guard a denominator whose magnitude falls off geometrically |
| [`estimator_invariants`](src/py_ci_shared/estimator_invariants.py) | gate | 1.23.8 | `assert_column_order_invariant` (+2) | Column-order, n_jobs and frame-type invariance assertions for estimators |
| [`estimator_mixin_order`](src/py_ci_shared/estimator_mixin_order.py) | gate | 1.23.17 | `assert_estimator_mixin_order` | An sklearn mixin listed after BaseEstimator in a class statement silently breaks is_classifier/is_regressor |
| [`exact_container_type`](src/py_ci_shared/exact_container_type.py) | gate | 1.23.31 | `assert_exact_container_type` | ``type(x)`` compared with ``list``, ``tuple``, ``dict``, ``set`` is false for a subclass |
| [`external_fact_tables`](src/py_ci_shared/external_fact_tables.py) | gate | 1.20.0 | `assert_external_fact_tables_current` | Declared vendor fact tables (prices, limits) cite a source URL and a check date younger than their limit |
| [`fail_message_quality`](src/py_ci_shared/fail_message_quality.py) | gate | 1.12.0 | `assert_fail_messages_actionable` | Every ``pytest.fail`` message in a meta-test directory tells the reviewer what to do |
| [`fail_open_handlers`](src/py_ci_shared/fail_open_handlers.py) | gate | 1.17.0 | `assert_no_new_fail_open_handlers` | Fail-open exception handlers in gate code |
| [`fit_at_test_module_import`](src/py_ci_shared/fit_at_test_module_import.py) | gate | 1.23.17 | `assert_no_fit_at_test_module_import` | A test module must not call .fit, .fit_transform or .fit_predict at import time (module level, class body, decorators, defaults) |
| [`flutter_gates_adopted`](src/py_ci_shared/flutter_gates_adopted.py) | gate | 1.23.28 | `assert_flutter_gates_are_run_or_declined` | A Flutter repository runs every gate of this package that fits it, or says why not |
| [`flutter_project_files`](src/py_ci_shared/flutter_project_files.py) | gate | 1.23.28 | `assert_flutter_project_files` | No unused development dependency, and no colour, orientation or description left over from the template of flutter create |
| [`format_warn`](src/py_ci_shared/format_warn.py) | cli | 1.0.0 | `main` | Warn-only formatting / lint check for the pre-commit hook |
| [`free_text_in_get_route`](src/py_ci_shared/free_text_in_get_route.py) | gate | 1.22.4 | `assert_free_text_in_get_route` | A GET route must not take free text in its path or query string; text a clinician or customer typed belongs in a POST body |
| [`function_complexity`](src/py_ci_shared/function_complexity.py) | gate | 1.18.0 | `assert_complexity_does_not_grow` | Shared ratchet over McCabe complexity (limit 25), the original function_complexity API over complexity_ratchet: no new over-complex function, no baselined one getting worse |
| [`function_length`](src/py_ci_shared/function_length.py) | gate | 1.17.0 | `assert_functions_do_not_grow` | No NEW long function, and the long ones already there may not grow |
| [`gate_config_honesty`](src/py_ci_shared/gate_config_honesty.py) | gate | 1.17.0 | `assert_gates_honest` | A gate runs its tool the way the project configured it, and a "blocking" gate can block |
| [`gate_integrity`](src/py_ci_shared/gate_integrity.py) | gate | 1.3.6 | `assert_narrowings_declared` (+2) | A gate that is DECLARED blocking must actually be able to block |
| [`gate_population_canary`](src/py_ci_shared/gate_population_canary.py) | gate | 1.17.0 | `assert_every_gate_declares_its_population` (+2) | A pattern-matching gate must prove it still looks at something, and still matches it |
| [`gate_rules`](src/py_ci_shared/gate_rules.py) | gate | 1.23.34 | `assert_gate_rules` | The gates that a repository writes itself keep the rules of this package; the pytest plugin runs it by itself |
| [`git_changed_lines`](src/py_ci_shared/git_changed_lines.py) | library | 1.4.0 |  | The line ranges a diff actually touched, per file |
| [`git_child_env`](src/py_ci_shared/git_child_env.py) | gate | 1.22.8 | `assert_no_new_unscrubbed_git_spawns` | A test that runs ``git`` in a child process must not inherit the caller's ``GIT_*`` variables (opt-in ratchet over test files) |
| [`git_dependency_pins`](src/py_ci_shared/git_dependency_pins.py) | gate | 1.3.0 | `assert_all_git_dependencies_pinned` (+2) | Every git-URL dependency in pyproject.toml is pinned to a full commit SHA, not floating on a branch/tag |
| [`global_write_via_reexport_alias`](src/py_ci_shared/global_write_via_reexport_alias.py) | gate | 1.23.17 | `assert_global_write_via_reexport_alias` | A write to a global through a re-exporting facade changes the facade's copy, not the global |
| [`gpu_timing_sync`](src/py_ci_shared/gpu_timing_sync.py) | gate | 1.3.6 | `assert_no_unsynchronized_gpu_timings` | A wall-clock measurement taken around GPU work must synchronize the device before the timer stops |
| [`group_blind_split`](src/py_ci_shared/group_blind_split.py) | gate | 1.23.8 | `assert_group_blind_split` | Flags a function that receives groups but builds a KFold/ShuffleSplit/train_test_split without them |
| [`guard_population`](src/py_ci_shared/guard_population.py) | gate | 1.3.6 | `assert_guards_examine_something` | A guard script is actually looking at something |
| [`guard_without_fixture`](src/py_ci_shared/guard_without_fixture.py) | gate | 1.22.8 | `assert_every_guard_named_by_a_test` | A tool/check* guard that no test file names is never run against bad input (opt-in ratchet) |
| [`handler_misses_documented_error`](src/py_ci_shared/handler_misses_documented_error.py) | gate | 1.23.31 | `assert_handler_misses_documented_error` | A ``try`` with named handlers whose list lacks the documented exception of a call inside |
| [`hardcoded_seed_in_library`](src/py_ci_shared/hardcoded_seed_in_library.py) | gate | 1.22.3 | `assert_hardcoded_seed_in_library` | A function with its own seed parameter that seeds a callee with an int literal, so the caller's seed never arrives |
| [`hardcoded_token_ceilings`](src/py_ci_shared/hardcoded_token_ceilings.py) | gate | 1.17.0 | `assert_no_hardcoded_token_ceilings` | LLM output ceilings written as a number someone chose by eye |
| [`hash_fed_by_array_copy`](src/py_ci_shared/hash_fed_by_array_copy.py) | gate | 1.4.0 | `assert_no_hash_fed_by_array_copy` | An array must not be copied just to be hashed |
| [`hash_key_determinism`](src/py_ci_shared/hash_key_determinism.py) | gate | 1.17.0 | `assert_hash_keys_are_deterministic` | JSON serialised for a hash, a cache key or a dedup comparison without sorting its keys |
| [`hook_attestation`](src/py_ci_shared/hook_attestation.py) | gate | 1.20.0 | `assert_hook_attestation` | A commit-msg trailer proving the pre-commit hooks ran, and a check of a pushed range for commits without it |
| [`hook_hygiene`](src/py_ci_shared/hook_hygiene.py) | gate | 1.3.6 | `assert_hooks_are_honest` | A git hook fails loudly, stages nothing of its own, and runs what CI runs |
| [`hook_script_runs`](src/py_ci_shared/hook_script_runs.py) | gate | 1.23.28 | `assert_release_covers_push` | What a push checks, the release checks too, and nothing twice: read from what the scripts start, not from their text |
| [`hook_setup_consistency`](src/py_ci_shared/hook_setup_consistency.py) | gate | 1.23.31 | `assert_hook_setup_consistency` | The hook setup, the tools the hooks start and ``MANIFEST.in`` agree with what they describe |
| [`hooks_check_what_is_pushed`](src/py_ci_shared/hooks_check_what_is_pushed.py) | gate | 1.23.28 | `assert_hooks_check_what_is_pushed` | A git hook checks the commit that leaves the machine, all of it, and a release cannot be waved through |
| [`id_keyed_cache_validates_identity`](src/py_ci_shared/id_keyed_cache_validates_identity.py) | gate | 1.22.3 | `assert_id_keyed_cache_validates_identity` | A module-level cache keyed by id(obj) keeps a weakref to obj or re-checks identity on lookup |
| [`identity_comparisons`](src/py_ci_shared/identity_comparisons.py) | gate | 1.17.0 | `assert_no_identity_comparisons` | A string constant is compared by value, not by identity |
| [`ignore_ratchet`](src/py_ci_shared/ignore_ratchet.py) | gate | 1.17.0 | `assert_ignore_list_only_shrinks` | The codes a blocking lint gate IGNORES may only shrink |
| [`import_cycles`](src/py_ci_shared/import_cycles.py) | gate | 1.17.0 | `assert_no_import_cycles` | Module-level import cycles, and the cycles that only load when one particular side is imported first |
| [`import_layering`](src/py_ci_shared/import_layering.py) | gate | 1.3.6 | `assert_layering` | Declared architectural layers are not violated by an import |
| [`import_side_effects`](src/py_ci_shared/import_side_effects.py) | gate | 1.13.0 | `assert_no_new_import_time_env_mutations` (+1) | Importing a module has no side effects |
| [`import_time_global_side_effects`](src/py_ci_shared/import_time_global_side_effects.py) | gate | 1.22.13 | `assert_import_time_global_side_effects` | Module-level statements that change process-global state on import (logging.disable, root-logger surgery, blanket warnings filters, sys.stdout assignment, chdir, setlocale, signal) (opt-in) |
| [`index_coverage`](src/py_ci_shared/index_coverage.py) | library | 1.4.0 |  | Is an expected index already served by a live one under a different name? |
| [`inert_patch_targets`](src/py_ci_shared/inert_patch_targets.py) | library | 1.4.0 |  | Find test fixtures that RESET a module attribute the module does not have |
| [`install_safe_hook`](src/py_ci_shared/install_safe_hook.py) | cli | 1.1.0 | `main` | Point the generated git hook(s) at ``safe_precommit`` instead of raw ``pre_commit``, so a plain ``git commit``, ``git merge`` or ``git push`` survives another session's changes |
| [`instance_clear_leaves_module_cache`](src/py_ci_shared/instance_clear_leaves_module_cache.py) | gate | 1.23.10 | `assert_instance_clear_leaves_module_cache` | A clear/reset/release method touches only self state while sibling methods use a module-level cache container |
| [`ktc_sweep_tolerances`](src/py_ci_shared/ktc_sweep_tolerances.py) | gate | 1.23.17 | `assert_ktc_sweep_tolerances` | A kernel-tuning equivalence sweep must not carry a tolerance far looser than its own claim |
| [`kwarg_forwarding`](src/py_ci_shared/kwarg_forwarding.py) | library | 1.17.0 |  | Optional arguments a wrapper, a caller or a same-class delegate drops on the way to the function it reaches |
| [`latched_availability_flags`](src/py_ci_shared/latched_availability_flags.py) | gate | 1.4.0 | `assert_no_latched_availability_flags` | A broad ``except`` must not cache a process-lifetime "unavailable" verdict |
| [`launch_dtype_audit`](src/py_ci_shared/launch_dtype_audit.py) | gate | 1.23.10 | `assert_launch_dtypes` | Every array bound to a CUDA kernel pointer has that pointer's element type, templated kernels included; checked at launch with no GPU needed |
| [`lf_file_writes`](src/py_ci_shared/lf_file_writes.py) | gate | 1.17.0 | `assert_no_crlf_writes` | Text-mode writes that put CRLF into a file that must stay LF |
| [`llm_call_archive_gate`](src/py_ci_shared/llm_call_archive_gate.py) | gate | 1.5.0 | `assert_every_llm_call_is_archived` | Every paid LLM call goes through the place that keeps its raw answer |
| [`llm_output_caps`](src/py_ci_shared/llm_output_caps.py) | gate | 1.22.6 | `assert_no_new_output_caps` (+2) | No LLM call carries a numeric output or reasoning cap someone chose: a ratchet that fails by name, opt-in per repo |
| [`loc_budget`](src/py_ci_shared/loc_budget.py) | gate | 1.3.0 | `assert_no_new_oversized_file` | Shared harness for the "no file over N LOC" meta-test pattern |
| [`local_copy_report`](src/py_ci_shared/local_copy_report.py) | gate | 1.17.0 | `assert_local_copies_do_not_grow` | Local meta-tests that duplicate a central gate |
| [`lock_held_across_io`](src/py_ci_shared/lock_held_across_io.py) | gate | 1.22.12 | `assert_no_lock_held_across_io` | A blocking call (connect, HTTP, subprocess, sleep, file write) made while a lock is held |
| [`loop_invariant_cast`](src/py_ci_shared/loop_invariant_cast.py) | gate | 1.22.5 | `assert_loop_invariant_cast` | Flags a cast/copy call inside a loop whose argument never changes across the function; opt-in heavy=True also flags argsort/sort/unique/quantile/median/bincount/... on loop-invariant operands |
| [`machine_specific_paths`](src/py_ci_shared/machine_specific_paths.py) | gate | 1.17.0 | `assert_no_machine_specific_paths` | Paths and connection strings that only exist on the machine that wrote them |
| [`marker_runner_coverage`](src/py_ci_shared/marker_runner_coverage.py) | gate | 1.17.0 | `assert_every_marked_test_is_selected` | A test carrying a marker must be SELECTED by some runner, or it never runs |
| [`measured_choices`](src/py_ci_shared/measured_choices.py) | gate | 1.23.32 | `assert_choices_carry_their_measurement` | A switch or threshold fixed by one measurement names its day, its command and what calls for a new one, and turns red when it is old |
| [`meta_memory_budget`](src/py_ci_shared/meta_memory_budget.py) | library | 1.23.32 |  | Budgets of memory and of files parsed outside the shared pass, as fixtures: the meta-test that needs more fails and is named |
| [`meta_private_imports`](src/py_ci_shared/meta_private_imports.py) | gate | 1.13.0 | `assert_no_private_meta_imports` | A meta-test does not import a private name of the package it polices, unless a permitted entry says why |
| [`meta_tests_parse_once`](src/py_ci_shared/meta_tests_parse_once.py) | gate | 1.23.32 | `assert_meta_tests_parse_once` | Meta-tests read the corpus through a shared pass, never by parsing it themselves |
| [`missing_input_stops`](src/py_ci_shared/missing_input_stops.py) | gate | 1.23.32 | `assert_missing_inputs_stop` | A file that is missing or cannot be opened stops the program, and is not read as one without rows |
| [`ml_api_contracts`](src/py_ci_shared/ml_api_contracts.py) | gate | 1.23.8 | `assert_ml_api_contracts` | Three regression guards for ML API contract slips: best_iteration used as a tree count, argmax compared to raw labels, an estimator rewriting its own init parameter |
| [`module_cache_thread_safety`](src/py_ci_shared/module_cache_thread_safety.py) | gate | 1.17.0 | `assert_thread_safe_module_caches` | Module-level caches mutated with no lock, and lazy ``from X import`` inside joblib-dispatched workers |
| [`module_dict_locking`](src/py_ci_shared/module_dict_locking.py) | gate | 1.23.32 | `assert_module_dict_locking` | A module-level dict mutated without a lock, in its own module or from another one |
| [`module_level_logging_disable`](src/py_ci_shared/module_level_logging_disable.py) | gate | 1.23.32 | `assert_no_module_level_logging_disable` | A test module calls logging.disable at import time and never restores it |
| [`module_reload_safety`](src/py_ci_shared/module_reload_safety.py) | gate | 1.7.0 | `assert_no_reloads_in_code` (+1) | No module is reloaded or dropped from ``sys.modules`` without a restore in the same scope |
| [`module_state_test_reset`](src/py_ci_shared/module_state_test_reset.py) | gate | 1.22.0 | `assert_module_state_test_reset` | Module-level mutable state that production code writes and no test ever resets or replaces |
| [`mutation_rerun`](src/py_ci_shared/mutation_rerun.py) | cli | 1.23.10 | `main` | Command line drivers for per-module mutation testing: re-run survivor lines against a notes file, or sweep a whole module with a checkpoint |
| [`mutation_teeth`](src/py_ci_shared/mutation_teeth.py) | gate | 1.4.0 | `assert_no_new_surviving_mutant` (+1) | A test that claims to pin a defect must be able to FAIL |
| [`mypy_gate`](src/py_ci_shared/mypy_gate.py) | cli | 1.3.6 | `main` | Run mypy as a gate that requires COMPLETION, not merely a zero exit code |
| [`naive_utcnow`](src/py_ci_shared/naive_utcnow.py) | gate | 1.4.1 | `assert_no_naive_utcnow` | No production module builds a timestamp with `datetime.utcnow()` |
| [`nan_admitted_by_reject_guard`](src/py_ci_shared/nan_admitted_by_reject_guard.py) | gate | 1.23.10 | `assert_nan_admitted_by_reject_guard` | A reject guard written as an ordered comparison (if loss >= worst: continue) admits NaN, which fails every comparison |
| [`nested_numba_parallel_guard`](src/py_ci_shared/nested_numba_parallel_guard.py) | gate | 1.23.10 | `assert_nested_numba_parallel_guard` | A parallel=True / prange numba kernel reachable from a thread pool runs under one process-wide guard |
| [`nginx_location_headers`](src/py_ci_shared/nginx_location_headers.py) | gate | 1.22.12 | `assert_nginx_location_headers` | An nginx block with its own add_header repeats every header its enclosing blocks set |
| [`nginx_served_files`](src/py_ci_shared/nginx_served_files.py) | gate | 1.23.28 | `assert_nginx_served_files` | An nginx location serves what its cache and log lines promise: no stale page, no year of cache without a hash, no silent address |
| [`njit_fastmath_nan`](src/py_ci_shared/njit_fastmath_nan.py) | gate | 1.23.8 | `assert_njit_fastmath_nan` | Flags @njit(fastmath=True) kernels whose body produces or tests NaN/inf |
| [`njit_twin_parity`](src/py_ci_shared/njit_twin_parity.py) | gate | 1.23.10 | `assert_njit_twin_parity` | A numba kernel and its py_func (or a hand-written fallback) return bit-identical results on seeded inputs, output buffers included |
| [`njit_twin_untested`](src/py_ci_shared/njit_twin_untested.py) | gate | 1.23.10 | `assert_njit_twin_untested` | A numba kernel with a pure-Python twin (flag fallback, twin name, redefinition, parity marker) that no test runs against the same input |
| [`njit_unsupported_calls`](src/py_ci_shared/njit_unsupported_calls.py) | gate | 1.23.8 | `assert_njit_unsupported_calls` | Flags calls inside compiled numba or torch.jit.script bodies that raise TypingError on another build (typing.cast, np.median, logging, warnings.warn) |
| [`no_source_text_tests`](src/py_ci_shared/no_source_text_tests.py) | gate | 1.22.12 | `assert_no_source_text_tests` | A test that asserts on the text of a SQL statement (a WHERE or SELECT probe) instead of the rows it returns |
| [`no_xfail_to_defer`](src/py_ci_shared/no_xfail_to_defer.py) | gate | 1.17.0 | `assert_no_xfail_to_defer` | An xfail or skip may mark a limit outside the repository, never park a bug inside it |
| [`non_finite_float_parse`](src/py_ci_shared/non_finite_float_parse.py) | gate | 1.23.31 | `assert_non_finite_float_parse` | ``float()`` of outside text in a ``try`` for ``ValueError``, which nan and inf do not raise |
| [`nondiscriminating_shapes`](src/py_ci_shared/nondiscriminating_shapes.py) | library | 1.17.0 |  | Assertion shapes that pass whether or not the property under test holds |
| [`numba_config_env_mutation`](src/py_ci_shared/numba_config_env_mutation.py) | gate | 1.23.32 | `assert_no_numba_config_env_mutation` | A test sets NUMBA_DISABLE_CUDA or NUMBA_DISABLE_JIT in its own process, which numba caches for good |
| [`numba_cuda_kernels`](src/py_ci_shared/numba_cuda_kernels.py) | gate | 1.23.17 | `assert_numba_cuda_kernels` | Kernels written in Python with numba.cuda are checked for the four mistakes that corrupt results silently, which C++-string CUDA gates cannot see |
| [`numba_seed_range`](src/py_ci_shared/numba_seed_range.py) | gate | 1.17.0 | `assert_numba_seeds_fit_int64` | A full-64-bit seed handed to numba, which types seeds as int64 and rejects half of them |
| [`numeric_edge_matrix`](src/py_ci_shared/numeric_edge_matrix.py) | gate | 1.23.8 | `assert_edge_contract` (+1) | Adversarial-input matrix (empty, one row, constant, all-NaN, inf, ties, float32 extreme) for metrics and kernels |
| [`offline_suite_without_credentials`](src/py_ci_shared/offline_suite_without_credentials.py) | library | 1.21.0 |  | Opt-in pytest plugin: tests not marked ``real_database`` run with credential env vars and ``.env`` loading blanked, and a failure names the variable read |
| [`oof_buffer_zero_init`](src/py_ci_shared/oof_buffer_zero_init.py) | gate | 1.23.8 | `assert_oof_buffer_zero_init` | Flags an OOF buffer initialised with zeros/empty and filled per fold from a splitter that may not validate every row |
| [`option_effects`](src/py_ci_shared/option_effects.py) | gate | 1.23.31 | `assert_option_effects` | Every optional parameter of a listed function changes the answer, raises or is warned about |
| [`optional_collaborator_wired`](src/py_ci_shared/optional_collaborator_wired.py) | gate | 1.23.8 | `assert_optional_collaborator_wired` | A *_memo/*_cache/*_fn parameter with a None default that no production call site ever passes |
| [`optional_imports_guarded`](src/py_ci_shared/optional_imports_guarded.py) | gate | 1.22.3 | `assert_optional_imports_guarded` | A module-level import of a package that is only an optional extra must sit in try/except ImportError, TYPE_CHECKING or a function |
| [`optional_truthiness`](src/py_ci_shared/optional_truthiness.py) | gate | 1.4.0 | `assert_optionals_test_for_none` | An optional parameter tested for truth rather than for absence |
| [`order_losing_filters`](src/py_ci_shared/order_losing_filters.py) | gate | 1.17.0 | `assert_no_order_losing_filters` | Row selections that silently lose the order of the index they were asked for (an index-built mask whose positional twin returns index order) |
| [`ordinal_rank_scatter`](src/py_ci_shared/ordinal_rank_scatter.py) | gate | 1.23.8 | `assert_ordinal_rank_scatter` | Flags ranks[argsort(x)] = arange(n) scatter ranks (ties split by input order, NaN ranked highest) |
| [`package_doctests`](src/py_ci_shared/package_doctests.py) | gate | 1.12.0 | `assert_package_doctests_pass` | The doctests a package ships actually run, and there are some to run |
| [`pandas_frame_copy_default`](src/py_ci_shared/pandas_frame_copy_default.py) | gate | 1.23.17 | `assert_pandas_frame_copy_default` | ``pd.DataFrame`` built over existing arrays without ``copy=False`` copies them (pandas 3 default) |
| [`patch_target_read_at_call`](src/py_ci_shared/patch_target_read_at_call.py) | gate | 1.22.9 | `assert_patch_target_read_at_call` | A monkeypatch of a module-level name that the module only re-exports is inert: the code under test reads its own binding |
| [`payload_reader_parity`](src/py_ci_shared/payload_reader_parity.py) | gate | 1.23.28 | `assert_payload_is_read` | Everything a document is given stands in it, and everything it asks for is given |
| [`persisted_negative_probe`](src/py_ci_shared/persisted_negative_probe.py) | gate | 1.22.3 | `assert_persisted_negative_probe` | A failed hardware probe must not persist a negative verdict (no-gpu) that outlives the process |
| [`phantom_code_references`](src/py_ci_shared/phantom_code_references.py) | gate | 1.3.6 | `assert_no_phantom_code_references` (+2) | A comment that names a test file, a class or a function must name one that exists |
| [`phantom_markdown_links`](src/py_ci_shared/phantom_markdown_links.py) | gate | 1.3.1 | `assert_no_phantom_markdown_links` | Every markdown-link target in a repo's .md files resolves to a real file |
| [`pickle_state_completeness`](src/py_ci_shared/pickle_state_completeness.py) | gate | 1.17.0 | `assert_no_pickle_state_gaps` (+1) | Runtime caches and live handles that a pickle round trip (joblib fan-out, a saved model) cannot carry |
| [`pinned_tool_versions`](src/py_ci_shared/pinned_tool_versions.py) | cli | 1.4.1 | `main` | Fail when a repo's ruff pin, or the ruff its interpreter runs, differs from the shared version |
| [`plotly_annotation_loop`](src/py_ci_shared/plotly_annotation_loop.py) | gate | 1.17.0 | `assert_no_plotly_annotation_loops` | Plotly ``fig.add_annotation`` or ``add_shape`` called once per item in a loop, which is quadratic in the number of items |
| [`polars_null_equality`](src/py_ci_shared/polars_null_equality.py) | gate | 1.17.0 | `assert_polars_null_equality` | Advisory: polars comparisons whose null handling silently changes the answer |
| [`possibly_unbound_local`](src/py_ci_shared/possibly_unbound_local.py) | gate | 1.23.10 | `assert_possibly_unbound_local` | A local bound only on some paths (one if/try/match arm) and read after the construct raises UnboundLocalError on the other path |
| [`predicate_reads_every_collection`](src/py_ci_shared/predicate_reads_every_collection.py) | gate | 1.23.28 | `assert_predicates_read_every_collection` | An expression that asks whether an object is empty names every collection field of its class |
| [`predictable_tmp_path`](src/py_ci_shared/predictable_tmp_path.py) | gate | 1.22.13 | `assert_predictable_tmp_path` | A path built under gettempdir() with no per-user component (audit X-12): a predictable lock or cache name another local user can pre-create |
| [`printed_advice`](src/py_ci_shared/printed_advice.py) | gate | 1.17.0 | `assert_printed_advice_registered` | Log and error messages that tell the reader to do something: each needs a test that follows the advice and sees the promised effect |
| [`private_imports`](src/py_ci_shared/private_imports.py) | gate | 1.8.0 | `assert_no_private_cross_package_imports` | Production code does not import another package's underscore-prefixed module |
| [`process_metadata_comments`](src/py_ci_shared/process_metadata_comments.py) | gate | 1.23.28 | `assert_process_metadata_comments` | Comments and message descriptions carry no review dates, no numbers of audit findings and no note of who reported what |
| [`prompt_field_parity`](src/py_ci_shared/prompt_field_parity.py) | library | 1.5.0 |  | A field a prompt or schema asks the model for is read by something, and stored |
| [`prose_numeric_claims`](src/py_ci_shared/prose_numeric_claims.py) | gate | 1.3.6 | `assert_numeric_claims_match` | A counted fact stated in prose is computed from the repo, not typed by hand |
| [`protocol_attributes`](src/py_ci_shared/protocol_attributes.py) | gate | 1.21.0 | `assert_satisfies_protocol` | Run-time check that an object carries every callable attribute of a protocol (``refresh``, ``cache_clear``) a caller reads with a fallback |
| [`provenance_default_is_empty`](src/py_ci_shared/provenance_default_is_empty.py) | gate | 1.23.32 | `assert_provenance_defaults_are_empty` | A field that says where a number comes from never gets a fact through a default |
| [`psycopg2_param_arity`](src/py_ci_shared/psycopg2_param_arity.py) | gate | 1.22.0 | `assert_psycopg2_param_arity` | A psycopg2 call whose statement has N placeholders but whose literal parameter tuple or dict has a different count |
| [`pydantic_field_bounds`](src/py_ci_shared/pydantic_field_bounds.py) | gate | 1.12.0 | `assert_field_bounds_enforced` | A pydantic field's declared bound or ``Literal`` set actually rejects a value outside it |
| [`pytest_addopts_path_runs`](src/py_ci_shared/pytest_addopts_path_runs.py) | gate | 1.17.0 | `assert_path_runs_select_tests` | A hook or CI step that names test paths, and runs none of them because ``addopts`` still deselects them |
| [`pytest_defaults_declared`](src/py_ci_shared/pytest_defaults_declared.py) | gate | 1.23.17 | `assert_pytest_defaults_declared` | A consumer pytest addopts must carry the mandatory flags, so a bare pytest run gets them too |
| [`pytest_known_gap`](src/py_ci_shared/pytest_known_gap.py) | library | 1.22.3 |  | ``known_gap(reason, gap_closed)`` records an open external limit as an expected failure that turns red the day the measurement shows it closed |
| [`pytest_markers`](src/py_ci_shared/pytest_markers.py) | gate | 1.7.0 | `assert_markers_registered` | Every pytest marker a test suite uses is registered |
| [`pytest_run`](src/py_ci_shared/pytest_run.py) | cli | 1.23.8 | `main` | Runs pytest with the mandatory developer flags (unbuffered, -s, --durations=200, no coverage) and writes the whole output to a file |
| [`python_gates_adopted`](src/py_ci_shared/python_gates_adopted.py) | gate | 1.23.32 | `assert_python_gates_are_run_or_declined` (+1) | A Python repository runs every module of this package, or says why not; a new module fails until somebody decides about it |
| [`randomly_seed_guard`](src/py_ci_shared/randomly_seed_guard.py) | library | 1.17.0 |  | Runtime helper: bounds pytest-randomly's per-test seed to 32 bits before third-party reseeders see it |
| [`raw_write_row_count`](src/py_ci_shared/raw_write_row_count.py) | gate | 1.23.10 | `assert_raw_write_row_count` | Raw UPDATE or DELETE statements that run without a row-count check (report only; a shrink-only baseline) |
| [`readme_env_var_parity`](src/py_ci_shared/readme_env_var_parity.py) | gate | 1.3.0 | `assert_readme_documents_every_env_var` (+1) | Every environment variable production code reads via ``os.environ.get(...)``/``os.getenv(...)``/``os.environ[...]`` is documented in the project's |
| [`record_importer_invariants`](src/py_ci_shared/record_importer_invariants.py) | gate | 1.23.28 | `assert_importer_accounts_for_everything` | An importer of records from another system accounts for every entry it is given |
| [`recorded_files_manifest`](src/py_ci_shared/recorded_files_manifest.py) | gate | 1.23.28 | `assert_recorded_files_are_current` | A recorded file says where it came from, and is recorded again when its source has changed |
| [`reiterated_iterable_params`](src/py_ci_shared/reiterated_iterable_params.py) | gate | 1.17.0 | `assert_no_reiterated_iterable_params` | A parameter typed ``Iterable`` (or ``Iterator``/``Generator``) consumed more than once |
| [`rendered_text`](src/py_ci_shared/rendered_text.py) | gate | 1.23.28 | `assert_rendered_text_is_readable` | A rendered document holds nothing that only a program or a reader of another language understands |
| [`repo_hygiene`](src/py_ci_shared/repo_hygiene.py) | gate | 1.3.6 | `assert_repo_hygiene` | The repository tracks nothing it generates, and carries the files its gates need |
| [`required_call_kwargs`](src/py_ci_shared/required_call_kwargs.py) | gate | 1.23.17 | `assert_required_call_kwargs` | A configured call (asyncpg.create_pool, asyncpg.connect by default) must pass one of its configured keywords |
| [`required_check_contexts`](src/py_ci_shared/required_check_contexts.py) | cli | 1.20.0 | `main` | Consumer branch protection requires only check contexts their recent commits produce; unreadable protection is reported loudly |
| [`required_variables_are_called_required`](src/py_ci_shared/required_variables_are_called_required.py) | gate | 1.23.28 | `assert_required_variables_are_called_required` | No example, platform file or README calls a variable optional without which the start script of the container stops |
| [`resource_leak_checks`](src/py_ci_shared/resource_leak_checks.py) | library | 1.20.0 |  | Standard-stream, working-directory, sys.path and warning-filter leak checks that resource_leak_guard runs per test |
| [`resource_leak_guard`](src/py_ci_shared/resource_leak_guard.py) | library | 1.17.0 |  | Opt-in pytest plugin: a test that leaks a child process, a thread, a socket, ``logging.disable`` or an env var errors at teardown |
| [`resource_release_paths`](src/py_ci_shared/resource_release_paths.py) | gate | 1.4.0 | `assert_released_on_every_path` | A resource a module OWNS is released on the failure path too |
| [`retried_write`](src/py_ci_shared/retried_write.py) | gate | 1.23.31 | `assert_retried_write` | A retry that sends a write again without saying why that is safe |
| [`rollback_then_continue`](src/py_ci_shared/rollback_then_continue.py) | gate | 1.17.0 | `assert_no_rollback_then_continue` | ``rollback()`` in a loop's ``except`` handler, then on to the next item as if only that item failed |
| [`route_literal_after_catchall`](src/py_ci_shared/route_literal_after_catchall.py) | gate | 1.23.17 | `assert_route_literal_after_catchall` | A literal route must not come after a same-shape parameter route that shadows it |
| [`runtime_registry_mutation`](src/py_ci_shared/runtime_registry_mutation.py) | gate | 1.17.0 | `assert_writes_have_replay` | Runtime writes to a module-level registry |
| [`russian_agreement`](src/py_ci_shared/russian_agreement.py) | gate | 1.23.28 | `assert_russian_agrees` | A Russian sentence agrees with itself: «один из ...» has the gender of its noun, and no words stand twice in a row |
| [`safe_precommit`](src/py_ci_shared/safe_precommit.py) | cli | 1.1.0 | `main` | Drop-in ``pre-commit`` replacement that survives concurrent-session stash-restore races |
| [`save_failure_markers`](src/py_ci_shared/save_failure_markers.py) | gate | 1.5.0 | `assert_markers_are_fatal` | Every save-failure marker a writer emits is one the success decision recognises |
| [`scan_without_floor`](src/py_ci_shared/scan_without_floor.py) | gate | 1.23.28 | `assert_scan_without_floor` | A test that walks a folder for offenders passes when the folder is gone: it needs a floor, and the folder has to exist |
| [`schema_snapshot_parity`](src/py_ci_shared/schema_snapshot_parity.py) | gate | 1.21.1 | `assert_schema_matches_snapshot` | A schema.sql that promises to provision a database from scratch provisions the columns, types and tables a committed production snapshot has |
| [`script_entry_points`](src/py_ci_shared/script_entry_points.py) | gate | 1.22.0 | `assert_script_entry_points` | Flat top-level scripts: an entry point imported by bare name registers itself in sys.modules, and no script puts the cwd on sys.path |
| [`script_portability`](src/py_ci_shared/script_portability.py) | gate | 1.23.28 | `assert_script_portability` | A tracked script has eol=lf in .gitattributes, and a shell script the mode 100755 in the index |
| [`secret_assertion_operands`](src/py_ci_shared/secret_assertion_operands.py) | gate | 1.21.0 | `assert_no_secret_assertion_operands` | An assert, assert message or ``self.assert*`` whose printed operand is an environment value or a DSN |
| [`secret_safe_test_output`](src/py_ci_shared/secret_safe_test_output.py) | library | 1.21.0 |  | Opt-in pytest plugin: credentials redacted from every report, ``os.environ`` restored after collection and ``.env`` fixtures, per-test env leaks by key |
| [`sensitive_reexports`](src/py_ci_shared/sensitive_reexports.py) | gate | 1.23.31 | `assert_sensitive_reexports` | Flags a sensitive library imported through a sibling module, where the gates that match qualified names cannot see it |
| [`sentinel_or_fallback`](src/py_ci_shared/sentinel_or_fallback.py) | gate | 1.17.0 | `assert_no_sentinel_or_fallback` | ``value or fallback`` on a setting whose falsy values are meaningful: ``max_tokens=0``, ``timeout=0``, ``seed=0`` |
| [`setup_env`](src/py_ci_shared/setup_env.py) | cli | 1.3.0 | `main` | Persist ``PY_CI_SHARED_DIR`` at the OS or user level so the shared ruff config resolves in a shell, in CI and in a GUI-launched editor |
| [`shared_mutable_placeholder`](src/py_ci_shared/shared_mutable_placeholder.py) | gate | 1.22.12 | `assert_no_shared_mutable_placeholders` | A mutable placeholder built once in an enclosing scope and returned by reference, so every caller shares it |
| [`sibling_floor_skew`](src/py_ci_shared/sibling_floor_skew.py) | gate | 1.20.0 | `assert_sibling_floor_skew` | A first-party sibling floor in ``pyproject.toml`` above the revision the CI workflows install |
| [`signal_zero_probe`](src/py_ci_shared/signal_zero_probe.py) | gate | 1.23.28 | `assert_signal_zero_probe` | ``os.kill(pid, 0)`` asks whether a process is alive on POSIX and sends a Ctrl+C on Windows |
| [`single_shot_timing_assertion`](src/py_ci_shared/single_shot_timing_assertion.py) | gate | 1.22.3 | `assert_single_shot_timing_assertion` | A test must not assert on a wall-clock ratio or ceiling derived from one measurement per side |
| [`skip_as_pass`](src/py_ci_shared/skip_as_pass.py) | gate | 1.22.8 | `assert_no_new_skip_as_pass` | A tool/scripts/.githooks script that prints SKIPPED and exits 0 reports a pass (opt-in ratchet) |
| [`source_text_ban`](src/py_ci_shared/source_text_ban.py) | library | 1.4.0 |  | Find tests that assert on a module's SOURCE TEXT instead of running it |
| [`source_text_claims`](src/py_ci_shared/source_text_claims.py) | gate | 1.11.0 | `assert_no_new_source_text_claims` | Tests that assert on SOURCE TEXT instead of running the code |
| [`spec_bound_doubles`](src/py_ci_shared/spec_bound_doubles.py) | gate | 1.4.0 | `assert_doubles_are_spec_bound` | A test double reaching duck-typed production code must be spec-bound |
| [`sql_function_privileges`](src/py_ci_shared/sql_function_privileges.py) | gate | 1.3.6 | `assert_definer_functions_are_locked_down` | A ``SECURITY DEFINER`` SQL function is not left executable by every logged-in user |
| [`sql_verifier_coverage`](src/py_ci_shared/sql_verifier_coverage.py) | gate | 1.12.0 | `assert_verifier_covers_statements` | Every SQL statement a package defines is on its SQL verifier's list, and the list names nothing that has gone |
| [`sql_verify`](src/py_ci_shared/sql_verify.py) | gate | 1.4.0 | `assert_fragment_matrix` | Execute every SQL statement a project ships against a real PostgreSQL server |
| [`sql_where_mixed_and_or`](src/py_ci_shared/sql_where_mixed_and_or.py) | gate | 1.23.17 | `assert_sql_where_mixed_and_or` | A WHERE clause must not mix AND and OR at one parenthesis level |
| [`sqlalchemy_text_binds`](src/py_ci_shared/sqlalchemy_text_binds.py) | gate | 1.8.0 | `assert_no_colon_cast_binds` | No SQLAlchemy ``text()`` bind parameter is followed directly by a ``::`` cast |
| [`stale_baseline_sweep`](src/py_ci_shared/stale_baseline_sweep.py) | cli | 1.23.10 | `main` | Read-only report of the stale baseline entries in each consumer checkout that a strict ratchet turns red on the next bump |
| [`stale_comment_age`](src/py_ci_shared/stale_comment_age.py) | gate | 1.3.6 | `assert_no_stale_todos` | A TODO or a commented-out call does not quietly become permanent |
| [`stale_source_citations`](src/py_ci_shared/stale_source_citations.py) | gate | 1.17.0 | `assert_no_stale_source_citations` | ``file.py:NNN`` citations that no longer point where they say |
| [`standard_stream_restore`](src/py_ci_shared/standard_stream_restore.py) | gate | 1.19.0 | `assert_standard_streams_restored_only_if_still_ours` | Code that swaps sys.stdout/sys.stderr restores them only while its own stream is still installed |
| [`state_before_work`](src/py_ci_shared/state_before_work.py) | gate | 1.23.8 | `assert_state_before_work` | A schedule stamp or progress counter is written immediately before the fallible work it gates |
| [`statement_columns_exist_in_ddl`](src/py_ci_shared/statement_columns_exist_in_ddl.py) | gate | 1.22.0 | `assert_statement_columns_exist_in_ddl` | SQL statements in code name only columns the project DDL files define |
| [`statement_compilation`](src/py_ci_shared/statement_compilation.py) | gate | 1.17.0 | `assert_no_mocked_statement_constructors` | A test that mocks the statement constructor never compiles the statement |
| [`statement_real_engine_coverage`](src/py_ci_shared/statement_real_engine_coverage.py) | gate | 1.22.0 | `assert_every_statement_has_an_engine_test` | Every SQL statement constant a package defines is exercised by a real-engine test, not only a fake cursor |
| [`stdlib_json_ban`](src/py_ci_shared/stdlib_json_ban.py) | gate | 1.17.0 | `assert_no_stdlib_json` | Opt-in: no module imports the standard-library ``json``; JSON goes through ``orjson`` (or a project shim over it) |
| [`stub_signature_guard`](src/py_ci_shared/stub_signature_guard.py) | library | 1.21.0 |  | Opt-in pytest plugin: ``monkeypatch.setattr`` refuses a stub that cannot accept every parameter of the callable it replaces |
| [`stub_signature_parity`](src/py_ci_shared/stub_signature_parity.py) | gate | 1.21.0 | `assert_stub_signature_parity` | A monkeypatched stub must accept every parameter of the callable it replaces |
| [`survivorship_scoring`](src/py_ci_shared/survivorship_scoring.py) | gate | 1.17.0 | `assert_no_survivorship_scoring` | A metric scored only on the rows where the prediction happened to be finite |
| [`swallowed_exceptions`](src/py_ci_shared/swallowed_exceptions.py) | gate | 1.17.0 | `assert_no_swallowed_exceptions` | Exception handlers that swallow a broad or I/O failure and carry on with the state the failure left behind |
| [`sync_and_push`](src/py_ci_shared/sync_and_push.py) | cli | 1.23.18 | `main` | Merge what other sessions pushed into the checked-out commit and push it, repeating while the remote moves; stops at a conflict or a failed hook |
| [`systemexit_in_library`](src/py_ci_shared/systemexit_in_library.py) | gate | 1.23.8 | `assert_no_systemexit_in_library` | ``sys.exit()`` or ``raise SystemExit`` inside a library function that background threads and importers can reach |
| [`table_pair_agreement`](src/py_ci_shared/table_pair_agreement.py) | gate | 1.23.32 | `assert_tables_agree` | Two declared tables that answer one question give one answer for every shared key, or a reason |
| [`target_leak_canary`](src/py_ci_shared/target_leak_canary.py) | gate | 1.23.8 | `assert_no_train_target_leak` (+1) | A feature builder that fits on the training rows must not return features that correlate with a pure-noise target on those same rows |
| [`teeth_sweep`](src/py_ci_shared/teeth_sweep.py) | cli | 1.4.0 | `main` | Does anything actually FAIL if an audit fix is undone? Mutate, run the suite, restore |
| [`test_partition_reachability`](src/py_ci_shared/test_partition_reachability.py) | gate | 1.3.6 | `assert_partitions_reachable` | Every declared test partition is actually selected by some runner |
| [`text_patterns`](src/py_ci_shared/text_patterns.py) | gate | 1.23.32 | `assert_counts_read_thousands` (+1) | A pattern reads a count with its thousands, and a list of short words is not found inside other real words |
| [`thread_lifecycle`](src/py_ci_shared/thread_lifecycle.py) | gate | 1.23.17 | `assert_thread_lifecycle` | A threading.Thread must be daemonised, joined, or owned by a context manager |
| [`timezone_honest`](src/py_ci_shared/timezone_honest.py) | gate | 1.4.1 | `assert_timezone_honest` | Non-test code states its time frame in the expression, and the scan cannot miss a directory |
| [`toml_compat`](src/py_ci_shared/toml_compat.py) | library | 1.23.10 |  | ``tomllib`` on the interpreters that have it, ``tomli`` (the same parser) on 3.9 and 3.10 that do not |
| [`tool_config_dead_entries`](src/py_ci_shared/tool_config_dead_entries.py) | gate | 1.23.17 | `assert_tool_config_dead_entries` | A pyproject ignore, omit or override must name something that exists |
| [`tool_config_env_vars_set_in_every_tool_job`](src/py_ci_shared/tool_config_env_vars_set_in_every_tool_job.py) | gate | 1.23.10 | `assert_tool_config_env_vars_set_in_every_tool_job` | A variable a tool config reads ($VAR in pyproject) is defined in every CI job that runs the tool |
| [`tool_versions`](src/py_ci_shared/tool_versions.py) | library | 1.4.1 |  | The linter versions every consuming repo runs, defined in one place |
| [`tracked_env_packages`](src/py_ci_shared/tracked_env_packages.py) | gate | 1.23.17 | `assert_tracked_env_packages` | A tracked Python file under an env, venv, build or dist directory is invisible to code_audit |
| [`tracked_secret_shapes`](src/py_ci_shared/tracked_secret_shapes.py) | gate | 1.21.1 | `assert_no_tracked_secret_shapes` | Tracked files holding a string of a secret shape the consumer configured |
| [`tracker_summary_parity`](src/py_ci_shared/tracker_summary_parity.py) | gate | 1.17.0 | `assert_tracker_summaries_agree` | A tracker's summary tables and headings agree with the rows they summarise |
| [`translation_contradictions`](src/py_ci_shared/translation_contradictions.py) | gate | 1.23.28 | `assert_translations_agree` | A translation says the same as its original: a comparison points the same way, and a term of the project keeps its word |
| [`truncating_discretisation`](src/py_ci_shared/truncating_discretisation.py) | gate | 1.23.8 | `assert_truncating_discretisation` | An ``astype(int)`` guarded only by a distinct-value count, which turns a fractional target into a handful of integer classes |
| [`uncalled_functions`](src/py_ci_shared/uncalled_functions.py) | gate | 1.4.0 | `assert_no_new_uncalled_function` | A function (with `constants=True` also a constant or a class) that production code never uses |
| [`unescaped_url_part`](src/py_ci_shared/unescaped_url_part.py) | gate | 1.23.31 | `assert_unescaped_url_part` | A name or a password spliced into a URL, a connection string or a ``glob`` pattern as it is |
| [`unexecuted_function_bodies`](src/py_ci_shared/unexecuted_function_bodies.py) | gate | 1.21.1 | `assert_unexecuted_function_bodies` | A function whose body never runs under the unit coverage run |
| [`unicode_line_split`](src/py_ci_shared/unicode_line_split.py) | gate | 1.23.31 | `assert_unicode_line_split` | Splitlines on JSON records or on source indexed by ast line numbers |
| [`unpruned_tree_walk`](src/py_ci_shared/unpruned_tree_walk.py) | gate | 1.23.17 | `assert_unpruned_tree_walk` | A function that walks a repository root must prune agent worktrees |
| [`unread_function_params`](src/py_ci_shared/unread_function_params.py) | gate | 1.22.3 | `assert_unread_function_params` | Named function parameters (sample_weight, random_state, seed, n_jobs, verbose, timeout, device) that the body never reads |
| [`unread_init_params`](src/py_ci_shared/unread_init_params.py) | gate | 1.17.0 | `assert_no_unread_init_params` | Constructor parameters nothing ever reads |
| [`unresolved_imports`](src/py_ci_shared/unresolved_imports.py) | gate | 1.4.0 | `assert_all_from_imports_resolve` | Every ``from X import Y`` must name something X actually defines |
| [`unresolved_module_attributes`](src/py_ci_shared/unresolved_module_attributes.py) | gate | 1.21.1 | `assert_no_unresolved_module_attributes` | Every attribute read on an imported first-party module (m.NAME) must name something that module defines |
| [`unsafe_deserialization`](src/py_ci_shared/unsafe_deserialization.py) | gate | 1.22.3 | `assert_unsafe_deserialization` | Deserialization that can execute attacker-chosen code: module-wide find_class allowlists, torch.load without weights_only, np.load allow_pickle, unverified pickle loads, yaml.load without a safe Loader |
| [`unseeded_rng_fallback`](src/py_ci_shared/unseeded_rng_fallback.py) | gate | 1.23.8 | `assert_unseeded_rng_fallback` | Flags a function that turns a missing seed into an OS-entropy generator (default_rng()/RandomState()/random.Random() with no seed) |
| [`uv_lock_parity`](src/py_ci_shared/uv_lock_parity.py) | gate | 1.23.10 | `assert_uv_lock_parity` | ``uv.lock`` agrees with ``pyproject.toml``: every declared requirement is locked with the same specifier, and no locked extra is undeclared |
| [`vacuous_loop_assertions`](src/py_ci_shared/vacuous_loop_assertions.py) | gate | 1.17.0 | `assert_no_new_floorless_loop` | A ``for`` loop whose body is only conditional assertions, with nothing elsewhere asserting the loop actually ran, is a test that passes on zero |
| [`validation_errors_echo_input`](src/py_ci_shared/validation_errors_echo_input.py) | gate | 1.22.12 | `assert_validation_errors_echo_input` | Validator errors and RequestValidationError handlers that echo the rejected input back into the 422 detail |
| [`value_bearing_asserts`](src/py_ci_shared/value_bearing_asserts.py) | gate | 1.12.0 | `assert_no_value_bearing_asserts` | No guard that checks a VALUE may ride on an ``assert`` in production code |
| [`vendored_internal_imports`](src/py_ci_shared/vendored_internal_imports.py) | gate | 1.20.0 | `assert_no_vendored_internal_imports` | No import of another distribution's private vendored copy (``joblib.externals.cloudpickle``) outside a standalone-first fallback |
| [`verbose_gated_except`](src/py_ci_shared/verbose_gated_except.py) | gate | 1.23.32 | `assert_no_verbose_gated_except` | A broad except Exception that swallows the error silently or logs it only under verbose |
| [`verified_then_reopened`](src/py_ci_shared/verified_then_reopened.py) | gate | 1.23.8 | `assert_verified_then_reopened` | A function verifies a file by path (sidecar or hash), then re-opens the same path to load it |
| [`version_consistency`](src/py_ci_shared/version_consistency.py) | gate | 1.8.0 | `assert_versions_agree` | A package reports one version wherever it states one |
| [`version_tag_currency`](src/py_ci_shared/version_tag_currency.py) | gate | 1.3.6 | `assert_version_is_tagged` (+1) | A package's declared version, its tags and its consumers' pins agree |
| [`vulture_warn`](src/py_ci_shared/vulture_warn.py) | cli | 1.0.0 | `main` | Warn-only dead-code check for the pre-commit hook |
| [`waiting_queues`](src/py_ci_shared/waiting_queues.py) | gate | 1.23.32 | `assert_queues_have_an_end` | A list that waits for a person names who reads it, what closes an entry and how long an entry may wait |
| [`wallclock_test_waits`](src/py_ci_shared/wallclock_test_waits.py) | gate | 1.22.8 | `assert_no_new_wallclock_test_waits` | A test that waits on the wall clock is slow and flaky, so it must not sleep on it (Future.delayed of a Duration, time.sleep); opt-in ratchet over test files |
| [`worker_budget`](src/py_ci_shared/worker_budget.py) | library | 1.22.7 |  | How many workers the machine can spare now: half of its free physical cores, overridable by PY_CI_WORKERS |
| [`workflow_installs_pinned`](src/py_ci_shared/workflow_installs_pinned.py) | gate | 1.23.17 | `assert_workflow_installs_pinned` | A CI step that clones or pip-installs a first-party repo from git must pin a commit |
| [`workflow_runner_labels`](src/py_ci_shared/workflow_runner_labels.py) | gate | 1.20.0 | `assert_workflow_runner_labels_pinned` | Workflows use no moving ``*-latest`` runner label, and pinned actions have a github-actions update channel; ``--fix`` rewrites both |
| [`worktree_hygiene`](src/py_ci_shared/worktree_hygiene.py) | cli | 1.17.0 | `main` | Which worktrees, branches and leftover directories can go, and which still hold work |
| [`wrap_prepush_hooks`](src/py_ci_shared/wrap_prepush_hooks.py) | gate | 1.23.18 | `assert_pre_push_hooks_under_lock` | A repository's heavy pre-push hooks (pytest, mypy, tox) start behind the host gate lock; the command line puts them there |
| [`wrapper_protocol_parity`](src/py_ci_shared/wrapper_protocol_parity.py) | gate | 1.21.0 | `assert_wrapper_protocol_parity` | A wrapper that copies some of a protocol's attributes from its inner callable must copy all of them |
| [`zero_is_not_unknown`](src/py_ci_shared/zero_is_not_unknown.py) | gate | 1.23.28 | `assert_zero_is_not_unknown` | A number that is missing is not printed as 0, and no 0 means "unknown" |

<!-- gate-catalogue:end -->

Notes on the 1.17.0 additions:

- `resource_leak_guard` is a pytest plugin, not a gate, and is opt-in: it is not a `pytest11` entry point. Load it
  with `resource_leak_guard = true` in `[tool.py_ci_shared]` (the `py_ci_shared` plugin then registers it) or with
  `-p py_ci_shared.resource_leak_guard` / `pytest_plugins` in the root conftest. A test that leaves a child process,
  a non-daemon thread, a socket, `logging.disable` or an `os.environ` change behind errors at teardown; allow one
  with `@pytest.mark.leak_guard_allow("<kind>:<glob>")` or the `leak_guard_allow` ini list, skip one with
  `@pytest.mark.no_leak_guard`. The socket check needs `psutil`; without it sockets are not measured and child
  processes are read from `multiprocessing.active_children()`.
- `stdlib_json_ban` is opt-in: it only runs where a repo enables it, for codebases that route JSON through `orjson`.
- `polars_null_equality` is advisory by default (`advisory=True` warns and never fails); pass `advisory = false`
  in its table to make it blocking.
- New AST gates end in `py_ci_shared._gate_run`, the shared `assert_*` tail (file floor, unparsed files, then a
  baseline ratchet or a zero-tolerance fail), so a new gate writes only its finder.

## Configuring gates: `[tool.py_ci_shared]`

Instead of one hand-written meta-test per gate, a repo can enable gates in its `pyproject.toml`. The
installed package registers a pytest plugin (`pytest11` entry point `py_ci_shared`); it does nothing until
this table exists.

```toml
[tool.py_ci_shared]
enable = ["naive_utcnow"]            # gates run with their defaults
budget = "warn"                      # past a gate's runtime budget: "warn" (default), "fail" or "off"
skip = "ok"                          # a gate that skips because it has nothing to judge: "ok" (default) or "fail"

[tool.py_ci_shared.secret_shapes]    # name = regex: what `tracked_secret_shapes` looks for; no other gate reads it
seedbox = "seedtok_[0-9a-f]{32}"

[tool.py_ci_shared.gates.function_length]    # a table enables the gate; its keys are the entry function's kwargs
files = ["src/**/*.py"]
baseline_path = "tests/baselines/function_length.json"
budget_s = 20                        # reserved key: this gate's budget, overriding the registry's

[tool.py_ci_shared.gates.rounds_format]      # a second run of one module, under its own name
module = "audit_round_format"
entry = "assert_rounds_countable"
audits_dir = "audits"
```

- Reserved keys: `module` (default: the table name), `entry` (default: the module's first `assert_*`),
  `budget_s`, `enabled = false`. Every other key is passed as a keyword argument.
- Paths are relative to the repo root. The signature of the gate says what is one: a string for a parameter that
  takes a `Path` becomes a path, and a list becomes a list of paths with globs expanded (`**` is recursive). Text for a
  parameter that takes only `str` stays as you wrote it, for example the pathspecs of `append_only_log_shrink`
  (`paths = ["logs/*.jsonl"]`), which git reads. A `repo_root`/`root`/`repo`/`project_root` parameter you leave out is
  set to the repo root.
- An unknown key fails with the entry function's signature, rather than being ignored. So does a malformed shape:
  `enable` must be a list of names, `entry`/`module` strings, `budget_s` a positive number, and one gate may not be
  enabled twice (`naive-utcnow` and `naive_utcnow` are the same gate). A glob that matches no file is an error too.
- Corpus gates share two keyword names: `min_files` (the floor: fewer files PARSED fails the gate) and
  `allow_unparsed` (`true` lets a file that cannot be read or parsed through instead of failing). Gates added since
  2026-10-03 take both; older gates are being moved over one at a time (`tests/baselines/gate_entry_contract.json`
  lists the ones that do not yet, and some spell their floor differently, e.g. `min_functions`).

Which `pyproject.toml`: `py-ci-shared run`/`run-all` read `--repo`, else the nearest `pyproject.toml` at or above the
current directory. The pytest plugin reads the one in pytest's rootdir. When the two differ and the nearer one has
its own table (a monorepo whose parent holds the pytest config), pytest stops with a usage error naming both files
instead of dropping the gates in silence; pass `--rootdir` or move the table. `--py-ci-gates=on` with no table found
is a usage error too.

With the table in place:

- `pytest` with no path arguments adds one item per enabled gate, `pyproject.toml::<gate>`. Selecting paths
  (`pytest tests/test_x.py`) leaves them out; `--py-ci-gates=on|off` forces either way.
- `py-ci-shared run-all` runs the same gates without pytest's collection, for a pre-commit hook or a CI step.
- Each gate is timed. Past its budget the pytest item warns (`PytestWarning`) and `run-all` prints a `BUDGET`
  line; with `budget = "fail"` both fail.

## Environment variables

A switch is on for `1`, `true`, `yes` or `on`. A value that is no switch word or no number is reported with its variable and then ignored.

| Variable | What it does |
|---|---|
| `PY_CI_SHARED_REFRESH` | The baselines to rewrite in this run: names separated by commas, or `all`. |
| `PY_CI_SHARED_REFRESH_ALLOW_GROW` | Switch: a refresh may add entries. Without it, it only removes what is gone. |
| `PY_CI_SHARED_NO_CACHE` | Switch: run every gate and read every file, also when nothing changed since the last run. |
| `PY_CI_SHARED_NESTED_RUN` | Switch, set for a pytest run that judges a mutant or an example: the rules for gates hold in the outer run. Do not set it for a run of your own. |
| `PYTEST_XDIST_TESTRUNUID` | Set by pytest-xdist: one id for all workers of a run. They cut the shared pass into the same parts by it. |
| `PY_CI_SHARED_TRACEBACK` | Switch: print the whole traceback of a gate that crashed. |
| `GIT_PREFIX` | Set by git for a hook or an alias: the folder it was called from. `safe_precommit` reads the file names it is given from there. |
| `PY_CI_SHARED_GIT_TIMEOUT_S` | Seconds that one git command may take (120). Here a value that is no number is an error. |
| `PY_CI_SHARED_MAX_SCANNED_BYTES` | The largest source file that is read, in bytes (16777216). A larger one is reported as unread. |
| `PY_CI_SHARED_PARSE_CACHE_MB` | Memory for parsed files, in MiB: 512, or half of the machine's memory if that is less; `0` is no limit. |
| `PY_CI_SHARED_AUDIT_MAX_WORKERS` | The most worker processes of the code audit; `1` runs it in one process. Default: what fits in the free memory. |
| `PY_CI_SHARED_AUDIT_POOL_MIN_BYTES` | The code audit starts worker processes from this many bytes of source on (65536). |
| `PY_CI_SHARED_SYMBOL_CACHE_DIR` | Where the names defined in a repository are kept between runs (`~/.cache/py-ci-shared`). |
| `PY_CI_SHARED_WORKERS` / `PY_CI_SHARED_WORKER_GIB` | The pytest-xdist workers that the plugin starts (`0`: none), or the memory it counts for each (1.5). |
| `PY_CI_WORKERS` | The number that `worker_budget` prints instead of measuring the machine. |
| `PY_CI_SHARED_SRC_PATH` / `PY_CI_SHARED_VULTURE_WHITELIST` | Defaults for `--src-path` and `--whitelist` of the warn-only hooks. |
| `PY_CI_SHARED_DIR` | A checkout of this repository: ruff's `extend` reads its configs, `sync_and_push` installs `host-gate-lock` from it. `py-ci-setup-env` sets it. |
| `PY_CI_SHARED_CACHE` / `PG_BIN` | Where `embedded_postgres` unpacks the server (`~/.cache/py-ci-shared`), or a folder that already holds `initdb`. |
| `BLACK_CMD` / `EXTRA_EXCLUDED_DIRS` | The black that `black_filtered_apply` starts, and folder names it leaves out, separated by commas. |
| `CLANG_TIDY` / `CUDA_PATH` / `CUDA_HOME` | Where the CUDA tools find clang-tidy and the toolkit. |
| `CONSUMER_READ_TOKEN` | The token with which the scheduled jobs of this repository read private consumers. |
| `AUTOPSIA_GATE_LOCK_DIR` / `AUTOPSIA_GATE_LOCK_WAIT_S` / `AUTOPSIA_GATE_LOCK_STALE_S` | `host_gate_lock`: the folder of its queue, the longest wait, and the age from which an entry without a living owner counts as left behind. |
| `AUTOPSIA_GATE_LOCK_TICKET` / `PY_CI_SHARED_CLI` / `PY_CI_SHARED_STALE_SWEEP_OUT` / `_PY_CI_SAFE_PRECOMMIT_AT_WORK` | Set by the package for the processes it starts. Do not set them yourself. |

## Command line

```bash
py-ci-shared list [--markdown]         # every registered module; --markdown prints the catalogue above
py-ci-shared run-all                   # every gate in [tool.py_ci_shared]; exit 0 pass, 1 findings, 2 config error
py-ci-shared run function_length       # the named gates only
py-ci-shared refresh function_length   # rewrite that gate's baseline, then run it ("all" for every gate)
py-ci-shared config-path ruff-base     # installed path of the shipped ruff config
py-ci-shared tool worktree_hygiene -h  # a module's own command line (same as python -m py_ci_shared.worktree_hygiene)
py-ci-shared new-gate my_gate --summary "..."  # scaffold a gate in a py-ci-shared checkout (see CLAUDE.md)
```

The older console scripts (`safe-precommit`, `py-ci-install-safe-hook`, `py-ci-setup-env`) and every
`python -m py_ci_shared.<module>` command still work. The pre-commit manifest (`.pre-commit-hooks.yaml`)
publishes `py-ci-shared-run-all`, `pinned-tool-versions`, `worktree-hygiene` and `mypy-gate` hooks next to
`mypy-full-manual`.

## Per-module mutation testing (`mutation_rerun`)

`python -m py_ci_shared.mutation_rerun` drives `mutation_teeth.find_surviving_mutants` on one module at a
time, from any repository checkout. The module and test paths are relative to `--repo` (default: the
current directory), and nothing is hard-coded to a machine.

```bash
# Sweep every line of a module. The checkpoint lets an interrupted run resume instead of starting over.
python -m py_ci_shared.mutation_rerun --repo . sweep src/pkg/mod.py tests/test_mod.py .cache/mod.ckpt.json

# Re-check only the survivor lines of an earlier log, against a test set.
python -m py_ci_shared.mutation_rerun --repo . lines src/pkg/mod.py tests/test_mod.py run.log mod.notes.json 431 470
```

Mutating py_ci_shared itself (its own gates and their tests) works from a checkout: the nested pytest run puts the
sandbox's `src` first on `PYTHONPATH`, so the worker imports the mutated copy rather than the parent's package. A
module of another package is unaffected.

- `sweep` prints `RUN mutants=… killed=… survived=… truncated=… candidates=… fingerprint=…`, then one
  `SURVIVOR <line:col> … [fingerprint=…]` line per survivor. The fingerprint is a 12-character sha256 over the
  module and every test file that was run against it, so a survivor logged now can be told apart from one judged
  against an older test set: the same fingerprint means the same code and the same tests. Keep the fingerprint
  with a journal entry when it is written, and re-judge a survivor whose fingerprint no longer matches the tests.
  Per-mutant timeout is 1800 s: a loaded machine takes that long for a cold baseline.
- `lines` takes the survivors of `run.log` in the line range (both bounds inclusive; omit them for every line),
  and re-runs only those. Its notes file maps `line:col` to a justification, for example
  `{"481:15": "equivalent: the key is never read back"}`. A survivor with a note is written to
  `tests/test_meta/mutation_survivors.json` (override with `--survivors`); a survivor without one is printed as
  `UNCLASSIFIED` and not recorded, so an unexplained survivor cannot be silently accepted. The verdict cache
  for a notes file is the same name with the `.ckpt.jsonl` suffix.
- Both commands exit 0 after a completed run. A harness error (a path outside the repo, an unreadable test
  file) raises instead of reporting survivors, so a broken setup never looks like a clean module.
- Run in the background on a quiet machine, one module at a time: each mutant runs the test set again.
  Use the notes file to decide the verdict, not the survivor count alone.

## Running pytest on a developer machine

`py-ci-shared tool pytest_run OUTFILE <paths and pytest options>` runs pytest with the flags a developer machine needs and writes everything to `OUTFILE`; read the file after the run. Set by hand, each of them
has cost a run: `PYTHONUNBUFFERED=1` and `-s` (pytest captures stdout and prints the tracebacks only when the session ends, so a run killed by a timeout leaves nothing to read), `--durations=200`,
no `-q` (it buffers the progress), no `| tail` / `| grep` on a live run (a pipe holds every line until the process exits), `--no-cov` (the coverage teardown dies with `PermissionError` on a locked
`.coverage` file on Windows) and `-p no:cacheprovider`. `--no-cov` is added only when the plugin is installed, an option of your own (`-n 3`, `--durations=20`, `-x`) replaces its default, and `-q` is refused.
There is no `-n` among them: the `py_ci_shared` pytest plugin picks the number of workers by the free RAM, and `-n 0` runs in one process. OUTFILE cannot be left out: a test, an option or a directory in its place is
refused. The command prints the exit code, pytest's summary line and the file's path; the file ends with `exit=<code>`.

```bash
py-ci-shared tool pytest_run /tmp/run.txt tests/test_a.py tests/test_b.py -k name
python -m py_ci_shared.pytest_run /tmp/run.txt tests/test_a.py        # the same
```

## Accepting a finding in place: `# <name>-ok: <reason>`

Most gates have an opt-out comment, named in the gate's docstring and in the text of its failure. One rule (`_core.markers`) reads all of them:

- The marker opens a comment, and a colon and a reason follow: `# thread-ok: the worker ends with the queue`. Without a reason it accepts nothing.
- It stands on a line of the reported code or in the comment lines directly above it. Several can share a line: `# noqa: S108  # tmp-path-ok: one user`.
- What only mentions the marker does not count: prose (`# TODO: not thread-ok yet`), a string, and the comment behind the previous statement.
- Inside a CUDA kernel the comment is `// <name>-ok: <reason>`, in YAML and shell `# <name>-ok: <reason>`.

A few gates also take the marker without a reason; their docstrings show it that way.

## Baselines, refresh and what now fails

A baseline accepts the findings a repo already has so a gate can start blocking new ones. In 1.17.0 the
baselined gates moved onto one implementation (`py_ci_shared._core.Baseline`: multiset, sorted, atomic write),
and three things that used to pass quietly now fail:

1. **A missing baseline fails** and names its refresh command; nothing is written. Written only on refresh:
   `code_audit_meta`, `content_hash_version_bump_gate`, `audit_wave_filenames`, `alembic_concurrently`,
   `readme_env_var_parity`, `source_text_claims`, `value_bearing_asserts`, `uncalled_functions`,
   `deferred_drift`, `db_transaction_completeness`, `fail_open_handlers`, `function_length`, `loc_budget`,
   `import_side_effects`. A walk that failed its file floor or could not parse a file never writes a baseline.
2. **A file that cannot be read or parsed is a finding**, not a skip. A BOM, a PEP 263 cookie and CRLF are
   decoded the way the interpreter does. Gates that must tolerate it take `allow_unparsed=True`
   (`uncalled_functions`, `unread_init_params`, `vacuous_loop_assertions`) or `tolerate_unimportable=True`
   (`package_doctests`).
3. **An empty scan fails**: the `min_files` floors count parsed files, and a missing root raises.

A baseline entry whose note starts with `NEEDS-JUSTIFICATION` (what a refresh writes for a new entry) fails a
normal run until someone replaces the note with a reason.

Refresh, three equivalent ways, all of which reach pytest-xdist workers:

```bash
pytest --py-ci-refresh=function_length          # comma list of gate names or flags; bare --py-ci-refresh = all
PY_CI_SHARED_REFRESH=value-asserts pytest ...    # the env var: short names, full flags or "all"
py-ci-shared refresh function_length
```

The per-gate flags (`--refresh-code-audit-baseline`, `--refresh-value-asserts-baseline`, and the new
`--refresh-db-transaction-baseline`, `--refresh-fail-open-baseline`, `--refresh-function-length-baseline` ...)
work where a conftest registers them, with `py_ci_shared._core.register_refresh_options(parser, flags)` in
`pytest_addoption`; `PY_CI_SHARED_REFRESH` and `--py-ci-refresh` work without any registration. Use `=`: `--py-ci-refresh tests/x.py` would read the path as the gate list.

A refresh only **shrinks** a baseline: it drops entries that no longer fire and lowers counts and ceilings. When the
scan finds something the baseline does not accept (a new entry, a higher count, or any finding while the baseline
does not exist yet), the refresh writes the removals, fails, and names each refused entry. Growing it is a
deliberate opt-in, three equivalent ways:

```bash
pytest --py-ci-refresh=function_length --py-ci-refresh-grow
PY_CI_SHARED_REFRESH=function-length PY_CI_SHARED_REFRESH_ALLOW_GROW=1 pytest ...
py-ci-shared refresh function_length --grow
```

or `grow=True` on `_core.Baseline.regenerate/enforce`, `baseline_ratchet.Baseline.regenerate` and the gates' `write_*`
helpers. Gates that keep their own file shapes use `_core.write_ratchet` for the same rule. Two writers are
exempt on purpose: `mutation_teeth` writes every new survivor with a `NEEDS-JUSTIFICATION` note that fails the next
run anyway, and `content_hash_version_bump_gate` pins one version to one hash, which has nothing to grow.

Keys changed in 1.17.0 for some gates, so their baselines or allowlists need one update after upgrading:
`alembic_concurrently`; `dart_scanners` (keys are a hash of the finding without its line number, so an edit
above a finding keeps its key); `marker_runner_coverage` (`known` keys are `file::test`; old file keys go
stale); `value_bearing_asserts` (full expression, counted as a multiset; old truncated keys still match);
`db_transaction_completeness` and `fail_open_handlers` (keys use qualified names); `discarded_model_copy`
(`allowed` keys are `path::qualname`); `gate_integrity` (workflow keys include the job and the step).

Other behaviour changes in 1.17.0:

- `ci_workflow_timeout_gate` wants `timeout-minutes` on the job itself; a step-level timeout does not count.
- `mutation_teeth` fails when a scope produces zero mutants (pass `allow_empty=True` where that is expected);
  `HARNESS_VERSION` is 11, so cached results from older harnesses are not reused.
- `teeth_sweep` reports a case it could not run as `ERRORED`, never as a pass.
- `phantom_markdown_links` resolves a link relative to the file that contains it.
- `gate_integrity`: a repo without a venue (no pre-commit config, no workflows) passes `None`; a path that does
  not exist raises.
- `fail_message_quality` matches its action-word pattern case-sensitively.
- `gate_config_honesty` no longer counts "report" as an advisory word.
- `entry_points_resolvable` accepts a bare module as an entry point (the `pytest11` form).
- `uncalled_functions` never writes a missing baseline: register its refresh flag or set
  `PY_CI_SHARED_REFRESH=uncalled-functions`.
- `uncalled_functions` with `private_only=True` (or `private_only = true` in its `[tool.py_ci_shared.gates.*]` table) judges only underscore-named
  functions, for a library whose public functions are called only by consumers; give that gate its own baseline. `constants=True` judges module-level
  constants and classes as well. `defined_in=[...]` judges only the definitions in these files and still reads all of `files` for uses: for an
  internal package, whose public names have no caller outside the repository either.
- `worktree_hygiene` exits 2 on a bad ref and never marks staged or ignored work `REMOVABLE`, nor a file it cannot read (a browser profile held open by a running browser): that is unsaved work, not a crash.
- New keyword arguments: `pydantic_field_bounds` `allow_inconclusive=`, `meta_private_imports`
  `recursive=`, `find_truthiness_tests(repo_root=)`, and `module_reload_safety.assert_no_reloads_in_code`
  with a statement-text allowlist.
- `stale_comment_age` dates lines with `git blame`, so it needs full history: check out with
  `fetch-depth: 0`. On a shallow clone it fails with that instruction rather than dating every line to the
  shallow boundary.

## Running many gates over one parse (`SharedPass`)

A test folder that calls fifty gates parses the repository fifty times, or keeps every tree in memory. With one `SharedPass` each file is parsed once, shown
to every gate and dropped before the next one is read:

```python
# tests/test_meta/_gates_pass.py
from py_ci_shared._core.lockstep import SharedPass

gates = SharedPass()

# tests/test_meta/test_optionals.py
_findings = gates.add(find_drifted_duplicate_functions, [REPO / "src"])

def test_no_drifted_copies():
    assert _findings() == []  # the first handle called runs every registered gate that a selected test uses
```

```python
# tests/test_meta/conftest.py: only the gates of the selected tests take part
@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_collection_modifyitems(items):
    gates.share_out(items)  # before pytest-xdist reads the groups of the tests
    yield
    gates.keep_selected(items)  # after -k and -m
```

With `pytest -n 4 --dist loadgroup` the pass is cut into four parts, one for each worker: each worker parses the files once and runs a quarter of the gates.

Register at import, with a module-level name. The arguments, the errors and the results are those of the plain call. A scanner of your own joins the pass
when it has a per-file form: write a function that returns a `FileCheck(files, visit, finish)` and decorate the scanner with `@checked_per_file(factory)`
(`py_ci_shared._core.perfile`). `visit` must keep facts, not trees or nodes; `py_ci_shared._core.packed` stores bulky ones as compressed bytes.

What a gate learns from an unchanged file is remembered in `~/.cache/py_ci_shared/visits.sqlite`, so the next run opens only the files that changed. Another
version of the package or other settings of the gate start afresh. A job on a new machine has no such file; to keep it between CI runs, cache that folder.
`PY_CI_SHARED_NO_CACHE=1` turns the memory off.

The gates that a repository writes itself keep the rules of this package without being asked. The pytest plugin comes with the package; a test module that uses a
`SharedPass`, imports a gate or stands in a folder `test_meta` is a gate, and the run gets an item `gate_rules` that judges those files (`py_ci_shared.gate_rules`): no
`ast.walk` or `ast.parse` of their own, no loop that opens every file, and for each scan a test that hands it a violation and expects the finding. A place that has to be so
says why with `# gate-rule-ok: <reason>` on its line. The usual budgets below hold for these modules too; a `conftest.py` that makes the fixture itself sets another limit.
On Python 3.12 and later a gate also fails when it works the same thing out again (`# repeats-ok: <reason>` at the function excuses it). A `SharedPass` does not run under
pytest without the plugin.

For the gates that a repository writes itself there are four budgets (`py_ci_shared.meta_memory_budget`): `memory_budget_fixture`, `parse_budget_fixture`,
`disk_budget_fixture` and `remembered_checks_fixture`. The third fails a test when one line of code asks the disk about more than 100 files one by one, and names the
line. The last names each check that cannot be remembered, and so sees every file again in every run, with the reason.

## Pinning and releases

Workflows: `uses: fingoldo/py-ci-shared/.github/workflows/<name>.yml@v1`, or a full SHA with the exact tag
as a comment (`@<sha>  # v1.17.0`) when you need a frozen pipeline. A bump moves every pin line together: the workflow
`uses:` lines, each `py-ci-shared-ref:` input, the `ref:` of a checkout step, a `git clone --branch`, the pre-commit `rev:`, and the requirements,
constraints and pyproject sources. Run `py-ci-shared tool bump_pin <ref> <checkout>` to see the diff, and add `--write` to apply it to that one
checkout; for a commit, `--release vX.Y.Z` puts the release into the comment beside it. It exits 1 and names every pin it could not move, and it
says when a `uv.lock` has to be refreshed. Do not mix the two in one repo, and never write `# v1` next to a SHA: the comment then lies as soon as `v1` moves. `ruff-blocking.yml`,
`lint-advisory.yml` and `black-filtered.yml` take this repo's configs, `RUFF_VERSION`/`BLACK_VERSION` and package
from the `py-ci-shared-ref` input, whose default is the release the workflow file belongs to (`v1.23.34` in the
file at that release). A caller on `@v1` or on a release tag therefore gets that release's configs. A caller pinned
to a SHA between releases gets the previous release's configs unless it also passes `py-ci-shared-ref: <the same
SHA>`. A ref that cannot be fetched fails the job after three attempts; there is no fallback to `master`.

Package: `pip install "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared.git@v1.23.34"`. The
version in `pyproject.toml` and `py_ci_shared.__version__` is the release it becomes when tagged.

Releasing: bump `version` in `pyproject.toml` and `__version__` in `src/py_ci_shared/__init__.py`
(`tests/test_release_version.py` holds them equal and strictly ahead of every release tag), commit, then push a
`vX.Y.Z` tag. `.github/workflows/release.yml` checks the tag equals the declared version, is on `master` and is the
newest `v1` release (a back-port tag never moves `v1` backwards), waits for self-ci of that commit to have
succeeded on every OS and Python, runs the whole test suite, then moves `v1` to the tag and creates the GitHub
release. Both publish steps are idempotent, so "Re-run failed jobs" finishes a release that failed half-way.

When Actions cannot run (no workflow starts on the account), `python .github/scripts/release_local.py X.Y.Z` on a clean
checkout of `origin/master` runs the release.yml and self-ci checks locally, tags `vX.Y.Z`, and prints the pushes that
release.yml would make (`--push` runs them after a typed confirmation). Only that script or release.yml moves `v1`.

Rolling back a bad release: run the Release workflow by hand (`gh workflow run release.yml -f rollback-to=vX.Y.Z`)
with the last good release; it points `v1` back at it. Then fix forward with a new, higher release. SHA-pinned
consumers are unaffected either way. Details in CLAUDE.md, "Rolling back a release".

## Code-audit baseline meta-test (`code_audit_meta`)

The code audit is a set of scanners for recurring defects in Python code, over a hundred of them.
`python -m py_ci_shared.code_audit --list-checks` prints each with one line on what it reports, and
`python -m py_ci_shared.code_audit src [--check NAME] [--min-severity P1] [--format json]` runs them by hand.

This gate runs them against a repo's own source and compares the findings with a committed baseline JSON, a pattern
used by every consumer (glossum_backend_scripts, llm_bench, realtime_applications, production_scrapers, pyutilz,
mlframe, algopacksimple).

In a consuming repo's `tests/test_meta/test_code_audit_baseline.py` (or an equivalent root-level
file for flat-layout repos):

```python
from pathlib import Path
from py_ci_shared.code_audit_meta import assert_no_new_code_audit_findings

import mypackage

def test_no_new_code_audit_findings():
    assert_no_new_code_audit_findings(
        root=Path(mypackage.__file__).resolve().parent,
        baseline_path=Path(__file__).resolve().parent / "_code_audit_baseline.json",
        exclude_dirs=frozenset({"tests", "docs", "legacy"}),  # repo-specific, merged with the built-in cache/vcs defaults
    )
```

Files that git ignores are not read, so a scratch file changes nothing. `min_files` (default 1) is the
number of Python files the audit must read; with fewer it fails, also when you refresh the baseline.

And in the same directory's `conftest.py` (or the repo's root conftest.py if there's only one),
register the refresh flag so pytest accepts `--refresh-code-audit-baseline`:

```python
from py_ci_shared.code_audit_meta import register_refresh_option

def pytest_addoption(parser):
    register_refresh_option(parser)
```

## LOC-budget baseline meta-test (`loc_budget`)

Shared harness for the "no production file over N lines" meta-test pattern (realtime_applications
and mlframe each independently wrote a near-identical ~75-line version of this). Same API shape as
`code_audit_meta`: a committed baseline JSON (path -> LOC at capture time) grandfathers existing
oversized files, a `--refresh-loc-budget-baseline` flag reseeds it after an intentional split, and
a small per-file growth slack lets trivial edits to an already-oversized file through while a real
expansion still trips the gate.

```python
from pathlib import Path
from py_ci_shared.loc_budget import assert_no_new_oversized_file

def test_no_new_file_over_1k_loc():
    assert_no_new_oversized_file(
        files=my_production_py_files(),  # project-specific: whatever "production" means for this layout
        root=Path(__file__).resolve().parents[2],
        baseline_path=Path(__file__).resolve().parent / "_loc_over_1k_baseline.json",
    )
```

And register `--refresh-loc-budget-baseline` in `conftest.py` via `py_ci_shared.loc_budget.register_refresh_option`,
same as `code_audit_meta`'s flag above.

## Git-dependency pin check (`git_dependency_pins`)

Fails if any git-URL dependency (`name @ git+https://host/path@ref`) of a `pyproject.toml` or a
requirements file isn't pinned to a full 40-hex-character commit SHA — a branch name, tag, or short
SHA all mean a fresh install can silently resolve to a different commit than the one actually
developed/tested against. In a `pyproject.toml` that covers every array of requirements and the
source tables of uv, poetry and pixi, in a requirements file every spelling of `-e` and `-r`. No
baseline/refresh mechanism: for a **third-party** git dependency the SHA pin is the only defence,
so there's no legitimate grandfathered case.

```python
from pathlib import Path
from py_ci_shared.git_dependency_pins import assert_all_git_dependencies_pinned

def test_all_git_dependencies_pinned():
    assert_all_git_dependencies_pinned(Path(__file__).resolve().parents[2] / "pyproject.toml")
```

**First-party exemption** (`allow_unpinned_url_prefixes`, added 2026-08-22): a satellite that
depends on another repo *the same owner controls* may declare it without a SHA and let its
committed lockfile (`uv.lock`) pin the resolved commit instead. Reproducibility is unchanged — the
lock is the pin — while bumping becomes `uv lock --upgrade-package <name>` rather than
hand-copying a 40-hex string into every satellite:

```python
    assert_all_git_dependencies_pinned(
        Path(__file__).resolve().parents[2] / "pyproject.toml",
        allow_unpinned_url_prefixes=("git+https://github.com/fingoldo/",),
    )
```

Only exempt a URL that a lockfile actually covers, and only for first-party upstreams; the
allowlist defaults to empty, so third-party deps keep the strict behaviour.

**One commit in every file** (`assert_pins_agree`): fails unless every pin of one dependency in the
given files names the same commit. It reads git URLs, the `rev` of a source table, the locks of uv,
poetry and pdm and `pylock.toml`, and in workflows `<name>-ref:`, variables such as `<NAME>_REF`,
`git -C <name> checkout`, and the `ref:` beside `repository: <owner>/<name>`. A commit in a comment
counts too, so a note that names an old one has to go. `uses: <owner>/<name>/...@<sha>` is no pin of
the package.

## CI continue-on-error gate check (`ci_workflow_gate`)

Fails if a CI workflow file has a `continue-on-error: true` step/job that isn't on an explicit,
by-name reviewed-advisory allowlist. Catches the case where a lint/security gate step is *supposed*
to block on failure but a copy-pasted or refactored `continue-on-error: true` silently turns it
into a no-op — the job still shows green even though the gate step itself failed. Deliberately
line-based (matches a step/job to the nearest preceding `name:` line above it), not a full YAML
parser, to avoid a new PyYAML dependency for a check this structurally simple.

```python
from pathlib import Path
from py_ci_shared.ci_workflow_gate import assert_continue_on_error_is_reviewed

def test_ci_continue_on_error_steps_are_reviewed():
    assert_continue_on_error_is_reviewed(
        Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml",
        reviewed_advisory_steps={"Run ruff", "Run black --check", "Run bandit security scan", "Run mypy"},
    )
```

## CI installs what conftest imports (`ci_install_covers_conftest`)

Fails when a workflow job runs pytest without installing a third-party package that a `conftest.py` it loads imports at
collection: at module level or inside a session hook such as `pytest_addoption`. Such a job dies with
`ModuleNotFoundError` before any test runs (pyutilz's `numba-coverage.yml` installed `-e ".[...,dev]"` without the
`-r requirements-dev.txt` that carries the py-ci-shared pin, and was red for five days). Static: it reads
`.github/workflows/*.yml` as the shell runs them (variables, functions, `cd`, `bash -c`), once for each combination of the
matrix, with local composite actions, py-ci-shared's `install-pyutilz` action and local shell scripts; `pip`/`uv pip
install` names, `-r` files, `--group`, `-e .[extras]` (expanded from `pyproject.toml`), `name @ git+...`; `uv sync`/`uv
export`/`uv run` count every package in `uv.lock`. Which conftests a command loads follows pytest: its arguments,
`testpaths`, `--ignore`, `norecursedirs`, `collect_ignore`. An import behind a guard (`try/except ImportError` that goes on,
`find_spec`, an availability flag, `TYPE_CHECKING`, a test of the Python version or the platform) is needed only where the
guard lets it run, and an install with a marker counts only where the marker holds. Findings are `ci-install-missing`,
`ci-install-unmapped` (no distribution known for an import: add an alias) and `ci-install-unevaluated` (something is missing
and an install form could not be read: acknowledge it per job).

```python
from pathlib import Path
from py_ci_shared.ci_install_covers_conftest import assert_ci_install_covers_conftest

def test_ci_jobs_install_what_conftest_imports():
    assert_ci_install_covers_conftest(
        Path(__file__).resolve().parents[2],
        aliases={"mycorp_utils": "mycorp-utils"},                   # import name -> distribution, when they differ
        acknowledge={"gpu.yml::gpu-tests": "CUDA extra chosen at run time; installs py-ci-shared via the image"},
    )
```

`ci_install_covers_entry_imports` asks the same of everything else that a job starts: `python -m module`, a script, `python -c`,
a console script, and the test files of a pytest command. It follows the module-level imports through the repository and reports a
package that `pyproject.toml` declares (in an extra, as a rule) and the job never installed. What it cannot judge is named with the
reason in the note of the green gate; `scan_ci_entries(root)` returns the list, and `acknowledge=` leaves out a job whose image
holds the packages.

## CI test-dir reachability check (`ci_test_dir_reachability`)

Fails if any `tests/<subdir>` in a consuming repo is never invoked (directly, or via a bare
`pytest tests/` not `--ignore`'d for that subdir) by any CI workflow. Catches a whole test category
silently going CI-blind: a new test subdirectory added and never wired into a workflow's `pytest`
invocation still runs fine locally, so nobody notices merges are no longer gated on it. Generalized
from a check first written directly in a consuming repo (glossum_backend_scripts) after that repo's
own audit surfaced the pattern. Text-based, matching this package's other `ci_*` checks.

```python
from pathlib import Path
from py_ci_shared.ci_test_dir_reachability import assert_every_test_subdir_reachable

def test_every_test_subdir_reachable_by_some_ci_job():
    assert_every_test_subdir_reachable(
        repo_root=Path(__file__).resolve().parents[2],
        workflows_dir=Path(__file__).resolve().parents[2] / ".github" / "workflows",
        intentionally_unreached={"live"},  # e.g. a paid-API tier deliberately excluded from CI
    )
```

## Config call-site vs schema parity (`config_call_site_parity`)

Shared engine for the "`cfg().get(section, key, default, type_)` call site agrees with the
Pydantic schema" meta-test pattern — independently built twice in this ecosystem, catching real
bugs both times: a call site reading a `(section, key)` that doesn't exist in the schema (silently
unreadable — an unknown key is stripped on load, so the call always falls through to its own
hardcoded default), a schema field with zero reader anywhere (a decorative knob), and two call
sites reading the SAME `(section, key)` with a different hardcoded default/type. Assumes a
2-level Pydantic schema (a top-level model whose fields are themselves sub-models, one per config
section) and a `cfg()`/`_cfg()`-named accessor (optionally attribute-qualified, or bound to a
local name first). Each consuming repo supplies its own schema class and, where it has one, its
own whitelist of fields consumed a different way the AST heuristic can't see.

```python
from pathlib import Path
from py_ci_shared.config_call_site_parity import (
    assert_every_cfg_get_call_resolves_to_a_schema_field,
    assert_every_schema_field_has_a_reader,
    assert_no_divergent_cfg_get_call_site_defaults,
    assert_call_site_defaults_match_schema_defaults,
)
from my_project.live_config import AppConfig

ROOT = Path(__file__).resolve().parents[2]
FILES = list(my_production_py_files())  # project-specific, same set used by other meta-tests

def test_every_cfg_get_call_resolves_to_a_schema_field():
    assert_every_cfg_get_call_resolves_to_a_schema_field(ROOT, FILES, AppConfig)

def test_every_schema_field_has_a_reader():
    assert_every_schema_field_has_a_reader(ROOT, FILES, AppConfig, known_indirect_readers={...})

def test_no_divergent_cfg_get_call_site_defaults():
    # Pass default_type_repr if the accessor has its own type_ default (e.g. `type_: type
    # = int`) -- a call site that omits type_ then agrees with one passing it explicitly.
    assert_no_divergent_cfg_get_call_site_defaults(ROOT, FILES, default_type_repr="int")

def test_call_site_defaults_match_schema_defaults():
    assert_call_site_defaults_match_schema_defaults(
        ROOT, FILES, AppConfig, min_checked=50,
        # A call site whose default is DELIBERATELY different from the schema's normal
        # value (a safety-net fallback, e.g. variant_count=1 vs the schema's normal 3
        # for the case where config resolution itself somehow fails) -- not a bug.
        known_intentional_mismatches={("evaluator", "variant_count"): "safety-net single-call fallback, see pipeline/evaluate.py"},
    )
```

Also in this module: `assert_no_module_scope_frozen_cli_defaults` — fails if a `cfg().get(...)`
read sits at MODULE scope (not inside a function/closure) and its result feeds an
`argparse.add_argument(..., default=...)` value. `cfg().get(...)` is normally re-read on every
call so a live config edit takes effect within the reload interval; reading it once at import
time freezes that ONE CLI flag's effective value for the process lifetime while every sibling
knob stays hot-reloadable — invisible in a diff (the code looks like every other `cfg().get(...)`
call site) and only shows up as "I edited config.toml and nothing happened" for that one flag.

```python
from py_ci_shared.config_call_site_parity import assert_no_module_scope_frozen_cli_defaults

def test_no_module_scope_frozen_cli_defaults():
    assert_no_module_scope_frozen_cli_defaults(
        ROOT, FILES,
        known_intentional_freezes={("traffic", "batch_size"): "reviewed, deliberately frozen at startup"},
    )
```

## CHANGELOG promise / fix-sensor cross-walk (`changelog_promise_parity`)

Shared engine for "a CHANGELOG bullet claims something (a fix was made, a follow-up will
happen) — does the claim actually hold." Generalizes two independently-built checks: mlframe's
"every `fix(...)`-tagged bullet must also cite a regression test/sensor" (self-contained
satisfaction — the sensor reference lives in the SAME bullet), and production_scrapers's
"every bullet promising deferred follow-up ('flagged for the final disposition report', 'tracked
under...') must actually be resolved" (cross-document satisfaction — the resolution lives in a
DIFFERENT file, e.g. a `DISPOSITION.md`). Both checks are one call into
`assert_changelog_bullets_satisfy_pattern`, differing only in which satisfaction mode(s) are
wired up.

```python
from pathlib import Path
import re
from py_ci_shared.changelog_promise_parity import (
    assert_changelog_bullets_satisfy_pattern,
    DEFAULT_PROMISE_PATTERN,
)

CHANGELOG = Path(__file__).resolve().parents[2] / "CHANGELOG.md"
DISPOSITION = Path(__file__).resolve().parents[2] / "DISPOSITION.md"

# mlframe-style: every fix(...)-tagged bullet in a dated audit-cycle section must cite a sensor,
# self-contained within the bullet's own text. Soft threshold tolerates some doc-only fixes.
_AUDIT_SECTION = re.compile(r"^##\s+\d{4}-\d{2}-\d{2}.*?(audit cycle|wave[ -]?\d+)", re.IGNORECASE | re.MULTILINE)
_FIX_BULLET = re.compile(r"(fix\([^)]*\)|\bbug\b|\bregression\b)", re.IGNORECASE)
_SENSOR_REF = re.compile(r"(test_[a-zA-Z0-9_]+\.py|tests/[\w/]+\.py|sensor[: ])", re.IGNORECASE)

def test_each_fix_bullet_cites_a_sensor():
    assert_changelog_bullets_satisfy_pattern(
        CHANGELOG, _FIX_BULLET, _SENSOR_REF,
        section_pattern=_AUDIT_SECTION, max_unsatisfied_fraction=0.15, label="fix bullet",
    )

# production_scrapers-style: every promise ("flagged for the final disposition report", "tracked
# under...") must be resolved -- either mentioned later in CHANGELOG.md itself, or its title
# appearing in DISPOSITION.md. Strict (default 0.0) -- every promise must be kept.
def test_changelog_promises_resolved():
    assert_changelog_bullets_satisfy_pattern(
        CHANGELOG, DEFAULT_PROMISE_PATTERN,
        other_resolution_paths=[DISPOSITION], label="promise",
    )
```

## README env-var documentation parity (`readme_env_var_parity`)

Fails if production code reads an environment variable (`os.environ.get(...)` / `os.getenv(...)`)
that isn't documented in the project's README table — an operator can't set a variable they don't
know exists, and a required-but-undocumented var that fails closed when unset fails *silently*.
Two entry points: `assert_readme_documents_every_env_var` (hard-fail on any gap — use once a repo
is already at zero gap) and `assert_no_new_undocumented_env_vars` (baseline/grandfather style,
same shape as `code_audit_meta`/`loc_budget`, for a repo adopting this with existing
undocumented-var debt — only a NEW gap fails).

```python
from pathlib import Path
from py_ci_shared.readme_env_var_parity import assert_readme_documents_every_env_var

def test_readme_documents_every_env_var():
    assert_readme_documents_every_env_var(
        files=my_production_py_files(),
        readme_path=Path(__file__).resolve().parents[2] / "README.md",
        third_party_vars=frozenset({"HF_HOME", "ANTHROPIC_API_KEY"}),
    )
```

Or, for a repo with existing debt (register `--refresh-readme-env-var-baseline` in `conftest.py`
via `readme_env_var_parity.register_refresh_option`, same as the other baseline-style checks):

```python
from py_ci_shared.readme_env_var_parity import assert_no_new_undocumented_env_vars

def test_no_new_undocumented_env_vars():
    assert_no_new_undocumented_env_vars(
        files=my_production_py_files(),
        readme_path=Path(__file__).resolve().parents[2] / "README.md",
        baseline_path=Path(__file__).resolve().parent / "_readme_env_var_baseline.json",
    )
```

## `.env.example` values load (`env_example_round_trip`)

Fails if a value `.env.example` documents cannot be loaded by the project's pydantic-settings class. A
name-parity check passes while the documented VALUE breaks startup: glossum's example showed
`CORS_ORIGINS=http://localhost:3000,http://localhost:8080`, pydantic-settings JSON-decoded the list field before
its comma-splitting validator ran, and copying the example raised `SettingsError`.

Each documented value, commented out (`# NAME=VALUE`) or not, is put alone into a cleared environment on top of
`base_env` (the minimum the class builds from), and the class is constructed with `_env_file=None`. Any exception
is a failure. Dotenv inline comments are stripped; placeholders (`...`, `<...>`, `your-...`, `changeme`, empty) are
skipped; a floor fails the check when fewer than `min_values` values were tried. One value per trial, so a
cross-field validator does not fire on an unrelated line.

```python
from pathlib import Path
from py_ci_shared.env_example_round_trip import assert_env_example_loads
from myapp.config import Settings

def test_every_documented_value_loads():
    assert_env_example_loads(Settings, Path(".env.example"), base_env={"DATABASE_URL": "postgresql://x"}, min_values=10)
```

## Content-hash / version-bump gate (`content_hash_version_bump_gate`)

Fails if a set of tracked source files changed content but a version constant that's supposed to
be bumped in lockstep (a prompt version, a cache-key version, a schema/serialization version) was
NOT — the classic "forgot to bump the version" bug, where a stale cached/persisted artifact
silently stays valid under the OLD version even though the code that produces it has since
changed. A version bump is self-certifying: if the version constant differs from the baseline's
pinned value, that's accepted as deliberate and the baseline is silently re-pinned — no separate
refresh flag needed for the normal "I bumped it" workflow. Register `--refresh-content-hash-version-baseline`
in `conftest.py` via `content_hash_version_bump_gate.register_refresh_option`, same as the other
baseline-style checks, for bootstrapping a missing/corrupted baseline only.

```python
from pathlib import Path
from py_ci_shared.content_hash_version_bump_gate import assert_version_bumped_with_content
from myproject.prompt_version import USER_PROMPT_VERSION

_SOURCE_FILES = [
    Path(__file__).resolve().parents[2] / "prompt_builder" / f
    for f in ("word_count.py", "truncation.py", "user_prompt.py")
]

def test_user_prompt_version_bumped_when_prompt_builder_changes():
    assert_version_bumped_with_content(
        files=_SOURCE_FILES,
        version=USER_PROMPT_VERSION,
        baseline_path=Path(__file__).resolve().parent / "_user_prompt_version_baseline.json",
    )
```

## Surviving concurrent-session commits (`safe_precommit`)

Before its hooks run, `pre-commit` takes a repo's unstaged changes out of the working tree (so hooks see
only staged content), and puts them back afterwards: a patch file, `git checkout -- .`, the hooks, `git apply`.
When several git sessions share one working copy (parallel agents, multiple terminals), that loses work:

- Another session saves a file while the hooks run. If the patch then does not apply, `pre-commit` runs
  `git checkout -- .` and tries again, which drops every such edit, also in files the patch never touches.
- Another session saves a file in the moment in which it is taken out or put back, and git writes over it.
- Another session commits or stages a file that has unstaged changes. The patch does not apply at all, every
  unstaged change stays out of the working tree, and a `git push` whose hooks passed fails.
- The run is killed, by the timeout of a tool for example, or a program holds one of the files open (Windows).
- Two runs overlap: one sees the files as the other one left them, and a `git commit -a` made meanwhile lacks the changes.

`py_ci_shared.safe_precommit` is a drop-in `pre-commit` replacement that keeps all of it:

- Changed files are moved to `.git/safe-precommit-unrestored/` and back, never written over, so a save at any moment
  counts. A file nobody touched is the same file afterwards. In a file that was changed meanwhile both changes are kept.
  Where they overlap, the unstaged version is put back, and the other one stays in that directory and is named in a warning.
- A change that fits nothing any more is kept in that directory too, and a banner prints the command that brings it back:
  `python -m py_ci_shared.safe_precommit --restore <patch>`. It merges the change into what is there by then, writes
  conflict markers where both changed the same lines, and leaves the index alone.
- After a killed run, every following run prints that banner until the changes are back or the patch is deleted. Ctrl+C
  waits until they are back.
- A run whose changes are out keeps a second one in the same checkout waiting, for 60 seconds at most, and the second one
  names the files. Only plain `pre-commit` does not know about it.

The commit or push then goes on as its hooks decided. A commit fails, and says why, in two cases:

- A change could not be put back because HEAD or the index moved. After another session's commit git refuses yours anyway
  (`cannot lock ref 'HEAD'`), so run it again; after another session's `git add` it would contain a file that no hook checked.
- `git commit -a` read the working tree while another run had changes out of it, so it would lack them. Commit again when
  that run is done.

As long as nothing conflicts, git adds to your commit whatever another session stages during the hooks, with or without
this wrapper; sessions that need to be safe from that need a worktree each.

One-time per clone, after `pre-commit install`:

```bash
python -m py_ci_shared.install_safe_hook
```

This rewrites the hooks that `pre-commit` generated under `.git/hooks` (`pre-commit`, `pre-push` and every other
stage) to invoke `python -m py_ci_shared.safe_precommit hook-impl ...` instead of `python -mpre_commit hook-impl ...`,
so plain `git commit` and `git push` get the patched behavior automatically, with no wrapper command to remember, and it
works on any machine as soon as `pip install -e ".[dev]"` (or however the consuming repo installs
this package) makes `py_ci_shared` importable in that Python. Idempotent; safe to re-run any time,
including after `pre-commit install` regenerates the hook files (which resets this override).

Re-running `python -m py_ci_shared.install_safe_hook` after each `pre-commit install` (or `pre-commit autoupdate`) is the only maintenance this needs.

## Tools for a shared developer machine

For a machine on which several sessions work and push at the same time. `safe_precommit` (above) protects unstaged changes; these three keep the
heavy hooks and the pushes apart:

- `host_gate_lock` runs one heavy command at a time on the machine, in the order of arrival, and waits until enough memory is free:
  `python -m host_gate_lock --label mypy -- python -m mypy src`. It is a package of its own, so that reinstalling this one never breaks a hook; its
  [README](packages/host_gate_lock/README.md) has the install command. Its options follow its own version number.
- `python -m py_ci_shared.wrap_prepush_hooks CHECKOUT [--write]` puts the heavy pre-push hooks of a repository behind that lock. Without `--write` it
  prints the change. `assert_pre_push_hooks_under_lock(REPO_ROOT / ".pre-commit-config.yaml")` in a meta-test keeps a new hook from being forgotten.
- `python -m py_ci_shared.sync_and_push [--branch NAME]` fetches, merges and pushes, and does so again when somebody else was faster. It never forces,
  resets or stashes, and stops at a conflict (exit 3) or a failed hook (exit 4).

## Checks derived from the 2026-09-02 Flutter audit round

Eleven modules added after a full audit of two Flutter repositories (`polyvocab_app`,
`flutter_app_core`) filed 271 findings, of which 154 turned out to be statically detectable and
only three had been caught by a blocking gate. Each module is one finding class, generalised to
whatever language the repository is written in; the docstring of each names the findings it would
have caught. They are consumed exactly like the checks above -- a `find_*` function returning a
list of problem strings, and an `assert_*` wrapper that imports `pytest` lazily -- so a Dart or
TypeScript repository with no pytest harness can call the `find_*` half from a plain script.

| Module | Answers |
|---|---|
| `sql_verify` | Does PostgreSQL actually accept every SQL statement this project ships? A unit suite drives its loaders through a fake cursor, which accepts any string at all -- so an interpolated projection with a stray comma, or a `WHERE job_uid` against a table keyed on `uid`, ships green. Provides the harness (`dsn_from_env`, `check`, `check_loader`, `run_checks`) and leaves the statement inventory to the consumer. `psycopg2` is imported lazily, so this package stays dependency-free. Run it **pre-push**, with `--skip-without-db` so a checkout with no database can still push. `FragmentMatrix` + `assert_fragment_matrix` (needs the `sql` extra, sqlglot) build every key of a fragment dict into every template it is formatted into, or every key through the application's own builder, and fail on a statement that does not parse, keeps an unfilled `{slot}`, or names a table alias that is out of scope where the fragment lands (an ORDER BY over the inner statement's joins inside a `FROM (<full>) core` wrapper); with pglast installed PostgreSQL's own grammar also parses it, and with a connection it is `PREPARE`d. |
| `sql_function_privileges` | Is a `SECURITY DEFINER` function still executable by every signed-in user? PostgreSQL grants `EXECUTE` to `PUBLIC` by default; on Supabase that is one HTTP call from any session. This is the check that would have caught the round's only P0 (a function that granted the caller a permanent admin plan). Also enforces `SET search_path`. |
| `ci_workflow_paths` | Does a workflow name a `working-directory` or run a script that does not exist? Optionally: is there a top-level `permissions:`, and is every third-party action pinned to a SHA? |
| `hook_hygiene` | Does a git hook skip a missing guard silently, stage files the author did not, decide a verdict by grepping a tool's human-readable output, or run guards CI never runs? |
| `repo_hygiene` | Are generated artefacts tracked, required config files missing, or does a numeric CI gate pass when its input fails to parse? |
| `timezone_honest` | Does non-test code carry a naive `datetime.now()` / `date.today()` (ruff's `DTZ` rules)? What it adds over `ruff check --select DTZ .` is refusing the three ways that command reports clean over code it never read: a directory listed in `[tool.ruff] exclude` that holds Python and is not scanned, a scan path that does not exist (ruff says "All checks passed!" and exits 0), and `force-exclude` silently dropping explicit paths. Allowances are `(path, rule)` mapped to a reason, and a stale one fails. |
| `test_partition_reachability` | Is a declared test tag, Playwright project or standalone script selected by any runner, or does a permanent `test.skip` sit at the top of a spec? |
| `baseline_hygiene` | Does every accepted baseline entry carry a human reason, is any entry stale, and does any contain an absolute path? Also exposes `body_asserts_only_absence_of_crash` for assertion scanners. |
| `import_layering` | Does the layer that exists to be reusable import the product it was extracted from? Rules are `from_glob !-> to_glob`; both relative and `package:` imports resolve to the same repo-relative path. |
| `stale_comment_age` | How old is that TODO? `git blame` decides; an issue reference exempts a line. Also catches commented-out calls. `warn_days=7` (or `find_comments_going_stale`) names comments about to go stale as `StaleCommentAdvisory` warnings, never a failure, even under `-W error`. `python -m py_ci_shared.stale_comment_age --stale-warning-summary REPO ...` counts them per checked-out repo (scope from each repo's gate table) and prints a `stale-comment early warnings: N` total. |
| `arb_checks` | Flutter `.arb` catalogues: key parity, ICU plural per locale's own CLDR categories, a `{count}` outside a plural, informal register (advisory), dead keys. |
| `dart_scanners` | Fifteen structural scanners over Dart source (painters and animations, repaint isolation, hardcoded UI strings, tappable/semantics hygiene, non-directional layout, parse/serialise/catch, provider state, file size, empty catch, source-text tests, import/export cycles, assertion-free tests, timed dismissal, double error reports, unused test seams) and the file listing/reader/pubspec helpers, returning the `{key: description}` shape a repo's own baseline ratchet already consumes. |
| `edge_function_hygiene` | Serverless functions: a catch that answers 200, an uncapped request body, a secret compared with `===`, an IP in a log line, the forgeable first `x-forwarded-for` hop. |
| `guard_population` | Runs each guard's own file-selection command and fails when it matches nothing -- the failure mode where a guard has been passing for weeks without examining a single file. It runs the repository's own `check*.sh` commands through bash, so run it only on code you trust: not on a pull request from a fork under a token or other secrets. |
| `version_tag_currency` | Does the declared version have a tag, is that tag reachable from HEAD, and how many releases behind is a consumer's pin? |
| `mutation_teeth` | Can a test that claims to pin a defect actually FAIL? Mutates the code at token level, runs the tests that claim to cover it, and reports the mutants nothing caught. Runs on a copy of the working tree, caches on the target's transitive import closure, and refuses to report a result when pytest exits for a reason other than pass or fail. |
| `git_changed_lines` | The line ranges a diff actually touched, per file, from `--unified=0` -- so a check can be scoped to the lines a commit changed rather than a whole module. |
| `ci_pin_version_skew` | Does the py-ci-shared version the workflows pin (the trailing `# vX.Y.Z` on the SHA) equal the one installed where the hooks run? Installed older than a pin is always a finding (CI runs newer gates than the hooks); installed newer is one unless `tolerate_ahead=True` says that is deliberate. Also reports a SHA pin with no version comment, workflows that pin different versions, and (with `known_releases`) a pin more than `max_lag` releases behind. It exists because three consumers pinned v1.18.0 while their editable install was 1.21.x, so a widened gate was green locally and red in CI. |
| `pinned_tool_versions` | Do the ruff CI runs, a repo's own `ruff==` pin and the ruff its interpreter has all agree? The CI version is defined once, as `RUFF_VERSION` in `tool_versions`, and `ruff-blocking.yml`, `lint-advisory.yml` and `self-ci.yml` read it at run time instead of each carrying a literal. Wire `python -m py_ci_shared.pinned_tool_versions` as a `language: system` hook ahead of the ruff hook; it names both versions and the fix. It exists because the literal was copied by hand and drifted both ways: one consumer's pin moved ahead of the workflows it calls, others ran a newer interpreter ruff than their pin. |

### Consuming these from a Dart repository

There is no pytest harness in a Flutter repo, but there is already Python on the hook and in CI, so
the whole cost is one script that calls the `find_*` halves and exits non-zero:

```python
# tool/check_shared_scanners.py
from pathlib import Path
from py_ci_shared.sql_function_privileges import find_unlocked_definer_functions
from py_ci_shared.arb_checks import find_plural_problems

REPO = Path(__file__).resolve().parents[1]
problems = find_unlocked_definer_functions(REPO / "supabase" / "migrations")
problems += find_plural_problems({"en": ARB / "app_en.arb", "ru": ARB / "app_ru.arb"})
if problems:
    raise SystemExit("\n".join(problems))
```

Install it the same way the Python consumers do: `pip install "py-ci-shared @ git+https://github.com/fingoldo/py-ci-shared@<sha>"`.

## LLM-output preservation gates

Static checks that an answer the model was asked for, and paid for, is not thrown away. Written for glossum
and autopsia, which store to PostgreSQL and to JSONL/JSON files respectively, so nothing in them assumes
either store. The runtime halves (the attempt archive, the sentinel sweep, the blast-radius diff) live in
`pyutilz.dev`, because they import `pyutilz.llm` or touch a live store.

- `llm_call_archive_gate` -- every paid call goes through the place that keeps its raw answer:
  `find_direct_sdk_calls` (`.messages.create`, `.chat.completions.create`, `.generate_content`),
  `find_unwrapped_providers` (a provider class or an unwrapping factory used outside the wrapping
  factory), `find_generate_calls_without_archive` (a module calling `generate*` that never names the
  archive), and `assert_every_llm_call_is_archived`, which takes an `allowed` file -> reason mapping and
  fails for a stale entry.
- `prompt_field_parity` -- a field a prompt or dict schema asks for is read by something and stored:
  keys from prose fences (`keys_in_source`) and directly from dict schemas (`keys_in_schema`); consumers
  with benchmark/gold modules excluded; run-time keys only through a real accessor; storage as SQL DDL
  plus binds or as a file writer's keys; and the gate's own blind spots as checks (`invisible_keys`,
  `undemonstrated_fields`, `structural_names_prompted`). Baselining is the caller's.
- `save_failure_markers` -- every `<name>_failed` marker a writer emits is fatal per the caller's
  predicate or listed as non-fatal with a reason; stale and wrongly-listed entries fail.
- `dataclass_case_completeness` -- every `@dataclass` matching a name pattern has a test case or an
  exemption with a reason; stale names fail.

## Fail-open handlers in gate code (`fail_open_handlers`)

A gate that keeps a candidate whenever evaluating it raises is switched off for exactly the candidates that fail. `find_fail_open_handlers(files, repo_root)` reports five shapes: an `except` handler whose whole body is one `return` (a literal, a name, or a call) and that logs nothing (`silent_default_return`; a `# best-effort:` marker honours it too), an `except` handler that appends the loop's own element to a kept list (`admit_on_error`), an `except` that returns `True` in a function named like a decision (`gate_returns_true`), a fallback assignment logged only at DEBUG/INFO (`quiet_substitution`, where a `# best-effort: <reason>` comment on the `except` line marks a fallback that cannot change a result), and a reject guarded by `isfinite(x) and x >= thr`, which NaN and inf skip (`finite_guarded_reject`).

```python
from py_ci_shared.fail_open_handlers import assert_no_new_fail_open_handlers

def test_no_new_fail_open_handlers():
    assert_no_new_fail_open_handlers(files=GATE_FILES, repo_root=REPO_ROOT, baseline_path=BASELINE)
```

The baseline is a ratchet keyed `path::function::rule` and counted per key; a key listed `n` times (`key`, `key#2`, ...) accepts `n` findings, and an entry with nothing left to accept fails as stale.

## Assertion shapes that cannot fail (`nondiscriminating_shapes`)

`shape_reasons(func)` returns the slugs a test function exhibits: `wide-literal-range` (`assert 0 < rmse < 100`, literal bounds spanning 20x, or from <= 0 to >= 10; `0 <= p <= 1` is exempt), `envelope-assert` (`pred.min() > 0.5 * y.min()`), `median-roundtrip` (a median absolute error in a round-trip / inverse test) and `late-skip` (a `pytest.skip` after the test computed something, outside an environment probe). `SHAPE_HELP` maps each slug to the fix. The consuming repository chooses the scope and the baseline.
`shape_reasons(func, extra_shapes=["nonempty-only-assert"])` opts into `nonempty-only-assert` (the sole assertion is `len(x) > 0`, `len(x) != 0` or a bare `len(x)`); an unknown slug raises `ValueError`.

## Runtime writes to a module registry (`runtime_registry_mutation`)

A registry filled at import time is rebuilt by every interpreter; an entry added from inside a function exists only in the process that ran it, so a pickled object naming it fails to load anywhere else. `find_runtime_registry_writes(files, repo_root)` reports every function-scope write (`X[k] = v`, `setdefault`, `update`, `pop`, `del`) to a module-level dict whose name contains `REGISTRY`, defined in any scanned file (writes usually go through an import). Helpers used as a module-scope decorator or called in a module-scope statement run at import and are exempt.

```python
from py_ci_shared.runtime_registry_mutation import assert_writes_have_replay

def test_runtime_registry_writes_have_a_replay():
    assert_writes_have_replay(files=SRC_FILES, repo_root=REPO_ROOT, replay_writers={"reregister_plugins": "called from __setstate__"})
```

Each `replay_writers` entry needs a reason (how its entries are replayed on load, or why no pickled object names them); an entry that no longer writes a registry fails as stale.

## Config copies nobody receives (`discarded_model_copy`)

`cfg2 = cfg.model_copy(update={...})` leaves the caller's `cfg` untouched, so a copy that is never returned, stored on an object or container, or passed to a call is an override every later consumer misses. `find_discarded_model_copies(files, repo_root)` reports each such local, following plain aliases (`base = copy; run(base)` counts as used).

```python
from py_ci_shared.discarded_model_copy import assert_no_discarded_model_copy

def test_no_discarded_model_copy():
    assert_no_discarded_model_copy(files=SRC_FILES, repo_root=REPO_ROOT, allowed={})
```

`allowed` maps a function name to the reason its copy is intentionally local; stale and empty-reason entries fail.

## Constructor parameters nothing reads (`unread_init_params`)

A stored-and-never-read `__init__` parameter still appears in `get_params()`, in a repr and in a grid search, so setting it changes nothing and reports nothing. `find_unread_init_params(files, repo_root)` reports each one. A parameter counts as read when the `__init__` body does anything with it beyond a plain store (the attribute may be renamed on the way in: `self._p = p`), or when the attribute it lands in is read anywhere in the scanned files, through any receiver, `getattr(x, "p")` or a string literal (a `get_params` list, a state key) included.

```python
from py_ci_shared.unread_init_params import assert_no_unread_init_params

def test_no_unread_constructor_parameters():
    assert_no_unread_init_params(files=SRC_FILES, repo_root=REPO_ROOT, allowlist={"random_state": "sklearn meta-parameter"})
```

`allowlist` maps a parameter name to the reason it is accepted unread; stale and empty-reason entries fail.

## Env flags and numbers parsed by hand (`env_flag_parsing`)

`not os.environ.get(NAME)` turns the flag on for `NAME=0`; `lower() in {"1","true","yes"}` ignores `on`; `== "1"` ignores everything else. One package carried all three, so an operator who wrote `FLAG=0` got the opposite of what they asked for from one switch and the right answer from the next. `find_hand_parsed_env_flags(files, repo_root, prefixes)` reports every read of a prefixed variable used as a boolean - a truth test, `not`, a comparison with a string literal, or membership in a literal collection - so they can move to one shared `env_flag(name, default)`. Value reads (numbers, paths, backend names) never appear in those contexts and are not reported.

```python
from py_ci_shared.env_flag_parsing import assert_env_flags_use_one_parser

def test_env_flags_go_through_env_flag():
    assert_env_flags_use_one_parser(files=SRC_FILES, repo_root=REPO_ROOT, prefixes=("MYPROJ_",), allowed={})
```

`allowed` maps a variable to the reason it is read directly (a presence test for a numeric override, say); stale and empty-reason entries fail.

Numbers have a check of their own, `assert_env_numbers_answer_a_typo` with the same arguments (`find_env_numbers_without_answer` lists them). `int(os.environ["PORT"])` ends in a `ValueError` that names no variable; `except ValueError: return 4` and `int(raw) if raw.isdigit() else 4` take the default without a word, so a worker limit written as `one` limits nothing. An exception, a log line above debug or a printed line in that branch is an answer.

## getattr fallbacks that contradict the config (`config_getattr_default_parity`)

`getattr(cfg, "field", <literal>)` is read defensively so a duck-typed config still works, and that literal becomes the stand-in's effective default. When it disagrees with the schema's, the setting means two things depending on which object the caller passed: one gate read `reject_on_alpha_drift` as False while the config declared True, so a duck-typed config kept the specs the real one dropped. `find_getattr_default_mismatches(files, repo_root, schema_classes)` reports each such site with both values. Fields no schema declares, required fields, `default_factory` fields and fields two schemas disagree about are skipped, and `receiver_names` / `receiver_suffixes` pick which objects count, so a repository with several configs does not read a shared field name off the wrong one.

```python
from py_ci_shared.config_getattr_default_parity import assert_getattr_defaults_match_schema

def test_getattr_defaults_match_the_config():
    assert_getattr_defaults_match_schema(files=SRC_FILES, repo_root=REPO_ROOT, schema_classes=[MyConfig], allowed={})
```

`allowed` maps a field to the reason its sites may differ; stale and empty-reason entries fail.

## Metrics scored on survivors only (`survivorship_scoring`)

`rmse(y[finite], pred[finite])` measures the model where it produced a number at all, and the rows it dropped are the ones it failed on. The deployed predictor has no such option: it fills them or falls back, so a gate written this way under-rejects the collapse it exists to catch. `find_survivorship_scoring(files, repo_root)` reports every metric call whose two arguments are indexed by the same `isfinite(<prediction>)` mask, unless the enclosing function fills the dropped rows or reports the dropped fraction as part of its verdict. Counting the finite rows to reject below a floor is not a remedy: the survivors are still scored alone.

```python
from py_ci_shared.survivorship_scoring import assert_no_survivorship_scoring

def test_metrics_are_not_scored_on_survivors_only():
    assert_no_survivorship_scoring(files=SRC_FILES, repo_root=REPO_ROOT, allowed={})
```

`allowed` maps `path::function` to the reason that site scores survivors on purpose; stale and empty-reason entries fail.

## Tests that concede a defect and pin it (`conceded_defect_pins`)

A test whose docstring or leading comment concedes the behaviour is wrong - "does not perfectly reconstruct", "is a no-op", "lossy by design", "known defect" - while its body pins that behaviour with exact equality turns the defect into a contract: the fix turns it red and gets reverted. `find_conceded_defect_pins(files, repo_root)` lists them. The same words appear in honest tests (a docstring explaining why a value is lossy while asserting a bound), so this is a reading list with a count ratchet, not a per-site failure. A deliberately pinned defect lives in a test named `test_known_defect_<id>_...`, which the scan accepts.

```python
from py_ci_shared.conceded_defect_pins import find_conceded_defect_pins

def test_conceded_defect_pins_do_not_grow():
    assert len(find_conceded_defect_pins(TEST_FILES, REPO_ROOT)) <= RECORDED_COUNT
```

## Advice in messages must be tested (`printed_advice`)

A log line or error that tells the reader to act - "raise mi_sample_n or lower mi_nbins", "pass it via base_candidates=[...]", "Set drop_invalid_rows=True" - is read only after something went wrong, so advice naming a renamed knob, or one that does not change what it promises, goes unnoticed. `find_printed_advice(files, repo_root)` returns every such message literal passed to a logging call, `warnings.warn`, `print` or an exception, keyed `<path>::<enclosing function>#<n>` so the key survives line moves. Keep a table from each key to the test that follows the advice and observes its effect, and fail on unregistered or stale keys.

```python
from py_ci_shared.printed_advice import find_printed_advice

def test_every_printed_advice_has_a_test():
    assert {a.key for a in find_printed_advice(SOURCE_FILES, REPO_ROOT)} == set(PRINTED_ADVICE_TESTS)
```

## Row selections that lose the index order (`order_losing_filters`)

`frame.iloc[idx]` returns rows in `idx` order; its polars twin written as `mask[idx] = True; frame.filter(mask)` returns them in frame order. The branches agree only while `idx` is sorted, so a shuffled or time-reversed index silently pairs rows with the wrong targets. `find_order_losing_filters(files, repo_root)` flags a function that selects rows positionally (`.iloc[idx]`, `.take(idx)`, `.gather(idx)`) and also by a boolean mask built from that same index (`m[idx] = True`, `np.isin(x, idx)`, `.is_in(idx)`), keyed `path::function::mask`. A mask with no positional twin is not flagged.

```python
from py_ci_shared.order_losing_filters import find_order_losing_filters

def test_no_order_losing_row_filters():
    assert not find_order_losing_filters(SOURCE_FILES, REPO_ROOT)
```

## Arguments a wrapper drops (`kwarg_forwarding`)

Three finders for optional arguments lost between a wrapper and what it wraps, each keyed so a repository can allow-list the deliberate ones with a reason:

- `find_dropped_variant_params(files, root, delegates=...)`: a variant (`fit_stacked` of `fit`, or any pair in `delegates={"path::variant": "path::base"}`) that neither forwards nor `**`-passes an optional parameter of its base.
- `find_available_but_not_passed(files, root, delegates=...)`: a call that omits an optional `None`-default parameter `p` while the caller has a parameter named `p`.
- `find_delegate_state_loss(files, root, methods=...)`: a method that builds `obj = SameClass(...)` and calls `obj.m()` without copying a private attribute that `m` (or anything it calls with the object) reads, that nothing on its path sets, and that some code injects onto the object from outside. Methods bound after the class body (`Cls.m = f`) and functions annotated `self: "Cls"` count as methods.

```python
from py_ci_shared.kwarg_forwarding import find_dropped_variant_params

def test_variants_forward_their_bases_options():
    assert not find_dropped_variant_params(SOURCE_FILES, REPO_ROOT, delegates=DELEGATES)
```

## Numba twins and CUDA launch dtypes (`njit_twin_parity`, `njit_twin_untested`, `launch_dtype_audit`)

Two defect families that a static gate cannot settle alone, each with a runtime helper and, for the first, an inventory gate.

**A pure-Python fallback that rounds differently from its numba kernel** (mlframe 1b56cfb90: the fallback divided by `weights[0]`, the kernel multiplied by `1.0 / weights[0]`, 205 of 400 elements differed). In a test:

```python
from py_ci_shared.njit_twin_parity import assert_njit_twin_parity

def test_kernel_matches_its_python_twin():
    assert_njit_twin_parity(_kernel, lambda rng: (rng.normal(size=400), 0.4), cases=5)           # kernel vs kernel.py_func
    assert_njit_twin_parity(_kernel, lambda rng: (rng.normal(size=400), 0.4), twin=_fallback)     # vs a hand-written fallback
```

Equality is bitwise (NaN equals NaN, `-0.0` differs from `0.0`) over the return value and every array argument after the call; `rtol`/`atol` loosen it where a different summation order is documented. The failure names the case, the seed, the element, both values and their bit patterns. Without numba (or with `NUMBA_DISABLE_JIT=1`, where the kernel is its own twin) the test skips with the reason; it never passes vacuously.

`njit_twin_untested` says where that test is owed, without listing every `@njit` function: a plain function branching on a numba flag while calling a kernel (`njit-flag-fallback-untested`), a kernel with a plainly named twin in its module (`njit-twin-name-untested`), one name defined with and without `@njit` (`njit-redefined-twin-untested`), or a def marked `# parity-test:` (`njit-parity-marker-untested`). A test file is evidence when it reaches the kernel through `py_func` or the helper, toggles the flag by name, or names both twins. `# parity-ok: <reason>` waives one def. Typical call: `assert_njit_twin_untested("src", tests_root="tests", baseline_path=...)`.

**A buffer of the wrong element type bound to a CUDA pointer** (mlframe 6e2cc9c97: `const double*` over float32 operands, then `Fatal Python error: Aborted` kernels later). `cuda_kernel_pointer_types` flags the declaration; for a `{REAL}`-templated kernel the declaration is fine and the defect is the launch. `launch_dtype_audit` checks the launch:

```python
from py_ci_shared.launch_dtype_audit import assert_launch_dtypes, audited_kernel

assert_launch_dtypes(SRC, "row_argmax", (x32, out, np.int32(n)), defines={"REAL": "float"})   # no kernel needed
kernel = audited_kernel(cp.RawKernel(code, "row_argmax"), SRC, "row_argmax", {"REAL": "float"})  # refuses a bad launch
```

`python -m py_ci_shared.launch_dtype_audit script.py` runs a script with `cupy.RawKernel`/`RawModule` replaced by auditing twins and exits 1 on a mismatch. Nothing here imports cupy or numpy at import time, so the helper's own tests use fake kernels and arrays on every runner; py-ci-shared needs no GPU leg for it. A consumer that has a GPU job runs its real launches through `audited_kernel` or `audit_cupy()` there.

## Using the shared ruff config

Ruff natively supports `extend = "<path>"` pointing at another ruff config file — a real merge (select/ignore/per-file-ignores/pep8-naming all combine), not copy-paste. Since 1.17.0 both configs also ship inside the installed package: `py-ci-shared config-path ruff-base` prints the real path, so `export PY_CI_SHARED_DIR="$(dirname "$(dirname "$(py-ci-shared config-path ruff-base)")")"` (the package directory, which holds `configs/`) works without a clone. Ruff needs a real filesystem path, resolved at ruff-invocation time, and it DOES expand `~` and environment variables in that path (docs.astral.sh/ruff/settings), so consuming repos point at an env var instead of a fixed relative location:

```toml
# consuming repo's pyproject.toml
[tool.ruff]
extend = "$PY_CI_SHARED_DIR/configs/ruff-base.toml"
target-version = "py39"          # each repo's own minimum-Python floor
exclude = [...]                  # each repo's own dir excludes

[tool.ruff.lint]
extend-select = [...]            # optional: rules on TOP of the shared select
extend-ignore = [...]            # optional: rules ignored on TOP of the shared ignore

[tool.ruff.lint.per-file-ignores]
"src/<pkg>/**" = [...]           # each repo's own path-specific ignores (these MERGE with the base)

[tool.ruff.lint.mccabe]
max-complexity = <N>             # each repo's OWN measured threshold -- never copy another repo's number
```

`PY_CI_SHARED_DIR` just needs to point at SOME real `py-ci-shared` checkout — it no longer has to be a sibling of the consuming repo (that was the prior convention through 2026-07-22; a repo move or an unusual checkout layout would silently break the relative path). Clone this repo anywhere and point the var at it:

```bash
git clone https://github.com/fingoldo/py-ci-shared.git ~/dev/py-ci-shared
```

Then set `PY_CI_SHARED_DIR` **persistently at the OS/user level**, not just in a shell rc file — a GUI-launched editor (VS Code opened from the Dock/Start Menu rather than `code .` from a terminal) doesn't always inherit shell-only exports, especially on macOS, and would silently lint against the unmerged base config instead of the full ruleset. Either do it by hand (`setx PY_CI_SHARED_DIR <path>` on Windows; a `launchctl setenv` + LaunchAgent plist on macOS; a `~/.config/environment.d/*.conf` entry on Linux) or run the bundled helper once, which does the OS-appropriate thing for you:

```bash
pip install -e ~/dev/py-ci-shared
python -m py_ci_shared.setup_env
```

Restart your terminal/IDE afterward so the new value is picked up.

CI resolves `PY_CI_SHARED_DIR` itself — see `ruff-blocking.yml` / `lint-advisory.yml`'s "Resolve PY_CI_SHARED_DIR" step, which fetches this repo at the `py-ci-shared-ref` input (default: the release the workflow file belongs to; see [Pinning and releases](#pinning-and-releases)) and fails, with no fallback to `master`, when that ref cannot be fetched — a calling repo's own workflow doesn't need to do anything extra.

**CRITICAL:** never invoke ruff with `--select <subset>` in a blocking gate — it REPLACES the effective rule set instead of narrowing the extended config, silently dropping the whole shared ignore list and breaking RUF100's own "is this noqa still needed" determination. Always use `--ignore <code>` to ADD to the resolved ignore list. See `configs/ruff-base.toml`'s header comment and the `mlframe`/`pyutilz` `CLAUDE.md` files for the incident this rule postdates (2026-07-09).

## Worktree hygiene report (`worktree_hygiene`)

Reports which linked worktrees, leftover directories and local branches hold nothing that is not already
somewhere durable, and which still carry unsaved work. Reports only: it never removes anything.

```
python -m py_ci_shared.worktree_hygiene /path/to/repo           # text
python -m py_ci_shared.worktree_hygiene /path/to/repo --json    # machine-readable
```

A multi-session project accumulates worktrees faster than anyone retires them. Measured 2026-09-15 across
eight repos here: ~200 worktrees and ~100 local branches were removable, and six directories under
`mlframe/.claude/worktrees` each still held a 100 MB copy of the tree while appearing in no git listing at
all, because the registration was already gone.

The verdict per path answers "does this hold anything not already saved", which is three questions, not one:

* **Identical upstream.** Landing a file copies it; the original stays behind and reads as dirty forever.
  Both line-ending spellings are compared, or a byte comparison lies on Windows.
* **Committed at some point.** A copy left on an old commit differs from today's default branch in thousands
  of files while holding nothing new: every blob is reachable from some ref. This is what separates a stale
  copy from unsaved work, and it is the check a human skips.
* **Neither** -- real uncommitted work. Reported as `REVIEW` with the paths as evidence, never as removable.

A deletion is not unsaved work (what it removes is still in the ref), and a worktree whose HEAD no remote
branch contains is `REVIEW` even when its working tree is clean. Dot-directories beside the worktrees are
left alone: a shared tool cache lives there on purpose (`.mlframe_mypy_cache_shared`).

An unregistered directory is judged by walking its files, not by asking git: `git -C` inside one resolves to
the enclosing repository and answers about that instead, reporting the directory clean whatever it holds.

## Keeping this repo in sync with consumers

`configs/consumers.toml` lists every consumer (owner/repo, branch, private, corpus). Three scheduled workflows read it:

- `consumer-pins.yml` (daily): shallow-clones each consumer and runs `adoption_matrix --resolve-in . --allow-behind 2`,
  failing on disagreeing or moving pins, pins more than 2 releases behind the latest published release ("N releases behind vX.Y.Z";
  1 or 2 behind shows in the matrix but is tolerated) and silent skips. The matrix is in the job summary
  and the `adoption-matrix` artifact. Private repos need the `CONSUMER_READ_TOKEN` secret (a fine-grained token with
  contents: read on them); without it the job fails, unless it is started by hand with `allow-skipped-private`.
- `ci-health.yml` (daily): `python -m py_ci_shared.ci_health` reads each consumer's GitHub Actions runs on its CI
  branch (plus scheduled runs) and reports, per workflow, how many days it has been continuously red: since the first
  failure after its last success, cancelled and skipped runs not counting. A workflow red for more than
  `--max-red-days` (default 2) fails the job. A run whose jobs never started because the account's payment failed or
  its spending limit was hit is reported as `billing`, separately, and does not fail it. Public repos are read with
  the run's `GITHUB_TOKEN`; private ones need `CONSUMER_READ_TOKEN` to also grant actions: read, else they are
  a red row and the job fails. The table is in the job summary and the `ci-health` artifact.
- `corpus-drift.yml` (nightly): `python -m py_ci_shared.corpus_drift` runs every corpus-bindable `find_*` over the
  `corpus = true` repos and compares the counts with the last successful run's snapshot artifact. It fails when a
  count grows by more than 20% and more than 5, drops to zero, or a finder starts to raise; run it by hand with
  `accept: true` to take a reviewed change as the new baseline.


A weekly scheduled workflow (`config-drift-check.yml`, running `py_ci_shared.config_drift_check`) fetches both consumer repos' `pyproject.toml` and reports (informationally, never failing the run) any divergence in their `[tool.ruff]`/`[tool.mypy]` fields that are meant to stay in sync — trigger it on demand via `workflow_dispatch`. It does not replace opening a matching PR when you change something here that consuming repos should also pick up — `git grep py-ci-shared` in each consumer finds every reference point.
