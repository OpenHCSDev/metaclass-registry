"""Class-owned handlers and functional projections, composed along the value's C3 MRO."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from functools import cached_property
from typing import Any, ClassVar, TypeVar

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


from types import MethodType
from typing import Generic, ParamSpec, TypeVar

_P = ParamSpec("_P")
_R_co = TypeVar("_R_co", covariant=True)


def _own_annotation_names(cls: type) -> frozenset[str]:
    ann = cls.__dict__.get("__annotations__")
    if isinstance(ann, dict):
        return frozenset(ann)
    if "__annotate_func__" in cls.__dict__ and cls.__dict__["__annotate_func__"] is not None:
        return frozenset(cls.__annotations__)
    return frozenset()


class _UnshadowedClassMethod(Generic[_P, _R_co]):
    """Classmethod descriptor that yields AttributeError when a descendant @dataclass declares an un-defaulted field of the same name."""

    def __init__(self, fn: Callable[..., _R_co]) -> None:
        self._fn = fn
        self._name = fn.__name__
        self._root_owner: type = object

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = name
        self._root_owner = owner

    def __get__(self, instance: object, owner: type | None = None) -> Callable[_P, _R_co]:
        target = type(instance) if owner is None else owner
        if instance is None:
            for cls in target.__mro__:
                if cls is self._root_owner:
                    break
                if self._name in cls.__dict__:
                    break
                if self._name in _own_annotation_names(cls):
                    raise AttributeError(self._name)
        bound: Callable[_P, _R_co] = MethodType(self._fn, target)
        return bound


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

    @_UnshadowedClassMethod
    def handler_names_for(cls, value_type: type) -> Iterator[str]:
        """Resolve a declaration directly; instance dispatch uses the same lookup."""
        return iter(cls.resolved_handler_names(value_type))

    @_UnshadowedClassMethod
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

    @_UnshadowedClassMethod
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

    @_UnshadowedClassMethod
    def project(cls, value: object, *args: object, **kwargs: object) -> Any:
        """Project ``value`` through its most specific class-level ``@handles`` handler."""
        return cls.project_type(type(value), *args, _subject=value, **kwargs)

    @_UnshadowedClassMethod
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


MroDispatch._resolved = ResolvedHandlers(MroDispatch)
MroDispatch._handler_names = {}
MroDispatch._primary_handlers = {}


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
