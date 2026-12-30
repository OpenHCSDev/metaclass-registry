"""A class whose MRO still leaves an abstract hook unresolved cannot be built; a mixin's
hooks count as well as a declared base's."""

from abc import abstractmethod

import pytest

from metaclass_registry import AbstractHooksMeta


class Hook:
    @abstractmethod
    def answer(self) -> int: ...


class Contract(Hook, metaclass=AbstractHooksMeta):
    pass


class Answered(Contract):
    def answer(self) -> int:
        return 1


def test_an_unresolved_mixin_hook_refuses_construction() -> None:
    assert Contract.__abstractmethods__ == frozenset({"answer"})
    with pytest.raises(TypeError):
        Contract()


def test_a_resolved_hook_builds_and_isinstance_stays_plain() -> None:
    assert Answered().answer() == 1
    assert type(Contract) is AbstractHooksMeta
    assert isinstance(Answered(), Hook)



def test_family_member_capability_mixin_owns_member_or_default() -> None:
    from typing_extensions import Self
    from metaclass_registry.declared_family import DeclaredFamily, FamilyMember

    class DefaultCapability:
        """Selects fallback member."""

    class DefaultedLookupMixin(FamilyMember):
        @classmethod
        def resolve_or_fallback(cls, raw_name: object) -> type[Self]:
            return cls.member_or_default(raw_name, DefaultCapability)

    class CodecRule(DefaultedLookupMixin, DeclaredFamily, affix="CodecRule"):
        pass

    class StrictCodecRule(CodecRule):
        pass

    class FallbackCodecRule(DefaultCapability, CodecRule):
        pass

    assert CodecRule.resolve_or_fallback("strict") is StrictCodecRule
    assert CodecRule.resolve_or_fallback("unrecognized") is FallbackCodecRule
    assert FallbackCodecRule.root_member() is FallbackCodecRule



def test_projected_mro_meta_deduplicates_and_caches() -> None:
    from metaclass_registry import ProjectedMroMeta

    class BoundaryError(Exception, metaclass=ProjectedMroMeta):
        pass

    class CustomDomainError(ValueError):
        pass

    projected = BoundaryError.project_mro((CustomDomainError, ValueError), name_suffix="CustomDomainError")
    assert issubclass(projected, BoundaryError)
    assert issubclass(projected, CustomDomainError)
    assert BoundaryError.project_mro((CustomDomainError,), name_suffix="CustomDomainError") is projected
    assert BoundaryError.project_mro((Exception,), name_suffix="Exception") is BoundaryError
