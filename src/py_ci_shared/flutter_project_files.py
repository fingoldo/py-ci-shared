"""No unused development dependency, and no colour, orientation or description left over from the template of ``flutter create``.

Reported:

* a ``dev_dependencies`` entry that nothing imports, includes, configures or runs. Every upgrade has to solve for it;
* ``web/manifest.json`` with the blue of the template (``#0175C2``), or with a ``theme_color`` that no ``theme-color`` of
  ``web/index.html`` has: the bar of an installed app then has another colour than the page;
* an ``orientation`` other than ``any`` in the manifest. It turns the installed app on a tablet, and the template sets it;
* the description of the template, ``A new Flutter project.``, in ``pubspec.yaml``, the manifest or the page.

An entry counts as used when a Dart file or an options file names ``package:<name>/``, when ``analysis_options.yaml``,
``build.yaml``, ``dart_test.yaml``, a script, a hook or a workflow has its name, or when it has a section in ``pubspec.yaml`` or a
file ``<name>.yaml``. A package that brings a builder is used when ``build_runner`` is there. Packages of the SDK are left alone,
and ``dependencies`` too: a direct one that nothing imports can be there to hold a version. A package that others depend on makes
all of them solve for it, so with *held_versions*, a reason for each entry that only holds a version, those are read as well: what no
file under ``lib/`` imports is a finding. An empty mapping says that there is none.

*used_elsewhere* names an entry that is used in a way not listed here, with the reason. *orientation_lock* is the reason why
the app locks its orientation.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Optional, Union

from ._core import Finding, ParsedFile, ScanResult, SourceProblem, iter_files, read_text_if_not_binary, relative_posix
from ._core.outcome import add_note
from ._gate_run import enforce_findings
from .comment_repo_paths import _EMPTY_TREE
from ._core.visit_cache import facts_of_files
from ._core.documents import yaml_of

__all__ = ["REFRESH_FLAG", "assert_flutter_project_files", "find_flutter_project_file_problems"]

GATE = "flutter_project_files"
REFRESH_FLAG = "--refresh-flutter-project-files-baseline"
RULE_UNUSED = "unused-dev-dependency"
RULE_DEPENDENCY = "unused-dependency"
RULE_COLOUR = "manifest-colour"
RULE_ORIENTATION = "manifest-orientation"
RULE_TEMPLATE = "template-description"
_TEMPLATE_BLUE = "#0175c2"
_TEMPLATE_TEXT = "a new flutter project"
_NAMED_IN = ("analysis_options*.yaml", "build.yaml", "dart_test.yaml", "*.sh", "*.ps1", "*.bat", "*.py", "*.yml", "Makefile", "justfile", "melos.yaml")
_HOOKS = (".githooks/", ".husky/", "hooks/")
_BRINGS_A_BUILDER = re.compile(r"\w+_(?:generator|builder|serializable|dev)|freezed|mockito")
_META = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_CONTENT = re.compile(r"\bcontent\s*=\s*[\"']([^\"']*)", re.IGNORECASE)


def _line_of(text: str, pattern: str) -> int:
    m = re.search(pattern, text, re.MULTILINE)
    return text.count("\n", 0, m.start()) + 1 if m else 1


def _imported(files: list[Path], packages: "tuple[str, ...]", root: Path) -> set[str]:
    """Those of *packages* that one of *files* imports."""

    def of_file(path: Path) -> "tuple[str, ...]":
        text = read_text_if_not_binary(path) or ""
        return tuple(name for name in packages if f"package:{name}/" in text)

    return set().union(*facts_of_files(files, of_file, root))


def _named(packages: "tuple[str, ...]", root: Path, use_git: Optional[bool]) -> set[str]:
    """Those of *packages* that a script, a hook or the settings of a tool name outside of a comment."""

    def of_file(path: Path) -> "tuple[str, ...]":
        text = "\n".join(line for line in (read_text_if_not_binary(path) or "").splitlines() if not line.lstrip().startswith("#"))
        return tuple(name for name in packages if re.search(rf"(?<![\w-]){name}(?![\w-])", text))

    files = [
        path
        for path in iter_files(root, ("*",), use_git=use_git)
        if any(path.match(p) for p in _NAMED_IN) or ("." not in path.name and relative_posix(path, root).startswith(_HOOKS))
    ]
    return set().union(*facts_of_files(files, of_file, root))


def _unused(root: Path, spec: Mapping[str, Any], text: str, known: Mapping[str, str], use_git: Optional[bool]) -> Iterator[Finding]:
    declared = spec.get("dev_dependencies") or {}
    packages = tuple(map(str, declared))
    used = _imported(iter_files(root, ("*.dart", "analysis_options*.yaml"), use_git=use_git), packages, root) | _named(packages, root, use_git)
    for name, version in declared.items():
        if (isinstance(version, dict) and "sdk" in version) or known.get(name, "").strip():
            continue
        if str(name) in used:
            continue
        if name in spec or (root / f"{name}.yaml").is_file() or ("build_runner" in declared and _BRINGS_A_BUILDER.fullmatch(name)):
            continue
        line = _line_of(text, rf"^\s+{re.escape(name)}\s*:")
        yield Finding("pubspec.yaml", line, RULE_UNUSED, f"{name} is imported, included, configured and run nowhere", key=f"{RULE_UNUSED}::{name}")


def _not_imported(root: Path, spec: Mapping[str, Any], text: str, held: Mapping[str, str], use_git: Optional[bool]) -> Iterator[Finding]:
    declared = tuple(map(str, spec.get("dependencies") or {}))
    imported = _imported(iter_files(root / "lib", ("*.dart",), use_git=use_git), declared, root)
    for name in declared:
        if name != "flutter" and name not in imported and not held.get(name, "").strip():
            line = _line_of(text, rf"^\s+{re.escape(name)}\s*:")
            yield Finding("pubspec.yaml", line, RULE_DEPENDENCY, f"no file under lib/ imports {name}", key=f"{RULE_DEPENDENCY}::{name}")


def _page_colours(page: str) -> set[str]:
    tags = (t for t in _META.findall(page) if re.search(r"name\s*=\s*[\"']theme-color[\"']", t, re.IGNORECASE))
    return {m.group(1).strip().lower() for m in map(_CONTENT.search, tags) if m}


def _manifest(manifest: Mapping[str, Any], text: str, page: str, orientation_lock: str) -> Iterator[Finding]:
    rel = "web/manifest.json"

    def found(key: str, rule: str, message: str) -> Finding:
        return Finding(rel, _line_of(text, rf'"{key}"\s*:'), rule, message, key=f"{rule}::{key}")

    colours = _page_colours(page)
    for key in ("theme_color", "background_color"):
        value = str(manifest.get(key, "")).lower()
        if value == _TEMPLATE_BLUE:
            yield found(key, RULE_COLOUR, f"{key} is the blue of the template of Flutter")
        elif key == "theme_color" and value and colours and value not in colours:
            yield found(key, RULE_COLOUR, f"{key} is {value}, and the theme-color of web/index.html {' or '.join(sorted(colours))}")
    orientation = manifest.get("orientation", "any")
    if orientation != "any" and not orientation_lock.strip():
        yield found("orientation", RULE_ORIENTATION, f"locks the installed app to {orientation}: leave it out, or give orientation_lock the reason")


def _read(root: Path, rel: str, scan: ScanResult) -> str:
    path = root / rel
    text = read_text_if_not_binary(path) if path.is_file() else None
    if text is None:
        return ""
    scan.files.append(ParsedFile(path, rel, _EMPTY_TREE, ""))
    return text


def _parsed(root: Path, rel: str, text: str, scan: ScanResult) -> Mapping[str, Any]:
    import yaml  # a dependency of the package, imported where it is needed like in the other gates

    try:
        value = json.loads(text) if rel.endswith(".json") else yaml_of(text)
    except (ValueError, yaml.YAMLError) as exc:
        mark = getattr(exc, "problem_mark", None)
        line = getattr(exc, "lineno", None) or (mark.line + 1 if mark else 1)
        scan.unparsed.append(SourceProblem(root / rel, rel, line, "syntax", str(exc).splitlines()[0]))
        return {}
    return value if isinstance(value, dict) else {}


def _scan(
    root: Path, known: Mapping[str, str], held: Optional[Mapping[str, str]], orientation_lock: str, use_git: Optional[bool]
) -> tuple[list[Finding], ScanResult]:
    scan = ScanResult(root=root, min_files=0)
    spec_text, manifest_text, page = (_read(root, rel, scan) for rel in ("pubspec.yaml", "web/manifest.json", "web/index.html"))
    findings: list[Finding] = []
    if spec_text:
        spec = _parsed(root, "pubspec.yaml", spec_text, scan)
        findings.extend(_unused(root, spec, spec_text, known, use_git))
        if held is not None:
            findings.extend(_not_imported(root, spec, spec_text, held, use_git))
    if manifest_text:
        findings.extend(_manifest(_parsed(root, "web/manifest.json", manifest_text, scan), manifest_text, page, orientation_lock))
    for rel, text in (("pubspec.yaml", spec_text), ("web/manifest.json", manifest_text), ("web/index.html", page)):
        if _TEMPLATE_TEXT in text.lower():
            line = _line_of(text, rf"(?i){_TEMPLATE_TEXT}")
            findings.append(Finding(rel, line, RULE_TEMPLATE, "still has the description of the template", key=f"{RULE_TEMPLATE}::{rel}"))
    return sorted(findings, key=lambda f: (f.path, f.line, f.message)), scan


def find_flutter_project_file_problems(
    package_root: Union[str, Path],
    *,
    used_elsewhere: Optional[Mapping[str, str]] = None,
    held_versions: Optional[Mapping[str, str]] = None,
    orientation_lock: str = "",
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every leftover of the template and every unused development dependency of the package at *package_root*."""
    findings, scan = _scan(Path(package_root), used_elsewhere or {}, held_versions, orientation_lock, use_git)
    return findings + scan.unparsed_findings()


def assert_flutter_project_files(
    package_root: Union[str, Path],
    *,
    used_elsewhere: Optional[Mapping[str, str]] = None,
    held_versions: Optional[Mapping[str, str]] = None,
    orientation_lock: str = "",
    baseline_path: Optional[Union[str, Path]] = None,
    min_files: int = 1,
    refresh: Optional[bool] = None,
    request: Optional[Any] = None,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a leftover of the template or an unused development dependency, and without a ``pubspec.yaml``."""
    findings, scan = _scan(Path(package_root), used_elsewhere or {}, held_versions, orientation_lock, use_git)
    enforce_findings(
        findings,
        scan,
        gate=GATE,
        flag=REFRESH_FLAG,
        min_files=min_files,
        baseline_path=baseline_path,
        refresh=refresh,
        request=request,
        guidance="say what this project is, and remove what it does not use",
    )
    if not (Path(package_root) / "web").is_dir():
        add_note("no web folder: the manifest and the page were not checked")
