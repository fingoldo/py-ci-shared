"""Fail when a repo's ruff pin, or the ruff its interpreter runs, differs from the shared version.

A consumer's blocking ruff hook is ``language: system``: pre-commit builds no isolated environment, so
``ruff`` resolves to whatever the interpreter has, not to the pin in ``pyproject.toml``, and not to what
the shared ``ruff-blocking.yml`` runs on CI. Ruff adds rules to already-selected families between
releases, so a local ``All checks passed!`` on a different version is not evidence that CI will agree.

Three things must match: the version py-ci-shared's workflows run (:data:`py_ci_shared.tool_versions.RUFF_VERSION`),
the repo's exact ``ruff==`` pin, and ``python -m ruff --version``. Wire it ahead of the ruff hook::

    - id: pinned-tool-versions
      entry: python -m py_ci_shared.pinned_tool_versions
      language: system
      pass_filenames: false
      always_run: true

Exit codes: 0 when all three agree; 1 otherwise, one line per problem naming both versions and the fix.
"""

from __future__ import annotations

import argparse
import logging
import re
import subprocess  # nosec B404 - runs `python -m <tool> --version` with a fixed argv, no shell
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Callable, Optional

from py_ci_shared._toml_compat import tomllib
from py_ci_shared.tool_versions import RUFF_VERSION
from ._core.documents import yaml_of
from ._core.documents import toml_of

__all__ = ["TOOLS", "find_problems", "installed_version", "main", "pinned_version", "precommit_ruff_revs"]

logger = logging.getLogger(__name__)

#: tool -> (module run as ``python -m``, distribution name in the pin, version the shared workflows run)
TOOLS: dict[str, tuple[str, str, str]] = {"ruff": ("ruff", "ruff", RUFF_VERSION)}


def _requirement_pin(requirement: str, dist: str) -> Optional[str]:
    """The exact version ``<dist>[extras] == <version>`` pins (PEP 503 name match, spaces allowed), or None."""
    name = "[-_.]+".join(re.escape(part) for part in re.split(r"[-_.]+", dist))
    match = re.match(r"\s*" + name + r"\s*(?:\[[^\]]*\])?\s*===?\s*([0-9][^;,\s\"']*)", requirement, re.IGNORECASE)
    return match.group(1) if match else None


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def pinned_version(pyproject_text: str, dist: str) -> Optional[str]:
    """The exact version of a ``<dist>==<version>`` requirement in ``pyproject_text``, or None.

    The text is parsed as TOML and every string value is read as a requirement (dependencies, optional
    dependencies, dependency groups, tool tables), so single quotes, extras and spaces around ``==`` all count and
    a pin mentioned in a comment does not. A fragment that is not valid TOML is read string by string instead.
    """
    try:
        candidates: Iterable[str] = list(_strings(toml_of(pyproject_text)))
    except tomllib.TOMLDecodeError:
        candidates = [a or b for a, b in re.findall(r'"([^"\n]*)"|\'([^\'\n]*)\'', pyproject_text)]
    for requirement in candidates:
        pin = _requirement_pin(requirement, dist)
        if pin is not None:
            return pin
    return None


def installed_version(module: str) -> Optional[str]:
    """The last token of ``python -m <module> --version``, or None when it cannot run."""
    try:
        out = subprocess.run(  # nosec B603 - fixed argv (sys.executable plus literal flags), shell=False
            [sys.executable, "-m", module, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=60
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("could not run tool for its version: %s", type(exc).__name__)
        return None
    if out.returncode != 0:
        return None
    tokens = (out.stdout or out.stderr).split()
    return tokens[-1] if tokens else None


_RUFF_PRE_COMMIT_URL = re.compile(r"^(?:https?://|git@)github\.com[/:]astral-sh/ruff-pre-commit(?:\.git)?/?$", re.IGNORECASE)


def precommit_ruff_revs(precommit_text: str) -> list[str]:
    """Every ``rev:`` of an ``astral-sh/ruff-pre-commit`` repo in a ``.pre-commit-config.yaml``.

    Hooks from that repo run the ruff their ``rev`` names, in pre-commit's own environment -- a third
    copy of the version, besides the pin and the interpreter, that can drift from CI. The file is parsed as
    YAML, so key order, quoting, flow style and a ``.git`` suffix on the URL do not matter. Raises ``ValueError``
    on text that is not valid YAML: an unreadable config is not one without ruff.
    """
    import yaml

    if not precommit_text.strip():
        return []
    try:
        data = yaml_of(precommit_text)
    except yaml.YAMLError as exc:
        raise ValueError(f".pre-commit-config.yaml is not valid YAML: {exc}") from exc
    repos = data.get("repos", []) if isinstance(data, dict) else []
    revs: list[str] = []
    for repo in repos if isinstance(repos, list) else []:
        if isinstance(repo, dict) and _RUFF_PRE_COMMIT_URL.match(str(repo.get("repo", "")).strip()) and repo.get("rev") is not None:
            rev = str(repo["rev"]).strip()
            if _FULL_SHA.fullmatch(rev):
                # A commit SHA is pinned for immutability; the release it is must be named in a ``# vX.Y.Z`` comment on the same line.
                # YAML drops comments, so the version is read from the text. Without it the rev is reported as unversioned.
                named = _sha_comment_pattern(rev).search(precommit_text)
                revs.append(named.group(1) if named else f"sha:{rev}")
            else:
                revs.append(rev[1:] if rev[:1] in ("v", "V") else rev)
    return revs


_FULL_SHA = re.compile(r"[0-9a-f]{40}")


def _sha_comment_pattern(rev: str) -> "re.Pattern[str]":
    """Pattern for the ``# vX.Y.Z`` comment that names the release of the commit ``rev`` in a pre-commit config."""
    return re.compile(re.escape(rev) + r"[ \t]+#[ \t]*v(\d+(?:\.\d+)*)")


def find_problems(
    pyproject_text: str,
    installed: Callable[[str], Optional[str]] = installed_version,
    precommit_text: str = "",
) -> list[str]:
    """One message per disagreement between the shared version, the repo's pin, the installed tool and
    any ``ruff-pre-commit`` rev."""
    problems: list[str] = [
        (
            f"ruff: .pre-commit-config.yaml pins astral-sh/ruff-pre-commit to a commit SHA with no '# v{RUFF_VERSION}' comment naming its release"
            if rev.startswith("sha:")
            else f"ruff: .pre-commit-config.yaml runs astral-sh/ruff-pre-commit at v{rev} while py-ci-shared's "
            f"workflows run {RUFF_VERSION}. Set its rev to v{RUFF_VERSION}"
        )
        for rev in precommit_ruff_revs(precommit_text)
        if rev != RUFF_VERSION
    ]
    for name, (module, dist, shared) in TOOLS.items():
        pin = pinned_version(pyproject_text, dist)
        if pin is None:
            problems.append(f"{name}: pyproject.toml has no exact pin; add {dist}=={shared}, the version py-ci-shared's workflows run")
        elif pin != shared:
            problems.append(
                f"{name}: pyproject.toml pins {pin} while py-ci-shared's workflows run {shared}. Set the pin to "
                f"{dist}=={shared}, or change RUFF_VERSION in py-ci-shared's tool_versions.py first"
            )
        have = installed(module)
        if have is None:
            problems.append(f"{name}: not runnable as `python -m {module}` in this interpreter; pip install {dist}=={shared}")
        elif have != shared:
            problems.append(
                f"{name}: this interpreter has {have} while CI runs {shared}; the blocking hook is language: system, "
                f"so a local pass is measured on {have}. Fix: pip install {dist}=={shared}"
            )
    return problems


def main(argv: Optional[list[str]] = None) -> int:
    """Check ``--pyproject`` (default ``./pyproject.toml``) and print each problem."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pyproject", default="pyproject.toml", help="the consuming repo's pyproject.toml")
    parser.add_argument("--precommit", default=".pre-commit-config.yaml", help="checked for ruff-pre-commit revs when it exists")
    args = parser.parse_args(argv)
    precommit = Path(args.precommit)
    try:
        problems = find_problems(
            Path(args.pyproject).read_text(encoding="utf-8-sig"),
            precommit_text=precommit.read_text(encoding="utf-8-sig") if precommit.is_file() else "",
        )
    except ValueError as exc:
        problems = [str(exc)]
    for problem in problems:
        print("pinned-tool-version mismatch: " + problem)
    return 1 if problems else 0


if __name__ == "__main__":
    from ._core.console import safe_stdio

    safe_stdio()
    sys.exit(main())
