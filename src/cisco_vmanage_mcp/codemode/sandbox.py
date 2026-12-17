"""Small Python dialect running in a fresh Monty subprocess per investigation.

The host only parses syntax. No submitted expression is evaluated by CPython.
All calls across the worker boundary carry JSON, never Python host references.
"""

import ast
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pydantic_monty import AsyncMonty

from cisco_vmanage_mcp.services.fabrics import EvidenceError

MAX_PROGRAM = 6000
MAX_OUTPUT = 32768
# Walk references inside the worker before serialising. A small nested list with
# many aliases can otherwise expand enormously when converted to JSON.
PRELUDE = """
import json as _json
def _weight(value, left):
    if left <= 0:
        raise ValueError("Expanded data too large")
    left -= 1
    if isinstance(value, dict):
        for key, item in value.items():
            left = _weight(item, _weight(key, left))
    elif isinstance(value, (list, tuple)):
        for item in value:
            left = _weight(item, left)
    elif isinstance(value, str):
        left -= len(value)
    elif isinstance(value, int):
        left -= len(str(value))
    return left

def _encode(value):
    if _weight(value, 32768) < 0:
        raise ValueError("Expanded data too large")
    return _json.dumps(value)
"""
BUILTINS = {
    "len",
    "min",
    "max",
    "sum",
    "sorted",
    "round",
    "abs",
    "str",
    "int",
    "float",
    "bool",
    "any",
    "all",
    "enumerate",
    "range",
}
METHODS = {
    "get",
    "append",
    "items",
    "keys",
    "values",
    "lower",
    "upper",
    "startswith",
    "endswith",
    "count",
}
NODES = (
    ast.Module,
    ast.Expr,
    ast.Name,
    ast.Constant,
    ast.Assign,
    ast.For,
    ast.If,
    ast.IfExp,
    ast.ListComp,
    ast.DictComp,
    ast.comprehension,
    ast.Dict,
    ast.List,
    ast.Tuple,
    ast.Subscript,
    ast.Slice,
    ast.BoolOp,
    ast.Compare,
    ast.UnaryOp,
    ast.BinOp,
    ast.Continue,
    ast.Break,
    ast.Load,
    ast.Store,
    ast.And,
    ast.Or,
    ast.Not,
    ast.USub,
    ast.Add,
    ast.Sub,
    ast.Div,
    ast.Mult,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
    ast.Call,
    ast.keyword,
    ast.Await,
    ast.Attribute,
)


class Dialect(ast.NodeTransformer):
    """Only an explicit await of an allowlisted method can invoke the broker."""

    def __init__(self, names: set[str]):
        self.names = names

    def visit_Await(self, node: ast.Await) -> ast.AST:
        call = node.value
        if (
            not isinstance(call, ast.Call)
            or not isinstance(call.func, ast.Name)
            or call.func.id not in self.names
        ):
            raise EvidenceError("Unknown or disabled operation. Use demarc_search.")
        keys = [kw.arg for kw in call.keywords]
        if call.args or None in keys or len(keys) != len(set(keys)):
            raise EvidenceError("Supply distinct named arguments to SDK operations.")
        args = ast.Dict(
            keys=[ast.Constant(k) for k in keys],
            values=[self.visit(kw.value) for kw in call.keywords],
        )
        return ast.Await(
            value=ast.Call(
                func=ast.Name(id="_read", ctx=ast.Load()),
                args=[ast.Constant(call.func.id), encode(args)],
                keywords=[],
            )
        )

    def visit_Call(self, node: ast.Call) -> ast.AST:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in METHODS:
            func.value = self.visit(func.value)
        elif not isinstance(func, ast.Name) or func.id not in BUILTINS:
            raise EvidenceError(
                "Unsupported call. Use await with an SDK operation or a supported builtin."
            )
        if node.keywords:
            raise EvidenceError("Only SDK operations accept keyword arguments.")
        node.args = [self.visit(arg) for arg in node.args]
        return node

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        raise EvidenceError("Use dictionary keys to read fields.")

    def visit_Name(self, node: ast.Name) -> ast.AST:
        if (
            node.id.startswith("_")
            or not node.id.isascii()
            or node.id in self.names
            or node.id in BUILTINS | {"dict", "list", "tuple", "isinstance", "ValueError"}
        ):
            raise EvidenceError("Reserved name in program.")
        return node


def encode(value: ast.expr) -> ast.Call:
    return ast.Call(
        func=ast.Name(id="_encode", ctx=ast.Load()),
        args=[value],
        keywords=[],
    )


def prepare(program: str, names: set[str]) -> str:
    if len(program.encode()) > MAX_PROGRAM:
        raise EvidenceError("Program exceeds 6000 bytes.")
    try:
        tree = ast.parse(program.strip())
        if not tree.body or not isinstance(tree.body[-1], ast.Expr):
            raise EvidenceError("Finish with one JSON-compatible expression.")
        for count, node in enumerate(ast.walk(tree), 1):
            if count > 800 or not isinstance(node, NODES) or getattr(node, "is_async", False):
                raise EvidenceError("Unsupported syntax or program too complex.")
        Dialect(names).visit(tree)
        tree.body[-1].value = encode(tree.body[-1].value)
        return PRELUDE + ast.unparse(ast.fix_missing_locations(tree))
    except (SyntaxError, ValueError, RecursionError) as exc:
        if isinstance(exc, EvidenceError):
            raise
        raise EvidenceError("Invalid program syntax or nesting.") from None


async def run(
    source: str, inputs: dict[str, str], dispatch: Callable[[str, str], Awaitable[dict]]
) -> Any:
    # pip --target in the portable Windows distribution puts the worker here.
    portable = Path(sys.executable).parent / "Lib/site-packages/bin/monty.exe"
    binary = portable if sys.platform == "win32" and portable.is_file() else None
    async with AsyncMonty(binary_path=binary, max_processes=1, request_timeout=5) as pool:
        async with pool.checkout(
            limits={
                "max_memory": 16 * 1024 * 1024,
                "max_feed_duration_secs": 2,
                "max_recursion_depth": 64,
                "max_suspensions": 48,
                "max_total_sleep_secs": 0,
            }
        ) as session:
            raw = await session.feed_run(
                source,
                inputs={"inputs": inputs},
                external_lookup={"_read": dispatch},
                print_callback=lambda *_: None,
            )
    if not isinstance(raw, str) or len(raw.encode()) > MAX_OUTPUT:
        raise EvidenceError("Result exceeds 32 KiB. Return fewer fields or rows.")
    return json.loads(raw)
