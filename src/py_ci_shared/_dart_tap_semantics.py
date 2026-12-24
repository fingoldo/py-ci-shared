"""What ``dart_scanners.scan_tappable_semantics`` looks for: size, role and name of everything that takes a press."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence

from ._core.shared_helpers import line_of_index as _line_of
from ._dart_source import (
    _balanced_body,
    _enclosing_calls,
    _enclosing_semantics_args,
    _key,
    _mask_strings,
    _rekey,
    _strip_comments,
    _top_level_args,
)

__all__ = ["scan_tappable_semantics"]

Reader = Callable[[str], str]


# --------------------------------------------------------------------------------------------
# M11 - tappable and semantics hygiene

_SPINNER = re.compile(r"CircularProgressIndicator\s*\(")
_TAPPABLE = re.compile(r"\b(?:InkWell|GestureDetector)\s*\(")
_ON_TAP = re.compile(r"\bonTap:\s*(?!null)")
_ON_DOUBLE_TAP = re.compile(r"\bonDoubleTap:\s*(?!null)")
# Either the shared helper, or an explicit constraint naming the same constant: a widget that
# writes `ConstrainedBox(minHeight: AppConstants.minTapTarget)` has done the thing the helper
# exists to do, and demanding the helper by name would be a style rule wearing an a11y label.
_MIN_TAP_TARGET = re.compile(r"\bMinTapTargetBox\s*\(|\bminTapTarget\b")
# Any announced ROLE, not just `button: true`: a segmented control is correctly announced with
# inMutuallyExclusiveGroup/checked, and a like button with toggled. Demanding `button: true`
# everywhere would push widgets towards the WRONG role.
# Matched against the top-level arguments of a Semantics that ENCLOSES the widget (bracket nesting, not a window).
_SEMANTICS_ROLE_ARG = re.compile(r"\b(?:button:\s*true|link:\s*true|inMutuallyExclusiveGroup:|checked:|selected:|toggled:)")
_SEMANTICS_LABEL_ARG = re.compile(r"\blabel:")
_NAMED_CONTEXT_PARAM = re.compile(r"\{[^}]*?required\s+BuildContext\s+context\b", re.DOTALL)
_BUILD_HELPER = re.compile(r"\bWidget\s+_build\w*\s*\(")
_TOOLTIP_MESSAGE = re.compile(r"\b(\w*Tooltip)\s*\(\s*message:\s*([^,\n]+)")
# The widget that PROVIDES the minimum tap target cannot be asked to wrap itself in one.
_TAP_TARGET_HELPER_FILES = ("min_tap_target_box",)
# Either spelling closes the double announcement: `excludeFromSemantics` on the tooltip drops the
# tooltip's own node, and `excludeSemantics` on the enclosing Semantics drops every descendant's.
_EXCLUDE_FROM_SEMANTICS = re.compile(r"exclude(?:FromSemantics|Semantics):\s*true")
# A project's own tooltip, and the state class that builds it when it is stateful.
_TOOLTIP_CLASS = re.compile(r"\bclass\s+(\w*Tooltip)\b[^{]*\{|\bclass\s+\w+\s+extends\s+State<(\w*Tooltip)>[^{]*\{")
_TOOLTIP_CALL = re.compile(r"\b(\w*Tooltip)\s*\(")


# A project widget that guarantees a smaller-than-48 but still WCAG 2.5.8 AA target (24x24) counts as wrapping only
# when the caller names it AND its own definition, found in the scanned files, constrains BOTH minWidth and minHeight
# to at least 24. Naming a widget that does not is a finding, so a configured name cannot exempt an ordinary button.
_WCAG_AA_MIN_TARGET = 24
_MIN_DIMENSION = re.compile(r"\bmin(Width|Height):\s*(?:(\d+(?:\.\d+)?)\b|[\w.]*minTapTarget\b)")
# These let their child be smaller than the room they were given, so a minimum above them does not reach the child.
_LOOSENS_CHILD = re.compile(r"\b(?:Center|Align)\s*\(")
# The inline-text exemption: WCAG 2.5.8 exempts a target that sits in a sentence of text. It is a comment directly
# above the tappable with a reason, and it holds only when the tappable's child is text and nothing else.
_INLINE_TEXT_MARKER = re.compile(r"^\s*//\s*tap-target:\s*inline-text\b\s*-?\s*(.*)$")
_INLINE_REASON_MIN_CHARS = 10
_TEXT_ONLY_CALLEES = frozenset(
    {"Semantics", "MergeSemantics", "ExcludeSemantics", "Text", "RichText", "TextSpan", "TextStyle", "TextDecoration", "DefaultTextStyle", "Theme"}
)
_TEXT_CALLEES = frozenset({"Text", "RichText", "TextSpan"})
_CALLEE = re.compile(r"\b([A-Z]\w*)(?:\.\w+)?\s*\(")


def _definition_body(clean: str, name: str) -> str | None:
    """The body of ``class <name>`` or of a function ``Widget <name>(...)`` in *clean*, or None."""
    m = re.search(r"\bclass\s+" + re.escape(name) + r"\b[^{]*\{", clean)
    if m:
        return _balanced_body(clean, m.end() - 1)
    m = re.search(r"\bWidget\s+" + re.escape(name) + r"\s*\(", clean)
    if m is None:
        return None
    after_params = m.end() + len(_balanced_body(clean, m.end() - 1, "(", ")")) + 1
    tail = clean[after_params:]
    if tail.lstrip().startswith("=>"):
        end = tail.find(";")
        return tail if end == -1 else tail[:end]
    brace = tail.find("{")
    return _balanced_body(tail, brace) if brace != -1 else None


def _guarantees_aa_target(body: str) -> bool:
    """Whether *body* constrains both minWidth and minHeight to at least the WCAG 2.5.8 AA 24px."""
    ok = {"Width": False, "Height": False}
    for m in _MIN_DIMENSION.finditer(body):
        if m.group(2) is None or float(m.group(2)) >= _WCAG_AA_MIN_TARGET:
            ok[m.group(1)] = True
    return ok["Width"] and ok["Height"]


def _target_fault(body: str) -> str | None:
    """Why the wrapper defined by *body* does not give the widget inside it a 24x24 target, or None when it does."""
    if not _guarantees_aa_target(body):
        return "does not constrain both minWidth and minHeight to at least 24"
    takes_the_press = any(_guarantees_aa_target(_balanced_body(body, m.end() - 1, "(", ")")) for m in _TAPPABLE.finditer(body))
    if _LOOSENS_CHILD.search(body) and not takes_the_press:
        return "centres its child inside the minimum and takes no press itself, so a press beside the child is lost"
    return None


def _verified_target_wrappers(cleaned: dict[str, str], target_wrappers: Sequence[str], found: dict[str, str]) -> frozenset[str]:
    """The configured wrappers whose definitions guarantee a 24x24 target; a finding for each one that does not."""
    verified = set()
    for name in target_wrappers:
        bodies = [b for b in (_definition_body(clean, name) for clean in cleaned.values()) if b is not None]
        why = next((fault for fault in map(_target_fault, bodies) if fault), None) if bodies else "is defined in none of the scanned files"
        if why is None:
            verified.add(name)
            continue
        found[f"target_wrappers:{name}#0"] = f"configured tap-target wrapper {name} {why} - it cannot stand in for MinTapTargetBox"
    return frozenset(verified)


def _inside_definition_of(clean: str, names: Iterable[str]) -> list[tuple[int, int]]:
    """Where *clean* defines each of *names*: the widget that PROVIDES a target is not asked to stand in one."""
    bodies = [b for b in (_definition_body(clean, name) for name in names) if b]
    return [(clean.index(b), clean.index(b) + len(b)) for b in bodies]


def _silent_tooltips(cleaned: dict[str, str]) -> frozenset[str]:
    """The project's own tooltips that stay out of the semantics tree: every tooltip their definition builds says so, or is one of them."""
    built: dict[str, list[tuple[str, bool]]] = {}
    for clean in cleaned.values():
        masked = _mask_strings(clean)
        for m in _TOOLTIP_CLASS.finditer(masked):
            name = m.group(1) or m.group(2)
            body = _balanced_body(masked, m.end() - 1)
            built.setdefault(name, []).extend(
                (call.group(1), bool(_EXCLUDE_FROM_SEMANTICS.search(_top_level_args(body, call.end() - 1))))
                for call in _TOOLTIP_CALL.finditer(body)
                if call.group(1) != name
            )
    silent: set[str] = set()
    while True:
        more = {name for name, calls in built.items() if name not in silent and calls and all(quiet or inner in silent for inner, quiet in calls)}
        if not more:
            return frozenset(silent)
        silent |= more


def _inline_text_exemption(source: str, clean: str, start: int) -> str | None:
    """None when no inline-text marker sits directly above the tappable at *start*, ``"ok"`` when a valid one does,
    and the reason it is invalid otherwise."""
    lines = source.split("\n")
    i = clean.count("\n", 0, start) - 1
    marker = None
    while i >= 0 and lines[i].lstrip().startswith("//"):
        marker = _INLINE_TEXT_MARKER.match(lines[i])
        if marker:
            break
        i -= 1
    if marker is None:
        return None
    if len(marker.group(1).strip()) < _INLINE_REASON_MIN_CHARS:
        return "the inline-text marker gives no reason"
    args = _balanced_body(_mask_strings(clean), clean.find("(", start), "(", ")")
    child = re.search(r"\bchild:", args)
    widgets = {m.group(1) for m in _CALLEE.finditer(args[child.end() :])} if child else set()
    others = sorted(widgets - _TEXT_ONLY_CALLEES)
    if others or not widgets & _TEXT_CALLEES:
        return "its child is not text alone (" + (", ".join(others) or "no Text") + ")"
    return "ok"


def _report_small_target(found: dict[str, str], rel: str, source: str, clean: str, start: int) -> None:
    line = _line_of(clean, start)
    verdict = _inline_text_exemption(source, clean, start)
    if verdict == "ok":
        return
    if verdict is not None:
        found[_key(found, rel)] = f"invalid inline-text tap-target exemption (line {line}) - {verdict}"
        return
    found[_key(found, rel)] = f"tappable with no MinTapTargetBox (line {line}) - the visible target can be smaller than the 48x48 minimum"


def _check_spinner_labels(found: dict[str, str], rel: str, clean: str, masked: str) -> None:
    """CircularProgressIndicator with no semanticsLabel of its own or on an enclosing Semantics."""
    for m in _SPINNER.finditer(clean):
        body = _balanced_body(clean, clean.find("(", m.end() - 1), "(", ")")
        # A Semantics(label:) wrapper already names it; adding semanticsLabel as well would
        # announce the same thing twice, which is the defect the tooltip rule below catches.
        # The wrapper is found by bracket nesting, not a character window: a label far above
        # on the spinner's own ancestor counts, one on a sibling above it does not.
        labelled_ancestor = any(_SEMANTICS_LABEL_ARG.search(args) for args in _enclosing_semantics_args(masked, m.start()))
        if "semanticsLabel" not in body and not labelled_ancestor:
            found[_key(found, rel)] = (
                f"CircularProgressIndicator with no semanticsLabel (line "
                f"{_line_of(clean, m.start())}) - a screen reader announces nothing while the "
                f"user waits"
            )


def _tappables_in(clean: str, press_wrappers: Sequence[str]) -> list[re.Match[str]]:
    """Every InkWell and GestureDetector, and every use of one of *press_wrappers* in the place of the detector it builds."""
    names = "|".join(["InkWell", "GestureDetector", *map(re.escape, press_wrappers)])
    inside = _inside_definition_of(clean, press_wrappers)
    return [m for m in re.finditer(rf"\b(?:{names})\s*\(", clean) if not any(a <= m.start() < b for a, b in inside)]


def _check_tappables(found: dict[str, str], rel: str, source: str, clean: str, masked: str, wrappers: set[str], press_wrappers: Sequence[str]) -> None:
    """Tap-target size, announced role and onTap/onDoubleTap rules for every tappable widget in one file."""
    defines_tap_helper = any(name in rel for name in _TAP_TARGET_HELPER_FILES)
    definitions = _inside_definition_of(clean, wrappers)
    for m in _tappables_in(clean, press_wrappers):
        body = _balanced_body(clean, clean.find("(", m.end() - 1), "(", ")")
        if not _ON_TAP.search(body) or defines_tap_helper:
            continue
        window_start = max(0, m.start() - 600)
        before = clean[window_start : m.start()]
        wrapped = any(name in wrappers for name, _ in _enclosing_calls(masked, m.start())) or any(a <= m.start() < b for a, b in definitions)
        if not wrapped and not _MIN_TAP_TARGET.search(body) and not _MIN_TAP_TARGET.search(before):
            _report_small_target(found, rel, source, clean, m.start())
        _check_tap_semantics(found, rel, clean, masked, m.start(), body)


def _check_tap_semantics(found: dict[str, str], rel: str, clean: str, masked: str, start: int, body: str) -> None:
    """GestureDetector announced role, and onTap together with onDoubleTap, for the tappable at *start*."""
    # InkWell announces itself as a button; GestureDetector does not, which is the
    # whole difference this rule is about.
    is_gesture_detector = not clean[start:].startswith("InkWell")
    announced = any(_SEMANTICS_ROLE_ARG.search(args) for args in _enclosing_semantics_args(masked, start))
    if is_gesture_detector and not announced and "Semantics(" not in body:
        found[_key(found, rel)] = (
            f"{clean[start:].split('(')[0].strip()} with no announced role (line {_line_of(clean, start)}) - "
            f"unlike InkWell it announces nothing, so a screen reader reads the contents "
            f"and not that they are actionable"
        )
    if _ON_DOUBLE_TAP.search(body):
        found[_key(found, rel)] = (
            f"onTap and onDoubleTap on one gesture detector (line "
            f"{_line_of(clean, start)}) - the single tap is delayed waiting for a "
            f"second, and the double tap is undiscoverable"
        )


def _check_build_helper_context(found: dict[str, str], rel: str, clean: str) -> None:
    """A ``_build`` helper whose BuildContext is a NAMED parameter."""
    for m in _BUILD_HELPER.finditer(clean):
        # The parameter list, not "up to the next brace": a named-parameter group opens with
        # `{` immediately after `(`, so slicing to the first brace cut the very text this rule
        # is about.
        params = _balanced_body(clean, m.end() - 1, "(", ")")
        if _NAMED_CONTEXT_PARAM.search(params):
            found[_key(found, rel)] = (
                f"_build helper takes BuildContext as a NAMED parameter (line "
                f"{_line_of(clean, m.start())}) - the convention everywhere else is first "
                f"positional"
            )


def _check_tooltip_duplicates(found: dict[str, str], rel: str, clean: str, silent: frozenset[str]) -> None:
    """A tooltip message equal to the neighbouring semantics label without excludeFromSemantics, here or in the tooltip's own definition."""
    for m in _TOOLTIP_MESSAGE.finditer(clean):
        if m.group(1) in silent:
            continue
        window = clean[max(0, m.start() - 300) : m.start() + 300]
        label_match = re.search(r"\blabel:\s*([^,\n]+)", window)
        if label_match and label_match.group(1).strip() == m.group(2).strip() and not _EXCLUDE_FROM_SEMANTICS.search(window):
            found[_key(found, rel)] = (
                f"tooltip duplicates the semantics label (line {_line_of(clean, m.start())}) " f"with no excludeFromSemantics - the name is announced twice"
            )


def _undefined_press_wrappers(cleaned: dict[str, str], press_wrappers: Sequence[str]) -> dict[str, str]:
    """A finding for each configured name that no scanned file defines with a GestureDetector in it: the rule would look for nothing."""
    problems = {}
    for name in press_wrappers:
        bodies = [b for b in (_definition_body(clean, name) for clean in cleaned.values()) if b is not None]
        if not any("GestureDetector" in b for b in bodies):
            problems[f"press_wrappers:{name}#0"] = f"configured press wrapper {name} is defined in none of the scanned files with a GestureDetector"
    return problems


def scan_tappable_semantics(files: Iterable[str], read: Reader, *, target_wrappers: Sequence[str] = (), press_wrappers: Sequence[str] = ()) -> dict:
    """Interactive-affordance rules: see the module docstring.

    *target_wrappers* names project widgets (or ``Widget name(...)`` helpers) that guarantee a compact WCAG 2.5.8 AA
    target. Each counts as wrapping a tappable only if its definition in *files* sets both ``minWidth`` and
    ``minHeight`` to at least 24; a name whose definition does not, or is missing, is itself a finding. So is one that
    centres its child inside that minimum without taking the press itself: the room is there, a press in it is lost.

    *press_wrappers* names project widgets that build the GestureDetector for others and leave the name, the role and the
    size to them. The definition is not asked for those; every use of the widget is, as if the detector stood there.

    A tappable whose child is text alone, inline in a sentence, may instead carry ``// tap-target: inline-text -
    <reason>`` on the comment lines directly above it (WCAG 2.5.8's inline exemption). A marker with no reason, or on
    a tappable whose child holds any widget other than text and semantics, is a finding.
    """
    found: dict[str, str] = {}
    files = list(files)
    sources = {rel: read(rel) for rel in files}
    cleaned = {rel: _strip_comments(src) for rel, src in sources.items()}
    wrappers = {"MinTapTargetBox"} | _verified_target_wrappers(cleaned, target_wrappers, found)
    found.update(_undefined_press_wrappers(cleaned, press_wrappers))
    silent = _silent_tooltips(cleaned)
    for rel in files:
        source = sources[rel]
        clean = cleaned[rel]
        masked = _mask_strings(clean)
        _check_spinner_labels(found, rel, clean, masked)
        _check_tappables(found, rel, source, clean, masked, wrappers, press_wrappers)
        _check_build_helper_context(found, rel, clean)
        _check_tooltip_duplicates(found, rel, clean, silent)
    return _rekey(found)
