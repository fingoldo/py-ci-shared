"""Patterns that read human text: a count is read with its thousands, and a list of short words has borders.

Two gates over the regular expressions of Python code. A pattern is the first argument of a call of ``re`` (``compile``, ``search``, ``findall``, ...) or of a
function named in *readers*; the module's own string constants are put in where an f-string, ``+`` or a name takes them, and other parts stay unknown.

**Counts** (:func:`assert_counts_read_thousands`, rule ``digits-only-count``). ``(\\d+)\\s+patients`` finds 386 in "1,386 patients" and ``n\\s*=\\s*(\\d+)`` finds 1 in
"n = 1,386": no error, a wrong number. Reported is a group that takes digits alone and that the pattern itself shows to be a count: behind ``n =``; in front of
a slash and a digit, of ``of`` and a number, of a share in brackets, or of a word for people. Not reported: a group of at most three digits (``\\d{1,3}``: an age, a blood pressure), a
pattern that only asks whether a count is there and takes none, a group with the thousands in it, and every number that is no count by these signs (identifiers, years, percentages).
Where the text can hold no thousands (the project's own messages, text already cleaned): ``# digits-only-ok: <reason>``.

**Words** (:func:`assert_word_lists_have_borders`, rule ``word-without-border``). ``re.search("pain|ache|tender", text)`` also finds "ache" in "trachea", and ``fall|fell``
finds "fell" in "fellow". Two witnesses are asked. The pattern: does it find a listed word of at most *short* letters alone, and also with a letter glued to its front or to its end? And the
caller's texts (*word_files*): is there a real word it would be found in? So a stem that no other word holds needs no border, and each finding names the word that is taken by mistake.
The end is asked of a whole Latin word only, and its own forms (pains, painful) are no mistake: an ending is how a stem finds its forms, and in a language with endings only the front can be wrong.
Not judged: a pattern that needs more than the word (``(?:in|on) admission``), one with a part from another module, a script that writes no spaces, the front of a pattern that is only used with
``match`` or ``fullmatch``, and the end of one only used with ``fullmatch``. Where the piece of a word is meant: ``# word-part-ok: <reason>``.

Usage in a consumer's meta test::

    from py_ci_shared.text_patterns import assert_counts_read_thousands, assert_word_lists_have_borders

    def test_a_count_is_read_with_its_thousands():
        assert_counts_read_thousands("src", readers=("number_pattern",), remedy="use WHOLE of src/numbers.py")

    def test_a_short_word_is_not_found_inside_another():
        assert_word_lists_have_borders("src", word_files=["docs/guide.md", "data/labels_ru.json"])
"""

from __future__ import annotations

import ast
import functools
import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import NamedTuple, Optional, Union

from ._core import Finding, ParsedFile
from ._core.markers import marker_hint, marker_reason, own_lines
from ._core.node_index import walk
from ._core.perfile import FileCheck, checked_per_file, findings_check, run_check
from ._core.scan import ScanResult

__all__ = [
    "COUNT_MARKER",
    "PEOPLE",
    "WORD_MARKER",
    "assert_counts_read_thousands",
    "assert_word_lists_have_borders",
    "digits_only_counts",
    "find_digits_only_counts",
    "find_words_without_borders",
    "known_words",
    "words_without_borders",
]

COUNT_MARKER = "digits-only-ok"
WORD_MARKER = "word-part-ok"
#: The words that make the number before them a count of people.
PEOPLE = ("adults", "cases", "children", "controls", "deaths", "females", "infants", "males", "men", "participants", "patients", "people", "persons", "pregnancies", "subjects", "women")
_RE_CALLS = frozenset({"compile", "search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split"})
_Roots = Union[str, Path, Iterable[Union[str, Path]]]
_UNKNOWN = "\0"

_DIGIT = r"(?:\\d|\[0-9\])"
#: A group of digits alone that can hold four of them or more.
_DIGITS_GROUP = re.compile(rf"\((?:\?P<\w+>)?{_DIGIT}(?:\+\??|\*|\{{\d*,\}}|\{{\d*,?(?:[4-9]|\d\d+)\}})\)")
_GAP = r"(?:\\s(?:[*+?]|\{[\d,]+\})?\??|\\b|\[ ?\\s[^\]]*\][*+?]?|[ ]\??)*"
_NUMBER_NEXT = rf"(?:\(\?:|\()?(?:\?P<\w+>)?(?:\(\?:the(?:\\s\+|[ ])\)\??)?{_GAP}(?:\(\?:|\()?(?:\?P<\w+>)?{_DIGIT}"
_BEHIND_N = re.compile(rf"(?:(?:(?<![A-Za-z\\])|(?<=\\b))[nN]|\[[nN]{{2}}\]){_GAP}(?:=|\[[:=]+\]){_GAP}$")
_IN_FRONT_OF_A_BASE = re.compile(rf"{_GAP}(?:\(\?:)?{_GAP}(?:[^()]{{0,25}}\|)?(?:\\?/|(?:\(\?:out\\s\+\)\?|out{_GAP})?of\b)(?:\|[^()]{{0,25}})?\)?{_GAP}(?:the{_GAP})?{_NUMBER_NEXT}")
_IN_FRONT_OF_A_SHARE = re.compile(rf"{_GAP}(?:\\\(|\[[(\[\\]+\]){_GAP}\(?{_DIGIT}[^|]{{0,40}}?%")


class _Pattern(NamedTuple):
    """One pattern of a file: its text with the known constants in it, the call it stands in, and the methods it is used with (empty: not known)."""

    text: str
    node: ast.Call
    used: frozenset[str] = frozenset()


def _text_of(node: Optional[ast.expr], names: dict[str, str]) -> str:
    """The text of a string expression; a part that is not known here is `_UNKNOWN`."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else _UNKNOWN
    if isinstance(node, ast.JoinedStr):
        return "".join(_text_of(part.value if isinstance(part, ast.FormattedValue) else part, names) for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text_of(node.left, names) + _text_of(node.right, names)
    return names.get(node.id, _UNKNOWN) if isinstance(node, ast.Name) else _UNKNOWN


def _uses_of_names(tree: ast.Module) -> dict[int, frozenset[str]]:
    """For a call whose result has a name: the methods the module calls on that name; nothing when the name is also used in another way."""
    named = {target.id: id(node.value) for node in walk(tree) if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name) and isinstance(node.value, ast.Call)}
    named.update({node.target.id: id(node.value) for node in walk(tree) if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and isinstance(node.value, ast.Call)})
    loads: dict[str, int] = {}
    methods: dict[str, list[str]] = {}
    for node in walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in named:
            loads[node.id] = loads.get(node.id, 0) + 1
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in named:
            methods.setdefault(node.value.id, []).append(node.attr)
    return {named[name]: frozenset(said) for name, said in methods.items() if len(said) == loads.get(name)}


def _patterns(tree: ast.Module, readers: Iterable[str]) -> Iterator[_Pattern]:
    """Every pattern of a module."""
    names: dict[str, str] = {}
    for statement in tree.body:
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) else []
        said = _text_of(getattr(statement, "value", None), names) if targets else ""
        if said.strip(_UNKNOWN):
            names.update({target.id: said for target in targets if isinstance(target, ast.Name)})
    own = frozenset(readers)
    uses = _uses_of_names(tree)
    for node in walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        of_re = isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in {"re", "regex"} and func.attr in _RE_CALLS
        if of_re or (func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")) in own:
            direct = func.attr if of_re and isinstance(func, ast.Attribute) and func.attr != "compile" else ""
            yield _Pattern(_text_of(node.args[0], names), node, frozenset({direct}) if direct else uses.get(id(node), frozenset()))


def digits_only_counts(pattern: str, people: Sequence[str] = PEOPLE) -> list[str]:
    """The groups of *pattern* that take a count as digits alone."""
    of_people = re.compile(rf"{_GAP}(?:(?:\\w\+|[a-z]+|\(\?:[\w\s|\\]+\)\??){_GAP})?(?:\(\?:|\()?(?:[\w\s\\+*?()|:-]*\|)?(?:{'|'.join(map(re.escape, people))})\b")
    found = []
    for group in _DIGITS_GROUP.finditer(pattern):
        before, after = pattern[: group.start()], pattern[group.end() :]
        if _BEHIND_N.search(before) or any(sign.match(after) for sign in (_IN_FRONT_OF_A_BASE, _IN_FRONT_OF_A_SHARE, of_people)):
            found.append(group.group())
    return found


#: A piece of a pattern that may be a word of a list: letters beside a bar.
_LISTED = re.compile(r"(?<=[|(])[^\W\d_]+(?=\|)|(?<=\|)[^\W\d_]+|^[^\W\d_]+(?=\|)")
#: The letters of an escape that are no part of a word.
_ESCAPED_LETTER = re.compile(r"\\[A-Za-z]")


def _finds(compiled: re.Pattern[str], text: str, start: int, end: int) -> bool:
    """Whether the pattern finds in *text* exactly the piece from *start* to *end*."""
    return any(match.span() == (start, end) for match in compiled.finditer(text))


_WORD = re.compile(r"[^\W\d_]+")
#: The endings that make another form of the same English word.
_OWN_FORM = re.compile(r"(?:e?s|e?d|ing|er|ers|ful|less|y|ly|ness)(?:ly|ness)?")
#: Alphabets whose words stand between spaces: Latin and Cyrillic.
_SPACED = re.compile(r"[a-z\u00df-\u024f\u0400-\u052f]+", re.IGNORECASE)


@functools.lru_cache(maxsize=4)
def known_words(files: tuple[str, ...]) -> frozenset[str]:
    """Every word of *files*, in small letters. A file that is not there is an error: without its words nothing would be found."""
    return frozenset(word for file in files for word in _WORD.findall(Path(file).read_text(encoding="utf-8").lower()))


@functools.lru_cache(maxsize=4096)
def _holders(word: str, files: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The known words that hold *word* behind another letter, and those that begin with it and are no form of it."""
    known = known_words(files)
    inside = sorted(one for one in known if word in one[1:])
    begun = sorted(one for one in known if one != word and one.startswith(word) and not _OWN_FORM.fullmatch(one[len(word) :])) if word in known else []
    return tuple(inside), tuple(begun)


def _short_words(pattern: str, min_words: int, short: int) -> list[str]:
    """The words of a list of at least *min_words* that are short enough to stand inside others; nothing for a pattern that is not known in full."""
    if _UNKNOWN in pattern or pattern.count("|") < min_words - 1:
        return []
    return [word for word in dict.fromkeys(_LISTED.findall(_ESCAPED_LETTER.sub(" ", pattern))) if len(word) <= short and _SPACED.fullmatch(word)]


def words_without_borders(pattern: str, known: Sequence[str], flags: int = 0, *, used: Iterable[str] = (), min_words: int = 3, short: int = 4) -> dict[str, str]:
    """The short words of *pattern* that it also finds inside a word of the files *known*, each with such a word. *used*: the methods the pattern is called with, when they are known."""
    words = _short_words(pattern, min_words, short)
    if not words:
        return {}
    try:
        compiled = re.compile(pattern, flags)
    except re.error:  # best-effort: text that is no pattern cannot be one that finds a short word inside a longer one
        return {}
    methods = frozenset(used)
    front = not (methods and methods <= {"match", "fullmatch"})
    end = methods != {"fullmatch"}
    found: dict[str, str] = {}
    for word in words:
        if not (flags & re.IGNORECASE or word.islower()) or not _finds(compiled, word, 0, len(word)):
            continue
        inside, begun = _holders(word.lower(), tuple(known))
        candidates = [(one, at) for one in inside if front for at in [one.index(word.lower(), 1)]] + [(one, 0) for one in begun if end and word.isascii()]
        taken = next((one for one, at in candidates if _finds(compiled, one, at, at + len(word))), None)
        if taken:
            found[word] = taken
    return found


def _flags_of(node: ast.Call) -> int:
    """`re.IGNORECASE` when the call names it; no other flag moves a border."""
    said = {part.attr if isinstance(part, ast.Attribute) else getattr(part, "id", "") for argument in [*node.args[1:], *(one.value for one in node.keywords)] for part in walk(argument)}
    return int(re.IGNORECASE) if any(name in {"I", "IGNORECASE"} or name.lower() in {"_i", "ignorecase"} for name in said) else 0


def _counts_in(parsed: ParsedFile, readers: Sequence[str], people: Sequence[str]) -> Iterator[Finding]:
    """The counts of one file that are read as digits alone."""
    if parsed.tree is None or not ("\\d" in parsed.source or "[0-9]" in parsed.source):
        return
    for text, node, _ in _patterns(parsed.tree, readers):
        if groups := digits_only_counts(text, people):
            reason = marker_reason(parsed.lines, COUNT_MARKER, *own_lines(node))
            if not reason:
                said = f"{', '.join(groups)} takes a count as digits alone: of 1,386 it reads 1 or 386"
                yield Finding(parsed.rel, node.lineno, "digits-only-count", said + marker_hint(COUNT_MARKER, reason))


class _WordList(NamedTuple):
    """A pattern that lists short words: what a visit keeps of it. The files of words are read after the walk, so a visit hangs on its own file alone."""

    rel: str
    line: int
    pattern: str
    flags: int
    used: tuple[str, ...]
    reason: Optional[str]


def _word_lists_in(parsed: ParsedFile, readers: Sequence[str], min_words: int, short: int) -> Iterator[_WordList]:
    """The lists of short words of one file, without those that a marker explains."""
    if parsed.tree is None or "|" not in parsed.source:
        return
    for text, node, used in _patterns(parsed.tree, readers):
        if _short_words(text, min_words, short):
            reason = marker_reason(parsed.lines, WORD_MARKER, *own_lines(node))
            if not reason:
                yield _WordList(parsed.rel, node.lineno, text, _flags_of(node), tuple(sorted(used)), reason)


def _words_in(one: _WordList, known: Sequence[str], min_words: int, short: int) -> Iterator[Finding]:
    """The finding about one list, when a word of it is found inside a word of the files *known*."""
    if words := words_without_borders(one.pattern, known, one.flags, used=one.used, min_words=min_words, short=short):
        said = f"{', '.join(f'{word} is found in {other}' for word, other in words.items())}: put \\b around the list, \\w* behind the beginning of a word"
        yield Finding(one.rel, one.line, "word-without-border", said + marker_hint(WORD_MARKER, one.reason))


def _verdict(check: FileCheck, what: str, remedy: str) -> FileCheck:
    """*check* with a failure that lists its findings."""

    def report(found: list[Finding]) -> None:
        """Fail on any finding."""
        if found:
            raise AssertionError(f"{len(found)} {what}; {remedy}:\n  " + "\n  ".join(one.render() for one in found))

    return check.then(report)


def _count_check(
    root: _Roots,
    *,
    readers: Sequence[str] = (),
    people: Sequence[str] = PEOPLE,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    """The per-file form of the count gate."""
    return findings_check(root, lambda parsed: _counts_in(parsed, readers, people), min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)


@checked_per_file(_count_check)
def find_digits_only_counts(
    root: _Roots,
    *,
    readers: Sequence[str] = (),
    people: Sequence[str] = PEOPLE,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every pattern under *root* that takes a count as digits alone."""
    found: list[Finding] = run_check(_count_check(root, readers=readers, people=people, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))
    return found


def _count_assert(root: _Roots, *, remedy: str = "let the group take 1,386 as well", **settings: object) -> FileCheck:
    """The count gate with its verdict."""
    return _verdict(_count_check(root, **settings), "count(s) read without their thousands", remedy)  # type: ignore[arg-type]


@checked_per_file(_count_assert)
def assert_counts_read_thousands(
    root: _Roots,
    *,
    remedy: str = "let the group take 1,386 as well",
    readers: Sequence[str] = (),
    people: Sequence[str] = PEOPLE,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a pattern that takes a count as digits alone. *readers* are the project's own functions that compile a pattern."""
    run_check(_count_assert(root, remedy=remedy, readers=readers, people=people, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git))


def _word_check(
    root: _Roots,
    *,
    word_files: Sequence[Union[str, Path]],
    readers: Sequence[str] = (),
    min_words: int = 3,
    short: int = 4,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> FileCheck:
    """The per-file form of the word gate."""
    known = tuple(map(str, word_files))
    lists: list[_WordList] = []

    def finish(scan: ScanResult) -> list[Finding]:
        """Judge the lists of all files, sorted by path and line."""
        scan.assert_ok(allow_unparsed=allow_unparsed)
        return sorted((finding for one in lists for finding in _words_in(one, known, min_words, short)), key=lambda found: (found.path, found.line))

    return FileCheck(root, lambda parsed: lists.extend(_word_lists_in(parsed, readers, min_words, short)), finish, min_files=min_files, use_git=use_git)


@checked_per_file(_word_check)
def find_words_without_borders(
    root: _Roots,
    *,
    word_files: Sequence[Union[str, Path]],
    readers: Sequence[str] = (),
    min_words: int = 3,
    short: int = 4,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> list[Finding]:
    """Every list of words under *root* whose short words are found inside other words of *word_files* too."""
    found: list[Finding] = run_check(
        _word_check(root, word_files=word_files, readers=readers, min_words=min_words, short=short, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )
    return found


def _word_assert(root: _Roots, *, remedy: str = "give the words their borders", **settings: object) -> FileCheck:
    """The word gate with its verdict."""
    return _verdict(_word_check(root, **settings), "list(s) of words without borders", remedy)  # type: ignore[arg-type]


@checked_per_file(_word_assert)
def assert_word_lists_have_borders(
    root: _Roots,
    *,
    word_files: Sequence[Union[str, Path]],
    remedy: str = "give the words their borders",
    readers: Sequence[str] = (),
    min_words: int = 3,
    short: int = 4,
    min_files: int = 1,
    allow_unparsed: bool = False,
    use_git: Optional[bool] = None,
) -> None:
    """Fail on a list of words with a short one that is found inside another word of *word_files*."""
    run_check(
        _word_assert(root, word_files=word_files, remedy=remedy, readers=readers, min_words=min_words, short=short, min_files=min_files, allow_unparsed=allow_unparsed, use_git=use_git)
    )
