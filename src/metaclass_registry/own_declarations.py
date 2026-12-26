"""Declarations each class states in its own body, read along the class's MRO."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import TypeVar

_ABSENT = object()
_Kind = TypeVar("_Kind")


def own_namespace(cls: type) -> dict[str, object]:
    """What ``cls`` declares in its own body, read in one step.

    Any thread can write a class's namespace at any time (CPython 3.14 adds
    ``__annotations_cache__`` on the first read of ``__annotations__``), and a walk over the
    live namespace then raises "dictionary changed size during iteration". Copying it is one
    C-level step, so every walk reads this copy instead."""
    return vars(cls).copy()


class OwnDeclarations:
    """A class reads what each of its bases declared for itself under one attribute name.

    Inheritance answers "the nearest declaration"; these answer "every class's own
    declaration", the question a capability composed through several parents asks.
    """

    @classmethod
    def own_declarations(
        cls, name: str, bases: Iterable[type] | None = None
    ) -> Iterator[tuple[type, object]]:
        """Each base, in MRO order unless ``bases`` gives another order or scope, with the
        value it declares in its own body; bases that declare nothing are skipped."""
        for base in cls.__mro__ if bases is None else bases:
            if (declared := vars(base).get(name, _ABSENT)) is not _ABSENT:
                yield base, declared

    @classmethod
    def declared_items(cls, name: str, bases: Iterable[type] | None = None) -> Iterator[object]:
        """Every item of every base's own declared collection, in that order."""
        for _, declared in cls.own_declarations(name, bases):
            if not isinstance(declared, Iterable):
                raise TypeError(f"{name!r} declaration on {cls.__name__} must be iterable")
            yield from declared

    @classmethod
    def declared_of(cls, kind: type[_Kind], bases: Iterable[type] | None = None) -> Iterator[_Kind]:
        """Every value of ``kind`` each base declares in its own body, in that order."""
        for base in cls.__mro__ if bases is None else bases:
            for value in own_namespace(base).values():
                if isinstance(value, kind):
                    yield value

    @classmethod
    def declared_union(cls, name: str, bases: Iterable[type] | None = None) -> tuple[object, ...]:
        """The declared items, each once, nearest declaration first."""
        return tuple(dict.fromkeys(cls.declared_items(name, bases)))
