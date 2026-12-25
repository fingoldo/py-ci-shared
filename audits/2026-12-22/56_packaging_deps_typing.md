# 56 packaging_deps_typing: round 2026-12-22 (U)

Commit audited: `9c77ed4` (v1.23.27). New dimension. Scope: `pyproject.toml`, `packages/host_gate_lock/`, `.github/constraints/`, tool pins, ruff,
black and mypy verdicts with the versions of `tool_versions.py`, and whether the local hooks that should hold those verdicts run at all.

Method: `uvx ruff@0.16.10 check`, `uvx black==26.5.1 --check`, `python -m mypy src/py_ci_shared` (mypy 2.1.0, a cache outside the repo); both
wheels built with `uv build` from a `git archive` of HEAD and their file lists compared with the tracked tree.

Not covered: an install on Python 3.9 to 3.15 (the CI matrix does it), the licences of the dependencies, the age of the pinned versions.

## 56-U1 (P1) v1.23.27 was tagged with a module that fails the repo's own blocking ruff and mypy checks
- **Evidence:** the module is `src/py_ci_shared/cuda_hw_tuned_literals.py`, added by 5863bb2 on 2026-12-22.
  - `uvx ruff@0.16.10 check`: `UP035 Import from collections.abc instead: Iterator --> src\py_ci_shared\cuda_hw_tuned_literals.py:37:1`. It is the
    only error left under `--ignore C901`, which is what `self-ci.yml:147` and the pre-commit hook run.
  - `python -m mypy src/py_ci_shared`: `Found 5 errors in 1 file (checked 468 source files)`: `"AST" has no attribute "lineno"` at lines 168, 183
    and 233, `Argument 1 to "unparse_stable" has incompatible type "AST | None"` at 233, `Incompatible types in assignment` at 270.
- **Impact:** self-ci of the release commit is red (run 50954872477; the ruff-blocking integration jobs are among the failed jobs). The Release
  run's `verify` job waits for a green self-ci, so the tag cannot pass it. Dimension 46 covers the release consequences.
- **Proposed fix:** import `Iterator` from `collections.abc`; type the roots as `ast.stmt` or `ast.expr`, which have `lineno`; narrow
  `value` before `unparse_stable`. No behaviour change.
- **Verdict (skeptic):** CONFIRMED, P1. The facts hold. Three details are missing or wrong. (1) CI shows only the ruff error; the mypy step was skipped, so a ruff-only fix would make the next self-ci red on mypy. (2) The release guard worked: nothing was published and v1 did not move, so @v1 consumers are not affected; the cost is a dead tag and a red master. (3) The ruff and release half is the same defect as 46-U1 (P1); count it once. The mypy half is new here. Fix note: The import change is right. The typing advice is wrong as written: `_units` also yields `ast.arguments` and `ast.withitem`, which are neither stmt nor expr. I tried it on scratch copies through mypy --shadow-file. Annotating the roots as `ast.stmt | ast.expr` leaves 4 mypy errors, one of them new, at the yield. Also narrowing the isinstance in `_units` to (stmt, expr) leaves 3 errors and silently loses findings: on a 3-case sample (`def f(n, limit=49152)`, a `props.get("MultiProcessorCount", 84)` default argument, `with open_pool(49152)`) the current gate reports 3 and the narrowed one 0. A version that passed mypy and ruff 0.16.10 and kept all 3 findings: leave the roots as ast.AST; add `isinstance(root, ast.stmt)` to the conditions before lines 168 and 233, plus `value is not None` at 233; add `isinstance(sub, ast.expr)` before 183; use a separate loop variable name at 270. Only the 3-case sample was compared, not the gate's test file. The tag is never moved, so the fix ships as a new version.
- **Disposition:** RESOLVED in 7f62754. Fixed as described. The tag v1.23.27 was never published and stays where it is; the fix ships as 1.23.28.

## 56-U2 (P2) nothing notices a clone in which the hooks were never installed, and this clone is one
- **Evidence:** `.git/hooks` of the main checkout holds only the 14 `*.sample` files, and `core.hooksPath` is not set (`git config` exits 1). The
  reflog shows that the six commits from 5863bb2 to 9c77ed4 ("Prepare 1.23.27") were made in this clone on 2026-12-22. The two errors of 56-U1 are
  what the hooks `ruff-blocking` (pre-commit) and `mypy-blocking` (pre-push) exist to stop. CLAUDE.md says "Install the hooks once per clone", and
  `git grep -E "hooks/pre-(push|commit)|hooks_installed" -- src tests` finds no check that somebody did.
- **Impact:** every local check in `.pre-commit-config.yaml` is silently off. CLAUDE.md names the hooks as one of the two safety nets when Actions is down.
- **Alternative reading:** a commit made with `--no-verify`, or a push from another clone, would also skip the hooks. It does not change the evidence:
  this clone has no hook to skip.
- **Proposed fix:** a small library check (`hooks_installed`): for each stage that the hooks of `.pre-commit-config.yaml` use, the hook file must exist
  in the directory `git rev-parse --git-path hooks` gives. Call it from `release_guard.py prepare` and from `run-all`, as a warning that names the
  command, and skip it under CI. No red consumer: it is opt-in there.
- **Verdict (skeptic):** PARTLY, P2. No hook has been installed in this clone since it was created, so the ruff and mypy hooks could not run for the commits of 1.23.27. This was already noted under 25-F6 and never done. A manual check exists (`install_safe_hook --check`), but nothing runs it, it ignores the pre-push stage, and from the command line it does not check at all (see missed). `hook_attestation` also exists and is not enabled here. Fix note: First step: install the hooks in this clone (owner action), together with host_gate_lock (56-U3), otherwise every pre-push hook fails. Then extend and repair the existing `install_safe_hook --check` to cover each stage in use, instead of adding a second module. Calling it from `release_guard.py prepare` needs a CI skip, because release.yml:94 runs `prepare --check` in a runner with no hooks; the script imports only the stdlib, so keep the check stdlib-only or run it as a subprocess. In `run-all` it must stay a warning: consumers with their own hooksPath, or with only some stages installed on purpose, would otherwise turn red.
- **Disposition:** RESOLVED in 06bfe69. `setup_env`, `prepare` and `run-all` outside CI say so. Installing them in the main clone is left to the owner.

## 56-U3 (P3) the documented setup of a clone does not install the package that all six pre-push hooks start with
- **Evidence:** `.pre-commit-config.yaml` lines 73, 80, 87, 95, 108 and 119 run `python -m host_gate_lock ...`. That top-level module comes only from
  `packages/host_gate_lock` (`python -c "import host_gate_lock; print(host_gate_lock.__file__)"` prints `...\packages\host_gate_lock\host_gate_lock.py`).
  CLAUDE.md "Before pushing" says `python -m pip install -e .` and the two hook commands; `git grep host_gate_lock -- CLAUDE.md README.md pyproject.toml`
  finds nothing. The install command is only in `packages/host_gate_lock/README.md:8`.
- **Impact:** a contributor who follows CLAUDE.md gets `No module named host_gate_lock` from every pre-push hook. Read, not run in a fresh environment.
- **Proposed fix:** add `python -m pip install -e packages/host_gate_lock` to the setup line in CLAUDE.md, and hold it with a test: every `python -m X`
  in `.pre-commit-config.yaml` that is a package under `packages/` is named in the setup section.
- **Verdict (skeptic):** CONFIRMED, P3. Holds. Two additions. `py_ci_shared.sync_and_push` detects this exact error and installs the package when PY_CI_SHARED_DIR is set, or prints the install command, but CLAUDE.md and README do not name that tool, so a plain `git push` gets no remedy. The setup line has a wider gap: `pip install -e .` installs only PyYAML (and tomli before 3.11), so pre_commit, ruff, black, pytest and xdist, which the hooks also need, come only with `.[dev]`; mypy is in neither (see missed). Fix note: Document it as `python -m pip install -e ".[dev]"` plus `python -m pip install -e packages/host_gate_lock` plus mypy at the pinned version. Do not switch the hooks back to `python -m py_ci_shared.host_gate_lock`: commit 6781c73 moved away from that form on purpose, because other sessions reinstall older py-ci-shared versions into the shared interpreter. The proposed test is fine but would cover only packages under packages/; it would miss mypy.
- **Disposition:** RESOLVED in 5d15a0d. The setup names both packages, and tests/test_hook_environment.py compares it with what the hooks start.

## Considered and not raised
- black would reformat 207 files: by design. `black-filtered` drops pure line-wrap changes, and its CI job is green on this commit.
- ruff C901 in `.github/scripts/release_local.py:278` and `scripts/bench_repo_symbols.py:152,270`: CI and the hook pass `--ignore C901`; complexity is
  held by the `complexity_ratchet` gate, whose `files` are `src` and `tests`.
- Wheel contents: `py_ci_shared-1.23.27` holds every tracked file of `src/`, with `registry.toml`, `py.typed` and both ruff configs. `host_gate_lock-1.0.0`
  holds both modules. The two copies of `host_gate_lock.py` are identical, and `tests/test_host_gate_lock_package.py` covers them.
- Tool pins: `ruff`, `black` and `mypy` in `.github/constraints/dev.txt` equal `tool_versions.py`.

## Defects the skeptic found while verifying

## 56-U4 (P1) `python -m py_ci_shared.install_safe_hook --check` ignores the flag and patches the hook, then exits 0 (47-T4 and 52-R11 do not hold from the command line)
- **Evidence:** src/py_ci_shared/install_safe_hook.py:142-166 (main and the __main__ block); console script pyproject.toml:98; manifest hook .pre-commit-hooks.yaml:71-80; README.md:38. `main(argv=None)` compares `argv == ["--check"]` but never reads sys.argv, and both `raise SystemExit(main())` and the console script call it without arguments. In a scratch git repo with an unpatched .git/hooks/pre-commit containing `exec python -mpre_commit`, running `python -m py_ci_shared.install_safe_hook --check` printed `Patched ...pre-commit: python -mpre_commit -> python -m py_ci_shared.safe_precommit`, rc=0, and the file was changed. `--bogus` also ran the default action with rc=0, although 52-R11 says stray arguments exit 2. The tests call `main(["--check"])` and `main(["--force"])` in process, so they pass. Effect: the documented read-only check modifies the clone and reports success for a hook that was not patched. Fix: `argv = sys.argv[1:] if argv is None else argv`, plus a subprocess test. BEHAVIOUR CHANGE: the manual manifest hook will start to fail on unpatched clones, as documented. Disclosure: I also ran `--check` once in the main checkout before I knew this. It took the patch path but wrote nothing, because no pre-commit hook exists there: rc=1, .git/hooks mtime and contents unchanged.
- **Disposition:** RESOLVED in 06bfe69. `--check` only looks. An unknown option is an error.

## 56-U5 (P2) `setup_env` has the same ignored-argument defect: a stray argument on the command line still changes the user's environment
- **Evidence:** src/py_ci_shared/setup_env.py:163-167 and its __main__ block. Read, not run, because it writes a persistent user environment variable. `main(argv=None)` refuses arguments only `if argv:`, never reads sys.argv, and the module ends with `raise SystemExit(main())`. So `python -m py_ci_shared.setup_env --help` would persist PY_CI_SHARED_DIR instead of exiting 2 as 52-R11 claims. An AST search of src/py_ci_shared for a `main` with a parameter that neither reads sys.argv nor passes it to a parse call found only this module, install_safe_hook, and config_drift_check (whose parameter is `consumers`, not argv).
- **Disposition:** RESOLVED in 06bfe69. Same for `setup_env`.

## 56-U6 (P3) mypy is in no extra of pyproject.toml, so the three pre-push mypy hooks fail after the documented setup
- **Evidence:** pyproject.toml [project.optional-dependencies]; .pre-commit-config.yaml:5, 73, 80, 87. Parsing pyproject.toml with tomllib shows no optional-dependency group that contains mypy, and the runtime dependencies are only tomli and PyYAML. .github/constraints/dev.txt pins mypy==2.1.0, but it is a constraints file and installs nothing. The hook config says at line 5 that the hooks use this checkout's interpreter 'and its [dev] extras', and three hooks run `python -m mypy`. Whether a [dev] dependency pulls mypy in transitively was not checked. Fix: add `mypy==2.1.0` to [dev] and hold it equal to tool_versions.MYPY_VERSION, as is done for ruff.
- **Disposition:** RESOLVED in 5d15a0d. mypy is in `[dev]`, at the version that CI pins.
