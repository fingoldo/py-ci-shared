"""A shell command in a workflow canary means the same written another everyday way, so the gate gives the same verdict: an extra quiet flag, a global
option of git, the last word in quotes, a continuation line, ``run:`` as a block. A rule that matches the text of a command judges its spelling."""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import _gate_teeth_canaries_more  # noqa: F401  - registers the rest of the canaries in CANARIES
import pytest
from _gate_teeth_canaries import CANARIES

logger = logging.getLogger(__name__)

CANARY_DIR = Path(__file__).resolve().parent / "canary"
SUFFIX = ".canary"
#: ``run: CMD`` or ``- run: CMD`` on one line, without a comment, a block or a quoted scalar.
_RUN = re.compile(r"^(?P<indent> *)(?P<dash>- )?run: (?P<command>(?![|>\"'\s])[^#\n]*\S)[ \t]*$", re.MULTILINE)


def _flag(command: str) -> str:
    return re.sub(r"^(pip install|uv pip install|git clone|git fetch) ", r"\1 -q ", command)


def _git_config(command: str) -> str:
    return re.sub(r"^git (?=clone|fetch|checkout)", "git -c advice.detachedHead=false ", command)


def _quote(command: str) -> str:
    return re.sub(r"(?<= )([\w@./:+=-]+)$", r'"\1"', command) if re.match(r"(pip|uv|git|python|bash|sh) ", command) else command


def _wrap(command: str) -> str:
    """The command over two lines of a block; the caller writes the block."""
    head, _, tail = command.rpartition(" ")
    return f"{head} \\\n{tail}" if head.count(" ") else command


REWRITES: "dict[str, Callable[[str], str]]" = {"flag": _flag, "git-c": _git_config, "quote": _quote, "wrap": _wrap, "block": lambda command: command}


def _rewritten(text: str, kind: str) -> str:
    def one(match: "re.Match[str]") -> str:
        command = match["command"]
        new = REWRITES[kind](command)
        head = f"{match['indent']}{match['dash'] or ''}run:"
        if kind not in ("wrap", "block"):
            return f"{head} {new}"
        if kind == "wrap" and (new == command or " && " in command):
            return match[0]
        pad = match["indent"] + " " * (len(match["dash"] or "") + 2)  # two deeper than the column of the `run` key
        return f"{head} |\n" + "\n".join(pad + line for line in new.split("\n"))

    return _RUN.sub(one, text)


def _workflow_gates() -> "list[str]":
    return sorted(name for name in CANARIES if any(_RUN.search(p.read_text(encoding="utf-8")) for p in (CANARY_DIR / name).rglob("*.yml" + SUFFIX)))


def _corpus(gate: str, variant: str, kind: str, target: Path) -> "tuple[Path, bool]":
    """The canary's files under *target*, its workflows written *kind*'s way, and whether that changed any of them."""
    changed = False
    for part in ("support", variant):
        base = CANARY_DIR / gate / part
        for source in sorted(base.rglob("*" + SUFFIX)):
            out = target / source.relative_to(base).as_posix()[: -len(SUFFIX)]
            out.parent.mkdir(parents=True, exist_ok=True)
            data = source.read_bytes()
            if out.suffix == ".yml" and kind:
                text = data.decode("utf-8").replace("\r\n", "\n")
                new = _rewritten(text, kind)
                changed |= new != text
                data = new.encode("utf-8")
            out.write_bytes(data)
    return target, changed


def _verdict(gate: str, corpus: Path) -> "Counter[str]":
    """``{file the gate names: how often}``, empty when it passes."""
    try:
        CANARIES[gate].run(corpus)
    except pytest.skip.Exception as exc:
        logger.debug("gate skipped, counted as a pass: %s", type(exc).__name__)
    except (Exception, pytest.fail.Exception) as exc:
        text = str(exc).replace("\\", "/").replace(corpus.as_posix(), "")
        return Counter(re.findall(r"([\w.-]+\.(?:yml|toml|py|txt)):\d+", text)) or Counter([type(exc).__name__])
    return Counter()


@pytest.mark.parametrize("kind", sorted(REWRITES))
@pytest.mark.parametrize("gate", _workflow_gates())
def test_a_workflow_command_in_another_spelling_keeps_the_verdict(gate: str, kind: str, tmp_path: Path) -> None:
    for variant in ("violation", "clean"):
        plain, _ = _corpus(gate, variant, "", tmp_path / f"{variant}-plain")
        other, changed = _corpus(gate, variant, kind, tmp_path / f"{variant}-{kind}")
        if changed:
            assert _verdict(gate, other) == _verdict(gate, plain), f"{gate}: {kind} changes the verdict on the {variant} canary"
