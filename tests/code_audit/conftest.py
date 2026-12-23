"""Gives every folder that a scanner test scans to the scanner once more: written in other everyday spellings, with the words it looks for in comments, and
with the exemption marker behind each reported line. _same_verdict.py says what has to come out; a test whose sample breaks one of these rules ends with an
error."""

from __future__ import annotations

import functools
import sys
from collections.abc import Iterator
from typing import Any

import pytest

from py_ci_shared import code_audit

from . import _same_verdict as same


def _watched(key: str, scanner: same.Scanner, samples: "list[same.Sample]") -> same.Scanner:
    """*scanner*, which also notes what it was given."""

    @functools.wraps(scanner)
    def call(*args: Any, **options: Any) -> "list[code_audit.Finding]":
        sample = same.sample_of(key, scanner, args, options)  # before the scan: a scanner could change the folder
        found = scanner(*args, **options)
        if sample is not None:
            samples.append(sample)
        return found

    return call


@pytest.fixture(scope="module", autouse=True)
def _samples(request: pytest.FixtureRequest) -> "Iterator[list[same.Sample]]":
    """The samples of the test that runs, noted under every name by which a test of this module can reach a scanner."""
    samples: "list[same.Sample]" = []
    scanners = same.registered()
    watched = {id(scanner): _watched(key, scanner, samples) for key, scanner in scanners.items()}
    spaces = [request.module, code_audit, *(sys.modules[name] for name in sorted({scanner.__module__ for scanner in scanners.values()}))]
    with pytest.MonkeyPatch.context() as patch:
        for space in spaces:
            for name, value in list(vars(space).items()):
                if id(value) in watched:
                    patch.setattr(space, name, watched[id(value)])
        yield samples


@pytest.fixture(autouse=True)
def _same_verdict_on_every_sample(_samples: "list[same.Sample]") -> "Iterator[None]":
    _samples.clear()
    yield
    problems = [problem for sample in list(_samples) for problem in same.problems(sample)]
    if problems:
        pytest.fail("\n\n".join(problems), pytrace=False)
