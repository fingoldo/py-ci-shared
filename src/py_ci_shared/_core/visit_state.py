"""What the ``visit`` of a per-file check adds to its lists and dictionaries for one file, told apart from what the other files added.

A check collects while it visits, and judges in ``finish``. When ``visit`` only ever adds, what it added for a file depends on that file alone and can be used
again while the file is the same (:mod:`py_ci_shared._core.visit_cache`). Nothing has to be declared for that: for the time of one visit each container that
the check collects in is replaced by a recorder, which takes what is put in and is asked for nothing else. A check that looks at what is there (``if name in
seen``) is one whose result for a file depends on the files before it: :class:`NotSeparable`, and it runs as it always did.
"""

from __future__ import annotations

import dis
import types
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from typing import Any, NamedTuple, Optional

from .packed import FactLog, FileFacts, LateDict, dumps

__all__ = ["AskedNames", "Collected", "NotSeparable", "has_state", "state_of"]


class NotSeparable(BaseException):
    """What a check collects cannot be told apart by file. Not an ``Exception``: a check that catches those must not swallow it."""

    def __init__(self, why: str, looked_at: Any = None) -> None:
        super().__init__(why)
        self.looked_at = looked_at


class AskedNames:
    """Names of the whole repository, such as those of its modules, for a visit that asks whether some of them are there.

    As a plain set they would be a setting of the check, and a new file would make every file be visited again. Of this one the cache keeps what the visits
    asked and what they were told, and only another answer makes the visits start anew. An answer must not go through a memo that other checks fill as well:
    the visit that finds it there has not asked."""

    def __init__(self, about: str, names: "Iterable[str]") -> None:
        self.about = about
        self._names = frozenset(names)
        self.told: "dict[str, bool]" = {}

    def __contains__(self, name: object) -> bool:
        there = name in self._names
        self.told[str(name)] = there
        return there

    def still(self, name: str, told: bool) -> bool:
        """Whether the answer about *name* is *told* today too."""
        return (name in self._names) is told

    def all_of_them(self) -> "list[str]":
        return sorted(self._names)


LOOKS = "a visit looks at what was collected before"


class _Recorder:
    """Stands in for a container. It is no list, set or dictionary, so that nothing written in C reads one past the methods below and finds it empty."""

    __slots__ = ("held",)
    held: Any

    def _looked(self, *_: Any, **__: Any) -> Any:
        raise NotSeparable(LOOKS, self)

    _refused: Any = _looked  # typed so that the recorders below can define some of these themselves
    __iter__ = __len__ = __bool__ = __contains__ = __getitem__ = __setitem__ = __delitem__ = __reversed__ = _refused
    __eq__ = __ne__ = __lt__ = __le__ = __gt__ = __ge__ = __hash__ = _refused
    __add__ = __radd__ = __sub__ = __rsub__ = __or__ = __ror__ = __and__ = __rand__ = __xor__ = __rxor__ = __mul__ = _refused
    __str__ = __repr__ = __format__ = __reduce_ex__ = __copy__ = __deepcopy__ = _refused

    def __getattr__(self, name: str) -> Any:
        return self._looked()


class _List(_Recorder):
    """A list, or a :class:`FactLog`."""

    __slots__ = ()

    def __init__(self) -> None:
        self.held = []

    def append(self, item: Any) -> None:
        self.held.append(item)

    def extend(self, items: "Iterable[Any]") -> None:
        self.held.extend(items)

    def __iadd__(self, items: "Iterable[Any]") -> "_List":  # type: ignore[misc]
        self.held.extend(items)
        return self


class _Set(_Recorder):
    __slots__ = ()

    def __init__(self) -> None:
        self.held = {}  # in the order things were added: a set of the check is iterated in an order that depends on it

    def add(self, item: Any) -> None:
        self.held[item] = None

    def update(self, *others: "Iterable[Any]") -> None:
        for other in others:
            self.held.update(dict.fromkeys(other))

    def __ior__(self, other: "Iterable[Any]") -> "_Set":  # type: ignore[misc]
        self.update(other)
        return self


class _Dict(_Recorder):
    """Records assignments, and containers that are made by ``setdefault`` or a ``defaultdict`` and joined to those of the other files."""

    __slots__ = ("joined", "make")

    def __init__(self, make: Optional[Callable[[], Any]] = None) -> None:
        self.make = make
        self.held = []  # (key, value) of an assignment, (key, recorder) of a container
        self.joined: "dict[Any, Any]" = {}

    def __setitem__(self, key: Any, value: Any) -> None:
        if type(value) is _Sum and type(self.joined.get(key)) is _Sum:  # ``counts[key] += 1``
            self.joined[key].held = value.held
        elif key in self.joined:
            self._looked()
        else:
            self.held.append((key, value))

    def update(self, *others: Any, **named: Any) -> None:
        for other in (*others, named):
            for key, value in dict(other).items():
                self[key] = value

    def __ior__(self, other: Any) -> "_Dict":  # type: ignore[misc]
        self.update(other)
        return self

    def _join(self, key: Any, fresh: Any) -> Any:
        if type(fresh) not in _RECORDERS or _size(fresh):
            self._looked()  # the first file decides what is there
        if key not in self.joined:
            if any(known == key for known, _ in self.held):
                self._looked()
            self.joined[key] = _RECORDERS[type(fresh)](fresh)
            self.held.append((key, self.joined[key]))
        return self.joined[key]

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if type(default) in _RECORDERS and type(default) is not int:
            return self._join(key, default)
        if key in self.joined:
            self._looked()
        self.held.append((key, _First((default,))))
        return _Recorder()  # what is there already is known when the files are put together

    def __getitem__(self, key: Any) -> Any:
        return self._looked() if self.make is None else self._join(key, self.make())


class _Counter(_Recorder):
    """``counts[key] += n`` and ``counts.update(...)``: a sum does not care which file came first."""

    __slots__ = ()

    def __init__(self) -> None:
        self.held = {}

    def __getitem__(self, key: Any) -> "_Sum":
        return _Sum(self.held.get(key, 0))

    def __setitem__(self, key: Any, value: Any) -> None:
        if type(value) is not _Sum:
            self._looked()
        self.held[key] = value.held

    def update(self, *others: Any, **named: Any) -> None:
        for other in (*others, named):
            for key, number in Counter(other).items():
                self.held[key] = self.held.get(key, 0) + number

    def __iadd__(self, other: Any) -> Any:  # type: ignore[misc]
        return self._looked()  # it drops what is not positive, which depends on the sum so far


class _Sum(_Recorder):
    """A number that can be added to: one of a :class:`_Counter`, or a ``nonlocal`` count."""

    __slots__ = ()

    def __init__(self, number: int = 0) -> None:
        self.held = number

    def __add__(self, more: Any) -> "_Sum":
        return _Sum(self.held + (more.held if type(more) is _Sum else more))

    __iadd__ = __radd__ = __add__

    def __sub__(self, less: Any) -> "_Sum":
        return _Sum(self.held - less)

    __isub__ = __sub__


class _Notes(_Recorder):
    """Stands in for a :class:`FileFacts`, of which a visit may only call ``note``."""

    __slots__ = ()

    def __init__(self) -> None:
        self.held = []

    def note(self, path: Any, value: Any) -> None:
        self.held.append((path, value))


#: The type of a container that a check starts with -> the recorder for it.
_RECORDERS: "dict[type, Callable[[Any], _Recorder]]" = {
    list: lambda _: _List(),
    FactLog: lambda _: _List(),
    set: lambda _: _Set(),
    dict: lambda _: _Dict(),
    LateDict: lambda _: _Dict(),
    defaultdict: lambda real: _Dict(real.default_factory),
    Counter: lambda _: _Counter(),
    FileFacts: lambda _: _Notes(),
    int: lambda _: _Sum(),
}
_EMPTY: "dict[str, Callable[[], Any]]" = {"_List": list, "_Set": set, "_Dict": dict, "_Counter": Counter, "_Sum": int}


class _Joined(tuple):  # type: ignore[type-arg]
    """What a recorder in a dictionary held: the kind and the content. A class of its own, so that no value of a check is taken for one."""

    __slots__ = ()


class _First(tuple):  # type: ignore[type-arg]
    """A value that only the first file to give one puts in."""

    __slots__ = ()


class _Written(NamedTuple):
    """What a visit added to a :class:`FactLog` or a :class:`LateDict`, in the bytes that these hold: another run puts it in without making the objects."""

    number: int  # of them
    items: bytes


def _plain(recorder: _Recorder) -> Any:
    """What *recorder* holds as ordinary values."""
    if type(recorder) is _Dict:
        return [(key, _Joined((type(item).__name__, _plain(item))) if isinstance(item, _Recorder) else item) for key, item in recorder.held]
    return list(recorder.held) if type(recorder) is _Set else recorder.held


def _add(real: Any, plain: Any, own: Any = None) -> None:
    """Put what one visit added into the container of the check. *own* is the path of the visited file."""
    if isinstance(real, (list, FactLog)):
        real.extend(plain)
    elif isinstance(real, (set, Counter)):
        real.update(plain)
    elif isinstance(real, FileFacts):
        for path, value in plain:
            real.note(own if path is None else path, value)
    else:
        for key, value in plain:
            if type(value) is _First:
                real.setdefault(key, value[0])
                continue
            if type(value) is not _Joined:
                real[key] = value
                continue
            kind, content = value
            there = real[key] if key in real else _EMPTY[kind]()
            if kind == "_Sum":
                there += content
            else:
                _add(there, content)
            real[key] = there


def _functions(visit: Callable[..., Any]) -> "Iterator[types.FunctionType]":
    """*visit* and every function that it reaches through closures."""
    pending, seen = [visit], set()
    while pending:
        function = pending.pop()
        if id(function) in seen:
            continue
        seen.add(id(function))
        if not isinstance(function, types.FunctionType):
            continue
        yield function
        pending.extend(_content(cell) for cell in function.__closure__ or ())


def _content(cell: Any) -> Any:
    try:
        return cell.cell_contents
    except ValueError:  # best-effort: a name that is not bound yet holds nothing
        return None


def _written_cells(function: types.FunctionType) -> "set[str]":
    """The names of the enclosing scope that *function* assigns to (``nonlocal``)."""
    return {str(step.argval) for step in dis.get_instructions(function) if step.opname == "STORE_DEREF" and step.argval in function.__code__.co_freevars}


class _Place:
    """Where a check holds a container: in a variable of the enclosing scope, an attribute of an object or an item of a list."""

    __slots__ = ("_key", "_owner")

    def __init__(self, owner: Any, key: Any = None) -> None:
        self._owner = owner
        self._key = key

    def read(self) -> Any:
        if self._key is None:
            return self._owner.cell_contents
        return self._owner[self._key] if isinstance(self._key, int) else getattr(self._owner, self._key)

    def write(self, value: Any) -> None:
        if self._key is None:
            self._owner.cell_contents = value
        elif isinstance(self._key, int):
            self._owner[self._key] = value
        else:
            object.__setattr__(self._owner, self._key, value)


_MOST_ITEMS = 64  # a longer list is no list of containers


def _parts(value: Any) -> "list[tuple[_Place, Any]]":
    """The places in *value* that may hold a container."""
    if type(value) in (list, tuple):
        return [(_Place(value, number), item) for number, item in enumerate(value)] if type(value) is list and len(value) <= _MOST_ITEMS else []
    if type(value) in _RECORDERS or not has_state(value):
        return []
    return [(_Place(value, name), item) for name, item in state_of(value).items()]


def has_state(value: Any) -> bool:
    """Whether *value* is an object of a class written in Python, which is what its attributes are."""
    kind = type(value)
    return kind.__flags__ & _HEAP_TYPE != 0 and not isinstance(value, (type, BaseException)) and kind.__module__ not in ("re", "pathlib", "enum") and not hasattr(kind, "__next__")


_HEAP_TYPE = 1 << 9


def state_of(value: Any) -> "dict[str, Any]":
    """The attributes of an object by name."""
    names: "list[str]" = []
    for kind in type(value).__mro__:
        slots = vars(kind).get("__slots__", ())
        names += [slots] if isinstance(slots, str) else slots
    found = {name: getattr(value, name) for name in names if name not in ("__dict__", "__weakref__") and hasattr(value, name)}
    found.update(getattr(value, "__dict__", {}))
    return found


class Collected:
    """The containers that a check collects in, found from the closure of its ``visit`` before the first file: those that are empty then, in a variable, in an
    attribute of an object or in a list, and ``nonlocal`` counts."""

    def __init__(self, visit: Callable[..., Any]) -> None:
        self._places: "list[tuple[_Place, int]]" = []  # with the number of the container there: two functions may know one container by two names
        self._real: "list[Any]" = []
        self._numbers: "dict[int, int]" = {}
        self._names: "dict[int, str]" = {}  # the variable through which a container was found
        self._counts: "list[Any]" = []  # the cells of the counts
        if not isinstance(visit, types.FunctionType):
            raise NotSeparable(f"{type(visit).__name__} is no plain function")
        seen: "set[int]" = set()
        for function in _functions(visit):
            written = _written_cells(function)
            for name, cell in zip(function.__code__.co_freevars, function.__closure__ or ()):
                if id(cell) not in seen:
                    seen.add(id(cell))
                    self._look(name, cell, name in written, seen)

    def _look(self, name: str, cell: Any, is_written: bool, seen: "set[int]") -> None:
        value = _content(cell)
        if type(getattr(value, "__self__", None)) in _RECORDERS:
            raise NotSeparable(f"{name} is a method of a container")
        if is_written and type(value) is int:
            self._counts.append(cell)
            self._places.append((_Place(cell), len(self._real)))
            self._real.append(value)
            return
        if is_written and (type(value) not in _RECORDERS or _size(value)):
            raise NotSeparable(f"a visit assigns to {name}, which is no count")
        pending = [(_Place(cell), value)]
        while pending:
            place, held = pending.pop()
            if type(held) in _RECORDERS and type(held) is not int and not _size(held):
                number = self._numbers.setdefault(id(held), len(self._real))
                if number == len(self._real):
                    self._names[number] = name
                    self._real.append(held)
                self._places.append((place, number))
            elif id(held) not in seen:
                seen.add(id(held))
                pending.extend(_parts(held))

    def holds(self, value: Any) -> bool:
        """Whether *value* is a container that is collected in, or the cell of a count."""
        return id(value) in self._numbers or any(value is cell for cell in self._counts)

    def record(self, visit: Callable[[], Any], own: Any = None) -> "list[Any]":
        """Call *visit* and return what it added, which is not added to the check yet. *own* is the path of the file that it visits."""
        recorders = [_RECORDERS[type(real)](real) for real in self._real]
        for place, number in self._places:
            place.write(recorders[number])
        try:
            visit()
            for place, number in self._places:
                held = place.read()
                if type(held) is _Sum:  # a count is another object after each addition
                    recorders[number] = held
                elif held is not recorders[number]:
                    raise NotSeparable("a visit puts another container in the place of the one that is collected in")
        except NotSeparable as exc:
            name = next((self._names[number] for number, recorder in enumerate(recorders) if recorder is exc.looked_at and number in self._names), None)
            if name is None:
                raise
            hint = "a setting that is empty has to be a tuple or a frozenset, and what is known of one file belongs in a variable of the visit"
            raise NotSeparable(f"{LOOKS}, in {name}: {hint}") from None
        finally:
            for place, number in self._places:
                place.write(self._real[number])
        for recorder in recorders:
            if type(recorder) is _Notes and own is not None:
                recorder.held = [(None if path is own or path == own else path, value) for path, value in recorder.held]
        return [_plain(recorder) for recorder in recorders]

    def written(self, added: "list[Any]") -> "list[Any]":
        """What :meth:`record` returned, in the form in which another run takes it soonest."""
        return [self._as_held(real, plain) if plain else plain for real, plain in zip(self._real, added)]

    @staticmethod
    def _as_held(real: Any, plain: Any) -> Any:
        if type(real) is not FactLog and (type(real) is not LateDict or any(type(value) in (_First, _Joined) for _, value in plain)):
            return plain
        return _Written(len(plain), b"".join(map(dumps, plain)))

    def add(self, added: "list[Any]", own: Any = None) -> None:
        """Give the check what :meth:`record` returned, or what :meth:`written` made of it in an earlier run."""
        for number, plain in enumerate(added):
            if not plain:
                continue
            if type(plain) is _Written:
                real = self._real[number]
                (real.append_packed if isinstance(real, FactLog) else real.update_packed)(*plain)
                continue
            if isinstance(self._real[number], int):
                self._real[number] += plain
                next(place for place, held in self._places if held == number).write(self._real[number])
            else:
                _add(self._real[number], plain, own)


def _size(value: Any) -> int:
    """How much *value* holds, without making a packed one unpack itself."""
    if isinstance(value, LateDict):
        return len(value._log) if value._read is None else len(value._read)
    if isinstance(value, FileFacts):
        return value._empties + len(value._noted)
    return value if isinstance(value, int) else len(value)
