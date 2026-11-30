"""Every walk over a class's own namespace survives another thread writing that class.

CPython 3.14 writes ``__annotations_cache__`` into a class on the first read of its
``__annotations__``, so any thread can grow a namespace another thread is walking. On
2026-11-30 that killed an owner start in agent-comms with "dictionary changed size during
iteration" from MroDispatch's walk."""

from __future__ import annotations

import sys
import threading
from abc import abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from metaclass_registry.abstract_hooks import AbstractHooksMeta
from metaclass_registry.mro_dispatch import MroDispatch, handles
from metaclass_registry.own_declarations import OwnDeclarations


class Dispatching(MroDispatch):
    @handles(int)
    def number(self, value: int) -> int:
        return value


class Hooked(metaclass=AbstractHooksMeta):
    @abstractmethod
    def hook(self) -> None: ...


class Declaring(OwnDeclarations):
    pass


@contextmanager
def written_meanwhile(cls: type) -> Iterator[None]:
    """Another thread adding and removing attributes on ``cls`` as fast as it can."""
    stop = threading.Event()

    def write() -> None:
        while not stop.is_set():
            for index in range(64):
                setattr(cls, f"written_{index}", index)
            for index in range(64):
                delattr(cls, f"written_{index}")

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    writer = threading.Thread(target=write)
    writer.start()
    try:
        yield
    finally:
        stop.set()
        writer.join()
        sys.setswitchinterval(interval)


WALKS: dict[str, tuple[type, Callable[[type], object]]] = {
    "MroDispatch resolution": (Dispatching, lambda cls: cls._resolved.declarations),
    "AbstractHooksMeta class creation": (Hooked, lambda cls: type(cls)(cls.__name__, (cls,), {})),
    "OwnDeclarations.declared_of": (Declaring, lambda cls: tuple(cls.declared_of(int))),
}


@pytest.mark.parametrize("walk", WALKS)
def test_a_walk_reads_each_namespace_once_while_another_thread_writes_it(walk: str) -> None:
    written, read = WALKS[walk]
    with written_meanwhile(written):
        for index in range(5000):
            read(type(written)(f"{written.__name__}{index}", (written,),
                               {f"declared_{slot}": slot for slot in range(30)}))
