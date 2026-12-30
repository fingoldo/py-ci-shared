"""TOML and YAML documents, each parsed once however many gates read it, and not again in the next run.

Both parsers are written in Python: the lock file of a big project takes a second and its workflows half of one, for every gate that looks into them. So a gate
hands the text to :func:`toml_of` or :func:`yaml_of` and never to the parser. Every call gives an object of its own."""

from __future__ import annotations

from typing import Any

from ..toml_compat import tomllib
from .visit_cache import remembered_parse

__all__ = ["toml_of", "yaml_of"]


def _toml(text: str) -> "dict[str, Any]":
    data: "dict[str, Any]" = tomllib.loads(text)
    return data


def toml_of(text: str) -> "dict[str, Any]":
    """``tomllib.loads(text)``, its ``TOMLDecodeError`` included."""
    return remembered_parse(_toml, text, least=20_000)


def _yaml(text: str) -> Any:
    import yaml

    return yaml.safe_load(text)


def yaml_of(text: str) -> Any:
    """``yaml.safe_load(text)``, its ``YAMLError`` included."""
    import yaml  # not at the top: a gate that reads no YAML works without the library

    return remembered_parse(_yaml, text, version=yaml.__version__)
