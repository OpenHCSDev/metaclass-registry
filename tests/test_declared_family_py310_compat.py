"""Regression guards for Python 3.10+ compatibility across metaclass_registry."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet

from metaclass_registry.class_fact import ClassFact
from metaclass_registry.declared_family import (
    RegisteredFamily,
    UnknownFamilyMember,
)


def test_package_supports_python_310_and_avoids_pep695_syntax() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    pyproject_text = (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^requires-python\s*=\s*"([^"]+)"', pyproject_text, re.MULTILINE)
    assert match is not None
    specifier = SpecifierSet(match.group(1))
    assert specifier.contains("3.10.0")
    assert specifier.contains("3.11.0")
    assert specifier.contains("3.12.0")

    src_root = repo_root / "src" / "metaclass_registry"
    for py_file in sorted(src_root.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file), feature_version=(3, 10))
        for node in ast.walk(tree):
            assert not getattr(
                node, "type_params", ()
            ), f"{py_file} uses PEP 695 syntax at line {getattr(node, 'lineno', '?')}"


def test_declared_family_and_class_fact_round_trip() -> None:
    class ProbeAction(RegisteredFamily, affix="Action"):
        @ClassFact
        @staticmethod
        def label_count(cls: type[ProbeAction]) -> int:
            return len(cls.names())

    @dataclass(frozen=True)
    class SyncOriginAction(ProbeAction):
        target: str

    assert ProbeAction.names() == ("sync_origin",)
    assert ProbeAction.label_count == 1
    resolved_cls = ProbeAction.member_named("sync_origin")
    assert resolved_cls is SyncOriginAction
    served = ProbeAction.serving(SyncOriginAction(target="main"))
    assert served == SyncOriginAction(target="main")

    with pytest.raises(UnknownFamilyMember):
        ProbeAction.member_named("nonexistent")


def test_root_member_preserves_registered_branch_order_across_subclass_overrides() -> None:
    class Reading(RegisteredFamily, affix="Reading", declared_name=None):
        pass

    class IntermediateReading(Reading, declared_name=None):
        pass

    class FirstReading(IntermediateReading):
        pass

    class SecondReading(IntermediateReading):
        pass

    class CustomSecondReading(SecondReading):
        pass

    class CustomFirstReading(FirstReading):
        pass

    assert FirstReading.root_member() is FirstReading
    assert SecondReading.root_member() is SecondReading
    assert CustomSecondReading.root_member() is SecondReading
    assert CustomFirstReading.root_member() is FirstReading
    assert (
        CustomFirstReading.root_member().declared_position()
        < CustomSecondReading.root_member().declared_position()
    )
    for unregistered in (Reading, IntermediateReading):
        with pytest.raises(TypeError):
            unregistered.root_member()
