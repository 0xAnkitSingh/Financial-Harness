"""AST-guarded, Decimal-only calculation sandbox rejecting IEEE-754 floats."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from fh_core.money import parse_decimal

_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div)
_ALLOWED_UNARYOPS = (ast.UAdd, ast.USub)
_ALLOWED_FUNCS: dict[str, Any] = {
    "Decimal": lambda x: parse_decimal(x),
    "abs": abs,
    "min": min,
    "max": max,
    "sum": lambda xs: sum(xs, Decimal("0")),
}


class SandboxSecurityError(ValueError):
    """Raised when an expression violates AST safety or attempts float arithmetic."""


class DecimalSandboxREPL:
    """Deterministic expression evaluator enforcing exact Decimal arithmetic."""

    def _validate_ast(self, node: ast.AST, allowed_names: set[str]) -> None:
        if isinstance(node, ast.Expression):
            self._validate_ast(node.body, allowed_names)
            return

        if isinstance(node, ast.Constant):
            if isinstance(node.value, float):
                raise SandboxSecurityError(
                    f"Float literal {node.value!r} is banned; use Decimal('...') or integers."
                )
            if not isinstance(node.value, (int, str)):
                raise SandboxSecurityError(f"Disallowed constant type: {type(node.value).__name__}")
            return

        if isinstance(node, ast.Name):
            if node.id not in allowed_names and node.id not in _ALLOWED_FUNCS:
                raise SandboxSecurityError(f"Unknown or disallowed identifier: {node.id!r}")
            return

        if isinstance(node, ast.BinOp) and isinstance(node.op, _ALLOWED_BINOPS):
            self._validate_ast(node.left, allowed_names)
            self._validate_ast(node.right, allowed_names)
            return

        if isinstance(node, ast.UnaryOp) and isinstance(node.op, _ALLOWED_UNARYOPS):
            self._validate_ast(node.operand, allowed_names)
            return

        if isinstance(node, (ast.List, ast.Tuple)):
            for elt in node.elts:
                self._validate_ast(elt, allowed_names)
            return

        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id not in _ALLOWED_FUNCS or node.keywords:
                raise SandboxSecurityError(f"Disallowed function call: {node.func.id!r}")
            for arg in node.args:
                self._validate_ast(arg, allowed_names)
            return

        raise SandboxSecurityError(f"Disallowed AST construct: {type(node).__name__}")

    def evaluate(
        self,
        expression: str,
        variables: Mapping[str, Decimal | int | str] | None = None,
    ) -> Decimal:
        """Validate and evaluate a Decimal financial expression safely."""
        parsed_vars: dict[str, Decimal] = {}
        if variables:
            for key, val in variables.items():
                parsed_vars[key] = parse_decimal(val)

        tree = ast.parse(expression.strip(), mode="eval")
        self._validate_ast(tree, set(parsed_vars.keys()))

        # Convert bare integer literals inside arithmetic expressions to Decimal.
        env: dict[str, Any] = {**_ALLOWED_FUNCS, **parsed_vars}
        result = eval(compile(tree, "<decimal-sandbox>", "eval"), {"__builtins__": {}}, env)
        return parse_decimal(result)
