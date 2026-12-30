"""Behaviour of class-owned handlers composed along the value's MRO."""

import ast
import asyncio
import threading
from typing import Any

from metaclass_registry.mro_dispatch import MroDispatch, handles


class NodeKinds(MroDispatch):
    """Records which handlers ran, most specific first."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    @handles(ast.AST)
    def any_node(self, node: ast.AST) -> None:
        self.seen.append("AST")

    @handles(ast.stmt)
    def statement(self, node: ast.stmt) -> None:
        self.seen.append("stmt")

    @handles(ast.Return)
    def return_(self, node: ast.Return) -> None:
        self.seen.append("Return")


def test_handlers_run_in_mro_order_most_specific_first() -> None:
    kinds = NodeKinds()
    node = ast.Return(value=None)

    assert kinds.dispatch_sync(node) is node
    assert kinds.seen == ["Return", "stmt", "AST"]
    assert NodeKinds.handler_for(ast.Return) is NodeKinds.return_


def test_base_class_registration_catches_subclass_nodes() -> None:
    kinds = NodeKinds()

    kinds.dispatch_sync(ast.Pass())

    assert kinds.seen == ["stmt", "AST"]
    assert list(NodeKinds.handler_names_for(ast.If)) == ["statement", "any_node"]


def test_a_subclass_resolves_its_own_handlers_after_its_parent_has() -> None:
    assert list(NodeKinds.handler_names_for(ast.Return)) == ["return_", "statement", "any_node"]

    class LoudKinds(NodeKinds):
        @handles(ast.Return)
        def shout(self, node: ast.Return) -> None:
            self.seen.append("LOUD")

    assert "shout" in LoudKinds.handler_names_for(ast.Return)
    assert "shout" not in NodeKinds.handler_names_for(ast.Return)
    loud = LoudKinds()
    loud.dispatch_sync(ast.Return(value=None))
    assert sorted(loud.seen) == ["AST", "LOUD", "Return", "stmt"]


def test_value_without_a_declared_handler_passes_through() -> None:
    kinds = NodeKinds()
    value = object()

    assert kinds.dispatch_sync(value) is value
    assert asyncio.run(kinds.dispatch(value)) is value
    assert kinds.seen == []


class Gate(MroDispatch):
    def __init__(self) -> None:
        self.reached_base = False

    @handles(ast.Name)
    def drop_private(self, node: ast.Name) -> Any:
        return self.DISCARD if node.id.startswith("_") else None

    @handles(ast.expr)
    def base(self, node: ast.expr) -> None:
        self.reached_base = True


def test_discard_ends_the_pipeline_and_returns_none() -> None:
    gate = Gate()

    assert gate.dispatch_sync(ast.Name(id="_hidden")) is None
    assert gate.reached_base is False


def test_none_keeps_the_value_and_later_handlers_still_run() -> None:
    gate = Gate()
    node = ast.Name(id="visible")

    assert gate.dispatch_sync(node) is node
    assert gate.reached_base is True


class AsyncGate(MroDispatch):
    @handles(ast.Name)
    async def drop(self, node: ast.Name) -> Any:
        return self.DISCARD


def test_async_dispatch_honours_discard() -> None:
    assert asyncio.run(AsyncGate().dispatch(ast.Name(id="x"))) is None


class Renamer(MroDispatch):
    @handles(ast.Name)
    def rename(self, node: ast.Name) -> ast.Name:
        return ast.Name(id=node.id.upper())

    @handles(ast.expr)
    def observe(self, node: ast.expr) -> None:
        assert isinstance(node, ast.Name) and node.id == "X"


def test_replacement_flows_to_later_handlers() -> None:
    result = Renamer().dispatch_sync(ast.Name(id="x"))

    assert isinstance(result, ast.Name) and result.id == "X"


class BadReplacement(MroDispatch):
    @handles(ast.Name)
    def swap(self, node: ast.Name) -> Any:
        return ast.Constant(value=1)


def test_replacement_must_preserve_the_value_type() -> None:
    try:
        BadReplacement().dispatch_sync(ast.Name(id="x"))
    except TypeError:
        return
    raise AssertionError("type-changing replacement was accepted")


class QuietStatements(NodeKinds):
    def statement(self, node: ast.stmt) -> None:  # unannotated override suppresses
        self.seen.append("never")


def test_unannotated_override_suppresses_inherited_handler() -> None:
    kinds = QuietStatements()

    kinds.dispatch_sync(ast.Pass())

    assert kinds.seen == ["AST"]


def test_handler_declarations_resolve_lazily_and_per_subclass() -> None:
    class BaseConsumer(MroDispatch):
        @handles(ast.stmt)
        def on_stmt(self, node: ast.stmt) -> None:
            pass

    assert "declarations" not in vars(BaseConsumer._resolved)
    assert BaseConsumer._handler_names == {}

    assert BaseConsumer._handler_declarations == (("on_stmt", (ast.stmt,)),)
    assert BaseConsumer()._handler_declarations == (("on_stmt", (ast.stmt,)),)
    assert "declarations" in vars(BaseConsumer._resolved)

    class ChildConsumer(BaseConsumer):
        @handles(ast.Return)
        def on_return(self, node: ast.Return) -> None:
            pass

    assert "declarations" not in vars(ChildConsumer._resolved)
    assert ChildConsumer._handler_declarations == (
        ("on_return", (ast.Return,)),
        ("on_stmt", (ast.stmt,)),
    )
    assert BaseConsumer._handler_declarations == (("on_stmt", (ast.stmt,)),)
    assert ChildConsumer.resolved_handler_names(ast.Return) == ("on_return", "on_stmt")
    assert BaseConsumer.resolved_handler_names(ast.Return) == ("on_stmt",)

    class SilentChild(BaseConsumer):
        def on_stmt(self, node: ast.stmt) -> None:
            pass

    assert SilentChild._handler_declarations == ()
    assert SilentChild.resolved_handler_names(ast.Return) == ()


def test_dispatch_writes_nothing_into_any_class() -> None:
    """Resolving walks every ancestor's ``vars()``; a cache written into a class while another
    thread walks it raises "dictionary changed size during iteration"."""

    class BaseConsumer(MroDispatch):
        @handles(ast.stmt)
        def on_stmt(self, node: ast.stmt) -> None:
            pass

    class ChildConsumer(BaseConsumer):
        @handles(ast.Return)
        def on_return(self, node: ast.Return) -> None:
            pass

    before = {cls: dict(vars(cls)) for cls in ChildConsumer.__mro__}
    ChildConsumer().dispatch_sync(ast.Return())
    BaseConsumer().dispatch_sync(ast.Pass())
    assert {cls: dict(vars(cls)) for cls in ChildConsumer.__mro__} == before


def test_first_resolutions_on_many_threads_agree() -> None:
    """A fresh process resolves its consumers on whichever threads decode first."""
    consumers = []
    for index in range(50):

        class Base(MroDispatch):
            @handles(ast.stmt)
            def on_stmt(self, node: ast.stmt) -> None:
                pass

        class Child(Base):
            @handles(ast.Return)
            def on_return(self, node: ast.Return) -> None:
                pass

        consumers.append((Base, Child))
    start = threading.Barrier(8)
    failures: list[BaseException] = []

    def resolve() -> None:
        start.wait()
        try:
            for base, child in consumers:
                assert child.resolved_handler_names(ast.Return) == ("on_return", "on_stmt")
                assert base.resolved_handler_names(ast.Return) == ("on_stmt",)
        except BaseException as error:
            failures.append(error)

    workers = [threading.Thread(target=resolve) for _ in range(8)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert failures == []


def test_project_stateless_type_and_bound_c3_handlers() -> None:
    from dataclasses import dataclass

    class ExprValue(MroDispatch):
        @handles(ast.Constant)
        @staticmethod
        def _const(node: ast.Constant) -> int:
            return int(node.value) if isinstance(node.value, int) else 0

        @handles(ast.UnaryOp)
        @classmethod
        def _unary(cls, node: ast.UnaryOp) -> int:
            sign: int = cls.project(node.op)
            operand: int = cls.project(node.operand)
            return sign * operand

        @handles(ast.UAdd)
        @staticmethod
        def _uadd(op: ast.UAdd) -> int:
            del op
            return 1

        @handles(ast.USub)
        @staticmethod
        def _usub(op: ast.USub) -> int:
            del op
            return -1

        @handles(ast.expr)
        @staticmethod
        def _other_expr(node: ast.expr) -> int:
            del node
            return 0

    parsed = ast.parse("-42", mode="eval").body
    assert ExprValue.project(parsed) == -42
    assert ExprValue.project(ast.Name(id="x")) == 0
    assert ExprValue.handler_for(ast.Constant) is ExprValue.handler_for(ast.Constant)

    try:
        tuple(ExprValue.project(item) for item in (object(),))
    except LookupError as exc:
        assert "ExprValue" in str(exc) and "object" in str(exc)
    else:
        raise AssertionError("unhandled MroDispatch.project subject did not raise LookupError")

    try:
        NodeKinds.handler_for(int)
    except StopIteration:
        pass
    else:
        raise AssertionError("unhandled MroDispatch.handler_for did not raise StopIteration")

    @dataclass(frozen=True)
    class ScaledExprValue(MroDispatch):
        scale: int

        @handles(ast.Constant)
        def _const(self, node: ast.Constant) -> int:
            return self.scale * (int(node.value) if isinstance(node.value, int) else 0)

        @handles(ast.expr)
        @staticmethod
        def _fallback(node: ast.expr) -> int:
            del node
            return -1

    scaled = ScaledExprValue(scale=3)
    assert scaled.project_bound(ast.Constant(value=7)) == 21
    assert scaled.project_bound(ast.Name(id="x")) == -1

    class KindTag(MroDispatch):
        @handles(ast.Return)
        @staticmethod
        def _ret(cls_type: type[ast.Return]) -> str:
            return f"ret:{cls_type.__name__}"

        @handles(ast.stmt)
        @staticmethod
        def _stmt(cls_type: type[ast.stmt]) -> str:
            return f"stmt:{cls_type.__name__}"

    assert KindTag.project_type(ast.Return) == "ret:Return"
    assert KindTag.project_type(ast.Pass) == "stmt:Pass"


def test_mro_dispatch_methods_yield_to_subclass_dataclass_field_annotations() -> None:
    """Subclass @dataclass fields named after MroDispatch methods (e.g. `project`, `dispatch`) must not inherit bound methods as defaults."""
    from dataclasses import dataclass

    @dataclass(frozen=True, slots=True)
    class ProjectScope(MroDispatch):
        project: str

    @dataclass(frozen=True, slots=True)
    class ThreadScope(ProjectScope):
        thread: str

    @dataclass(frozen=True)
    class UnslottedDispatchRecord(MroDispatch):
        project: str
        dispatch: str

    proj = ProjectScope("openhcs")
    thr = ThreadScope("openhcs", "worker-1")
    rec = UnslottedDispatchRecord("pm", "sync")
    assert (proj.project, thr.project, thr.thread, rec.project, rec.dispatch) == (
        "openhcs",
        "openhcs",
        "worker-1",
        "pm",
        "sync",
    )

    try:
        ProjectScope()  # type: ignore[call-arg]
    except TypeError:
        pass
    else:
        raise AssertionError("ProjectScope() unexpectedly defaulted `project` to MroDispatch.project")

    import sys

    future_ns: dict[str, object] = {"dataclass": dataclass, "MroDispatch": MroDispatch}
    exec(
        """from __future__ import annotations
@dataclass(frozen=True, slots=True)
class FutureThreadScope(MroDispatch):
    project: str
    thread: str
    forward_only: UnresolvedForwardType | None = None
""",
        future_ns,
    )
    future_cls = future_ns["FutureThreadScope"]
    f_inst = future_cls("ac", "main")  # type: ignore[operator]
    assert (f_inst.project, f_inst.thread, f_inst.forward_only) == ("ac", "main", None)  # type: ignore[attr-defined]

    if sys.version_info >= (3, 14):
        pep649_ns: dict[str, object] = {"dataclass": dataclass, "MroDispatch": MroDispatch}
        exec(
            """
@dataclass(frozen=True, slots=True)
class Pep649ThreadScope(MroDispatch):
    project: str
    thread: str
    forward_only: UnresolvedForwardType | None = None
""",
            pep649_ns,
        )
        pep649_cls = pep649_ns["Pep649ThreadScope"]
        inst = pep649_cls("ac", "main")  # type: ignore[operator]
        assert (inst.project, inst.thread, inst.forward_only) == ("ac", "main", None)  # type: ignore[attr-defined]
