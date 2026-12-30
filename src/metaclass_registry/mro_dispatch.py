"""Class-owned handlers and functional projections, composed along the value's C3 MRO."""

from __future__ import annotations

import sys
from collections.abc import Callable, Collection, Iterable, Iterator
from functools import cached_property
from typing import Any, ClassVar, TypeVar
from weakref import WeakKeyDictionary

from metaclass_registry.own_declarations import own_namespace

Handler = TypeVar("Handler", bound=Callable[..., Any])
Value = TypeVar("Value")


def handles(*classes: type) -> Callable[[Handler], Handler]:
    """Declare the nominal cases handled by a consumer method."""

    def decorate(handler: Handler) -> Handler:
        handler.__handled_classes__ = classes  # type: ignore[attr-defined]
        return handler

    return decorate


Declarations = tuple[tuple[str, tuple[type, ...]], ...]


class ResolvedHandlers:
    """One consumer class's resolved declarations, filled on first use.

    Each class gets its holder when it is created, so resolving writes nothing into the
    classes it walks; it reads each ancestor's namespace as one copy, so another thread
    writing a class meanwhile cannot break the walk."""

    def __init__(self, owner: type[MroDispatch]) -> None:
        self.owner = owner

    @cached_property
    def declarations(self) -> Declarations:
        # Select effective declarations once, including unannotated overrides
        # which suppress an inherited handler. Keep names rather than bound
        # methods: each invocation still borrows its own instance's behavior.
        methods: dict[str, object] = {}
        for ancestor in self.owner.__mro__:
            for name, method in own_namespace(ancestor).items():
                methods.setdefault(name, method)
        return tuple(
            (name, classes)
            for name, method in methods.items()
            if (classes := getattr(method, "__handled_classes__", ()))
        )


class _HandlerDeclarations:
    """Resolve effective @handles declarations lazily, once per consumer class."""

    def __get__(self, instance: object, owner: type[MroDispatch]) -> Declarations:
        return owner._resolved.declarations


class MroDispatch:
    """Invoke specific handlers before base handlers; consumer overrides win.

    The method declarations are the authority. No global registry, registration
    order, or event-name roster participates in dispatch. A diamond ancestor is
    visited once by Python's MRO. A returned replacement flows to later handlers;
    ``DISCARD`` ends the pipeline without returning a value to its caller.
    """

    _handler_declarations = _HandlerDeclarations()
    _resolved: ClassVar[ResolvedHandlers]
    _handler_names: ClassVar[dict[type, tuple[str, ...]]]
    _primary_handlers: ClassVar[dict[type, Callable[..., Any]]]
    DISCARD: ClassVar[object] = object()

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        cls._resolved = ResolvedHandlers(cls)
        cls._handler_names = {}
        cls._primary_handlers = {}
        defined = own_namespace(cls)
        inherited = frozenset(
            name
            for base in cls.__bases__
            for name in _SHADOWED_METHODS.get(base, ())
            if name not in defined
        )
        annotated = frozenset(
            name
            for name in _own_annotation_names(cls)
            if name in _PUBLIC_METHODS and name not in defined
        )
        shadowed = inherited | annotated
        if shadowed:
            _SHADOWED_METHODS[cls] = shadowed

    @classmethod
    def handler_names_for(cls, value_type: type) -> Iterator[str]:
        """Resolve a declaration directly; instance dispatch uses the same lookup."""
        return iter(cls.resolved_handler_names(value_type))

    @classmethod
    def resolved_handler_names(cls, value_type: type) -> tuple[str, ...]:
        """The handlers this consumer declares for a value type, most specific first.

        The consumer's declarations and the value type's MRO are both fixed when their
        classes are created, so the pair is resolved once and every dispatch reads it.
        """
        cache = cls._handler_names
        try:
            return cache[value_type]
        except KeyError:
            names = cache[value_type] = tuple(
                name
                for capability in value_type.__mro__
                for name, classes in cls._handler_declarations
                if capability in classes
            )
            return names

    @classmethod
    def handler_for(cls, value_type: type) -> Callable[..., Any]:
        """The most specific class-level handler declared for ``value_type`` (memoized)."""
        cache = cls._primary_handlers
        try:
            return cache[value_type]
        except KeyError:
            names = cls.resolved_handler_names(value_type)
            if not names:
                raise StopIteration(
                    f"{cls.__qualname__} declares no @handles(...) handler "
                    f"for {value_type.__qualname__}"
                )
            handler: Callable[..., Any] = getattr(cls, names[0])
            cache[value_type] = handler
            return handler

    @classmethod
    def project(cls, value: object, *args: object, **kwargs: object) -> Any:
        """Project ``value`` through its most specific class-level ``@handles`` handler."""
        return cls.project_type(type(value), *args, _subject=value, **kwargs)

    @classmethod
    def project_type(
        cls,
        value_type: type,
        *args: object,
        _subject: object = ...,
        **kwargs: object,
    ) -> Any:
        """Project ``value_type`` (or ``_subject``) through its primary ``@handles`` handler."""
        try:
            handler = cls.handler_for(value_type)
        except StopIteration as exc:
            raise LookupError(str(exc)) from None
        target = value_type if _subject is ... else _subject
        return handler(target, *args, **kwargs)

    def project_bound(self, value: object, *args: object, **kwargs: object) -> Any:
        """Project ``value`` through this consumer instance's primary ``@handles`` handler."""
        try:
            handler = next(self.handlers_for(value))
        except StopIteration:
            raise LookupError(
                f"{type(self).__qualname__} declares no @handles(...) handler "
                f"for {type(value).__qualname__}"
            ) from None
        return handler(value, *args, **kwargs)

    def handlers_for(self, value: object) -> Iterator[Callable[..., Any]]:
        for name in self.handler_names_for(type(value)):
            yield getattr(self, name)

    async def dispatch(self, value: Value, *args: object, **kwargs: object) -> Value | None:
        handlers = tuple(self.handlers_for(value))
        if not handlers:
            return value
        return await self.consume_handlers(value, handlers, *args, **kwargs)

    async def consume_handlers(
        self,
        value: Value,
        handlers: Iterable[Handler],
        *args: object,
        **kwargs: object,
    ) -> Value | None:
        """Consume the selected declarations inside the consumer's resource lifetime."""
        for handler in handlers:
            replacement = await handler(value, *args, **kwargs)
            if replacement is self.DISCARD:
                return None
            value = self.replace_value(value, replacement)
        return value

    def dispatch_sync(self, value: Value, *args: object, **kwargs: object) -> Value | None:
        """Consume saved presentation facts without introducing an event loop."""
        return self.consume_handlers_sync(value, self.handlers_for(value), *args, **kwargs)

    def consume_handlers_sync(
        self,
        value: Value,
        handlers: Iterable[Handler],
        *args: object,
        **kwargs: object,
    ) -> Value | None:
        for handler in handlers:
            replacement = handler(value, *args, **kwargs)
            if replacement is self.DISCARD:
                return None
            value = self.replace_value(value, replacement)
        return value

    @staticmethod
    def replace_value(value: Value, replacement: Value | None) -> Value:
        if replacement is None:
            return value
        if type(replacement) is not type(value):
            raise TypeError("A dispatch replacement must preserve event identity")
        return replacement


_SHADOWED_METHODS: WeakKeyDictionary[type, frozenset[str]] = WeakKeyDictionary()

if sys.version_info >= (3, 14):
    import annotationlib

    def _own_annotation_names(cls: type) -> Collection[str]:
        return annotationlib.get_annotations(
            cls,
            format=annotationlib.Format.STRING,
        )

else:
    import inspect

    def _own_annotation_names(cls: type) -> Collection[str]:
        return inspect.get_annotations(cls)


# Delegate to an MroDispatch descriptor unless shadowed by a subclass field annotation.
class _FieldSafeMethodDescriptor:
    __slots__ = ("_getter", "_name", "__doc__", "__wrapped__")

    def __init__(
        self,
        name: str,
        getter: Callable[[object, type], object],
        underlying: object,
    ) -> None:
        self._name = name
        self._getter = getter
        self.__doc__ = getattr(underlying, "__doc__", None)
        self.__wrapped__ = underlying

    def __get__(self, instance: object, owner: type | None = None) -> object:
        resolved_owner: type = owner or instance.__class__
        if self._name in _SHADOWED_METHODS.get(resolved_owner, ()):
            raise AttributeError(self._name)
        return self._getter(instance, resolved_owner)


MroDispatch._resolved = ResolvedHandlers(MroDispatch)
MroDispatch._handler_names = {}
MroDispatch._primary_handlers = {}
_wrapped_methods: list[str] = []
for _method_name, _raw_member in tuple(own_namespace(MroDispatch).items()):
    if not _method_name.startswith("_") and _method_name != "DISCARD":
        _descr_get = getattr(_raw_member, "__get__", None)
        if callable(_descr_get):
            _wrapped_methods.append(_method_name)
            setattr(
                MroDispatch,
                _method_name,
                _FieldSafeMethodDescriptor(
                    _method_name,
                    _descr_get,
                    getattr(_raw_member, "__func__", _raw_member),
                ),
            )
_PUBLIC_METHODS: frozenset[str] = frozenset(_wrapped_methods)


class ProjectedMroMeta(type):
    """Metaclass for nominal carriers projecting ancestor MROs without injected members."""

    def __init__(
        cls,
        name: str,
        bases: tuple[type, ...],
        namespace: dict[str, object],
    ) -> None:
        super().__init__(name, bases, namespace)
        cls._projected_mro_cache: dict[tuple[type, ...], type] = {}

    def project_mro(
        cls,
        ancestors: Iterable[type],
        *,
        name_suffix: str,
    ) -> type:
        """Return the unique empty-body C3 intersection of ``cls`` with minimal ``ancestors``."""
        ordered = tuple(dict.fromkeys(ancestors))
        minimal = tuple(
            base
            for base in ordered
            if base not in cls.__mro__
            and not any(other is not base and base in other.__mro__ for other in ordered)
        )
        if not minimal:
            return cls
        if minimal in cls._projected_mro_cache:
            return cls._projected_mro_cache[minimal]
        projected: type = super().__new__(
            cls.__class__,
            f"{cls.__name__}_{name_suffix}",
            (cls, *minimal),
            {},
        )
        cls._projected_mro_cache[minimal] = projected
        return projected
