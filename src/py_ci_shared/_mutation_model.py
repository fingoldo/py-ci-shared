"""Data model of :mod:`py_ci_shared.mutation_teeth`: the version, the result types and the source I/O.

Split out of ``mutation_teeth`` so each part stays readable; everything here is re-exported from there.
"""

from __future__ import annotations

import codecs
import hashlib
import io
import shutil
import tokenize
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Sequence
from typing import Callable, Union

from ._core import SourceError, read_source

#: Bumped whenever the operator set or the run semantics change, so a cached result computed by an
#: older harness is not reused by a newer one. Without it, adding an operator would silently keep
#: reporting the old survivor list.
HARNESS_VERSION = "55"  # 55: a nested run is told that it is one (PY_CI_SHARED_NESTED_RUN), so the rules for gates hold in the outer run only; no verdict changes. 54: the pyproject.toml of the checkout is parsed by toml_of; no verdict changes. 53: a module with an invalid escape is also parsed where warnings are errors; no verdict changes. 52: a sweep works in a scratch folder that the next sweep removes when this one is killed, a path that leads out of the sandbox is refused, and a cache_path or checkpoint_path that names another kind of file leaves it alone; the cache functions moved to _mutation_cache; no verdict changes. 51: a nested run also drops the hypothesis, benchmark and anyio plugins where neither the tree nor its pytest configuration names them (about a third of a nested run's start); no verdict changes. 50: a nested run drops the py_ci_shared plugin (and dash) only where the tree cannot reach what they provide, for the cold run and the warm worker alike; no verdict changes, the nested run just starts faster. 49: the unused-argument lint (52-R12) put one noqa comment on _mutation_sweep._judge; no verdict changes. 48: messages of the mutation harness name the checkout by its folder, not its absolute root (49-T10); 47: statement_starts spans an ast.TryStar like an ast.Try (_core.ast_try.TRY_NODES, audit 45-T2), changing which tests the speed-up orders for a try-star; the worker reconfigures stdio before main (45-T1). 46: the nested run puts the sandbox's src first on PYTHONPATH (_pytest_env(sandbox=)), so a package that hosts the worker is mutated, not the parent's copy (audit 44-T1); verdicts for other packages unchanged. 45:the stale-bytecode walk in _mutation_runner.forget_bytecode carries a walk-ok marker (the cache is a private prefix of .pyc files); no verdict changes. 43: the progress line is one call (formatted by black) (mutation_teeth stays under the 1000-LOC budget); no verdict changes. 41: a long sweep logs a progress line at warning level every 5 minutes (mutation_teeth._sweep_mutants); no verdict changes. 40: the same progress line, first written as print (rejected by ruff T201). 39: the bytecode cache: the sweep's sandboxes cache bytecode beside them (_mutation_runner.pyc_cache_dir) and forget_bytecode drops the mutated module's entry after each write; no verdict changes, about 20% faster on a large package (162 s to 130 s on the branch). 38: the tracked files changed without a bump at 37 (found by test_mutation_harness_version_is_bumped on HEAD); verdicts from 37 are not replayed. 37: tracked sources changed (__all__, docstrings and annotations added, a dead helper removed, audits 52-F4 and 52-F6); verdicts unchanged. 36: tracked sources changed again (unparse_stable in the statement keys, shared parse in the sweep); verdicts unchanged. 35: tracked sources changed in the meta_test_utils move; verdicts unchanged. 34: the statement-start map reads the shared parse cache (_core walk/parse_text); verdicts unchanged. 33: the sweep runs one baseline of the primary set (the warm worker), a lazy wider-net baseline, killer-seeded ordering, and opt-in cost options (timeout_factor, confirm_in_worker, coverage_prune, copy_ignore_patterns, ignore_addopts); verdicts unchanged. 32: an optional per-mutant checkpoint (checkpoint_path) lets an interrupted sweep resume instead of starting over; verdicts unchanged. 31: each surviving mutant is logged at WARNING as its verdict lands, not when the sweep ends (mutation_teeth._sweep_mutants); no verdict changes. 30: find_surviving_mutants and assert_revert_fails_tests refuse an absolute path up front (mutation_teeth._repo_relative). An absolute path made sandbox / relative resolve inside the real checkout, so every mutant read as a survivor behind a misleading origin error; a repo-relative path is unchanged. 29: the dash-plugin probe takes entry_points() without group= (3.9 has no keyword). 28: black reflowed the _pytest_env env dict onto one line; the content changed, so the version moves. 27: the nested pytest run no longer inherits the coverage keys of the parent (statement-mode data written into its branch-mode file). 26: the warm worker's reply reader reads in bounded pieces and keeps at most 8 MiB of any one line, so a line of unbounded length can no longer grow the parent's memory; replies are far below the cap, so their verdicts are unchanged; 25:the child output is bounded: the parent keeps the last 256 KiB and classifies the verdict markers while the output streams in, so a verdict no longer depends on the whole text being in memory (identical for lines under 1 MiB); 24: python_files is read the way pytest reads it: an explicit empty value collects no python files and is no longer replaced by the defaults (the fingerprint of a repo with python_files set empty changes); 23: the operator-candidate and import-fingerprint helpers are split into smaller functions, same candidates and same fingerprints; 22: the worker captures stdout and stderr with a guarded restore (_captured_output) instead of contextlib.redirect_*, no verdict changes; 21: the nested pytest environment drops the hook's repository variables (GIT_DIR and the like), the worker and sweep catch Exception instead of BaseException, and a working directory that cannot be restored is logged at WARNING; 20: the defect fixes of 9c336fc change what a mutant run decides (see that commit); 19: the sweep and the worker log the results they substitute, at WARNING; 18: the logging of substituted results in the sweep and the worker (no verdict changes); 17: the per-mutant verdict moved to _mutation_sweep (same decisions); 16: the verdict logic is split into per-mutant helpers (_judge, _primary_verdict, _check_unmutated, _group_twins); same decisions, same accounting. 15: a corrupt harness baseline is a named error, not a silent regeneration (mutation_teeth._regenerate)
# 14: the tracked files walk ASTs with _core.walk (same order as ast.walk, faster)
# 13: a ratchet refresh writes survivors under the shrink-only baseline rule with growth allowed
# 12: the fingerprint walks test dirs with DEFAULT_EXCLUDE (pytest's norecursedirs), so a .venv or
# build/ copy of a test no longer enters it
# 11: `min` describes itself as "min becomes max", `not` removal keeps the next token, emptied bytes stay bytes,
# table sampling applies to every operator, twins share one verdict, warm timeouts are inconclusive and crash kills are counted
# 10: string-literal mutants skip non-string constants, the container path returns a list on a SyntaxError,
# and the scope fingerprint ignores a non-range entry -- each changes WHICH mutants a run generates
# 9: lint and formatting only (ruff 0.16.1 clean-up), bumped because the gate is content-based
# 8: a mutant that stops pytest starting (exit 4/5) is a kill, not a refusal

#: Written in place of a justification by a refresh, and rejected on the next run. A refresh
#: that produced an acceptable-looking note made accepting every survivor a one-command,
#: green-output operation.
_UNJUSTIFIED = "NEEDS-JUSTIFICATION:"

REFRESH_FLAG = "--refresh-mutation-survivors-baseline"

_COPY_IGNORE_NAMES = (
    ".git",
    "__pycache__",
    "*.pyc",
    ".pytest_cache",
    ".mypy_cache",
    ".hypothesis",
    ".benchmarks",
    ".cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
)
_COPY_IGNORE = shutil.ignore_patterns(*_COPY_IGNORE_NAMES)


def copy_ignore(extra: "Sequence[str]" = ()) -> "Callable[[str, list[str]], set[str]]":
    """The sandbox copy's ignore function: the built-in names plus the caller's *extra* glob patterns (build output, ``.coverage*``, data not read by the tests)."""
    return shutil.ignore_patterns(*_COPY_IGNORE_NAMES, *extra) if extra else _COPY_IGNORE


#: Container literals larger than this are SAMPLED rather than exhausted. Measured on four real
#: modules: two lookup tables covering 18% of one file's lines produced 64% of its mutants, and a
#: survivor list where half the entries are dictionary rows is one nobody reads to the end.
_CONTAINER_SAMPLE = 3


class MutationHarnessError(RuntimeError):
    """The harness could not do its job. Never confused with "the mutant survived"."""


@dataclass(frozen=True)
class SourceText:
    """A target file's text plus what is needed to write a mutant back byte-compatibly.

    The text is decoded the way the interpreter decodes it (BOM, PEP 263 cookie, UTF-8) with the BOM
    stripped, because ``ast`` rejects a leading U+FEFF and every AST operator then produced nothing.
    Line endings are kept as they are in the file.
    """

    text: str
    encoding: str = "utf-8"
    bom: bool = False

    def encode(self, text: str) -> bytes:
        return (codecs.BOM_UTF8 if self.bom else b"") + text.encode(self.encoding)


def read_target(path: Union[Path, str]) -> SourceText:
    """Read a mutation target, raising :class:`MutationHarnessError` for anything unreadable."""
    target = Path(path)
    try:
        text = read_source(target)
        raw = target.read_bytes()
    except (SourceError, OSError) as exc:
        raise MutationHarnessError(f"cannot read {target}: {exc}") from exc
    bom = raw.startswith(codecs.BOM_UTF8)
    encoding = "utf-8"
    if target.suffix.lower() in (".py", ".pyi", ".pyw"):
        try:
            detected, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        except SyntaxError:  # pragma: no cover - read_source already rejected the same bytes
            detected = "utf-8"
        encoding = "utf-8" if detected == "utf-8-sig" else detected
    return SourceText(text=text, encoding=encoding, bom=bom)


def write_target(path: Union[Path, str], source: SourceText, text: str) -> None:
    """Write *text* with *source*'s encoding and BOM, bytes exactly, no newline translation."""
    Path(path).write_bytes(source.encode(text))


@dataclass(frozen=True)
class Mutant:
    """The original file with exactly one token changed.

    *path* is repo-relative: an absolute path in a message or a baseline key matches on one machine
    and silently accepts everything everywhere else.
    """

    path: Path
    line: int
    column: int
    description: str
    original_span: str
    mutated_span: str
    category: str = ""
    context: str = ""
    mutated_file_text: str = field(default="", repr=False, compare=False)

    @property
    def key(self) -> str:
        """Stable baseline key: repo-relative path, a digest of the SITE, and the operator.

        Digested rather than line-numbered on purpose. ``code_audit_meta`` records that a
        line-number key produces a false all-clear the moment anything above it shifts, because the
        old key stops matching and the finding reads as new -- or, worse, an accepted key keeps
        matching a different line.

        The digest covers the surrounding LINE as well as the mutated span, which is what makes it
        a site rather than a shape. Over the span alone, every `secrets.token_hex(8)` in a file
        digests to the same thing -- the span is the single character `8` -- so one accepted
        baseline entry silenced four separate call sites, three of which the tests actually kill.
        An accepted mutant is a claim about ONE place in the code; a key that cannot tell two
        places apart turns one reasoned exception into a blanket one. The line text keeps the
        property the line NUMBER was rejected for: it does not move when code above it shifts.
        """
        site = repr((self.original_span, " ".join(self.context.split())))
        digest = hashlib.sha256(site.encode("utf-8")).hexdigest()[:12]
        return f"{self.path.as_posix()}::{digest}::{self.description}"

    def diff_line(self) -> str:
        """The one-line before/after a survivor report needs."""
        return f"{self.original_span!r} -> {self.mutated_span!r}"

    def __str__(self) -> str:  # pragma: no cover - display only
        suffix = f"  [{self.category}]" if self.category else ""
        return f"{self.path.as_posix()}:{self.line}:{self.column}  {self.description}  {self.diff_line()}{suffix}"


@dataclass
class MutationRun:
    """What a run actually did.

    A bare ``list[Mutant]`` return was ambiguous in three directions at once: an empty list meant
    "every mutant was killed" (good), "no mutants were generated" (the line range selected nothing),
    or "every pytest run exited 5" (misconfigured). All three read as success. These fields
    distinguish them.
    """

    survivors: list[Mutant]
    mutants_run: int
    killed: int
    truncated: bool
    candidates_total: int
    #: container name -> (rows kept, rows in the table), for every table a candidate in scope was sampled out of.
    sampled_containers: dict[str, tuple[int, int]] = field(default_factory=dict)
    killed_by_crash: int = 0
    coverage_gaps: list[Mutant] = field(default_factory=list)
    inconclusive: list[Mutant] = field(default_factory=list)
    #: Why the wider net was not used, when it was not. Empty when it ran normally.
    wider_net_note: str = ""
    #: Per-mutant cost, measured rather than estimated: totals in seconds for the module purge,
    #: pytest inside the warm worker, the parent-side overhead around it, and the cold re-checks
    #: that only survivors and coverage-map gaps pay. A parent-side profiler cannot attribute any
    #: of the first two -- they happen in another process.
    timings: dict[str, float] = field(default_factory=dict)
    from_cache: bool = False

    def summary(self) -> str:
        if not self.mutants_run and not self.candidates_total:
            # "0 mutants run, 0 killed, 0 survived" is the sentence a clean run would also produce,
            # and the difference matters entirely: nothing was checked here.
            return "NO MUTANTS WERE GENERATED -- nothing was checked (wrong path, or a line scope that selected nothing)"
        parts = [f"{self.mutants_run} mutants run, {self.killed} killed, {len(self.survivors)} survived"]
        if self.killed_by_crash:
            # Not a footnote: these die against any test that reaches the line, so a kill
            # count that includes them overstates how much the tests actually check.
            parts.append(f"{self.killed_by_crash} of the kills were CRASHES, not assertions")
        if self.inconclusive:
            # The one outcome that is neither a kill nor a survival. A mutant whose run timed out
            # was previously dropped from the denominator, and a survivor whose confirmation timed
            # out was counted as killed -- both let an unmeasured mutant read as a measured one.
            parts.append(
                f"{len(self.inconclusive)} mutants were INCONCLUSIVE (the run timed out); they are " "neither killed nor survived, so this sweep is incomplete"
            )
        if self.wider_net_note:
            # Loud, because its absence silently changes what a survivor MEANS: without the net,
            # every survivor is "no listed test kills this", which is a weaker claim.
            parts.append(f"WIDER NET UNUSED: {self.wider_net_note}")
        if self.coverage_gaps:
            # Reported separately and loudly: these are NOT test gaps. A reader who treats them as
            # survivors writes a test that already exists.
            named = sorted({m.category.split(":", 1)[1] for m in self.coverage_gaps if m.category.startswith("killed-by:")})
            detail = f" -- add {', '.join(named)}" if named else ""
            parts.append(
                f"{len(self.coverage_gaps)} 'survivors' were killed by a test the coverage map does " f"not list -- fix the map, not the tests{detail}"
            )
        if self.truncated:
            parts.append(f"TRUNCATED: {self.candidates_total} candidates existed, {self.mutants_run} were run")
        for name, (shown, total) in sorted(self.sampled_containers.items()):
            parts.append(f"sampled {shown} of {total} entries in {name}")
        if self.from_cache:
            # Says what was checked, not what is true. The fingerprint covers the import
            # closure, the tests, the declared data files and the run's scope -- it does not cover
            # dynamic imports, the environment, or a data file nobody passed in.
            parts.append("(REPLAYED FROM CACHE, not measured: no fingerprinted input changed)")
        return "; ".join(parts)


def _mutant_json(m: Mutant) -> dict[str, object]:
    """One serialisation, used by every list in the cache entry."""
    return {
        "path": m.path.as_posix(),
        "line": m.line,
        "column": m.column,
        "description": m.description,
        "original_span": m.original_span,
        "mutated_span": m.mutated_span,
        "category": m.category,
        "context": m.context,
    }


def _mutant_from_json(d: dict) -> Mutant:
    return Mutant(
        path=Path(d["path"]),
        line=d["line"],
        column=d["column"],
        description=d["description"],
        original_span=d["original_span"],
        mutated_span=d["mutated_span"],
        category=d.get("category", ""),
        context=d.get("context", ""),
    )
