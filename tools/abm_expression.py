#!/usr/bin/env python3
"""Compile a scalar, named-port ABM expression into a native MNA source callback."""

import argparse
import ast
import keyword
import math
from pathlib import Path
import re

# Each derivative is with respect to the function argument.
UNARY = {
    "sin": ("sin", "cos({x})"), "cos": ("cos", "-sin({x})"),
    "tan": ("tan", "1.0 + {y}*{y}"), "atan": ("atan", "1.0/(1.0+{x}*{x})"),
    "asin": ("asin", "1.0/sqrt(1.0-{x}*{x})"), "acos": ("acos", "-1.0/sqrt(1.0-{x}*{x})"),
    "sinh": ("sinh", "cosh({x})"), "cosh": ("cosh", "sinh({x})"),
    "tanh": ("tanh", "1.0-{y}*{y}"), "exp": ("exp", "{y}"),
    "log": ("log", "1.0/{x}"), "log10": ("log10", "1.0/({x}*log(10.0))"),
    "sqrt": ("sqrt", "0.5/{y}"), "abs": ("fabs", "({x}>0.0)-({x}<0.0)"),
}
CONSTANTS = {"pi": math.pi, "e": math.e}
COMPARISONS = {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==", ast.NotEq: "!="}


class Expression:
    def __init__(self, ports):
        self.ports = ports
        self.lines = []
        self.count = 0

    def emit(self, text, indent):
        self.lines.append("    " * indent + text)

    def pair(self, value, derivative, indent):
        seq = self.count
        self.count += 1
        v, d = f"v{seq}", f"d{seq}"
        self.emit(f"const double {v} = {value};", indent)
        self.emit(f"const double {d} = {derivative.replace('@', v)};", indent)
        self.emit(f"if (!isfinite({v}) || (partials && !isfinite({d}))) return 0;", indent)
        return v, d

    def conditional(self, node, indent):
        test = node.test
        if not isinstance(test, ast.Compare) or len(test.ops) != 1 or type(test.ops[0]) not in COMPARISONS:
            raise ValueError("a conditional requires a single comparison")
        a, da = self.walk(test.left, indent)
        b, db = self.walk(test.comparators[0], indent)
        self.emit(f"(void){da}; (void){db};", indent)
        self.emit(f"if (!isfinite({a}) || !isfinite({b})) return 0;", indent)
        i = self.count
        self.count += 1
        self.emit(f"double v{i}, d{i};", indent)
        self.emit(f"if ({a} {COMPARISONS[type(test.ops[0])]} {b}) {{", indent)
        for branch, suffix in [(node.body, "} else {"), (node.orelse, "}")]:
            v, d = self.walk(branch, indent + 1)
            self.emit(f"v{i} = {v}; d{i} = {d};", indent + 1)
            self.emit(suffix, indent)
        return f"v{i}", f"d{i}"

    def walk(self, node, indent):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and math.isfinite(node.value):
            return self.pair(repr(float(node.value)), "0.0", indent)
        if isinstance(node, ast.Name):
            if node.id in self.ports:
                i = self.ports.index(node.id)
                return self.pair(f"x[{i}]", f"(partials && column == {i}) ? 1.0 : 0.0", indent)
            if node.id == "time" or node.id in CONSTANTS:
                return self.pair("t" if node.id == "time" else repr(CONSTANTS[node.id]), "0.0", indent)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            a, da = self.walk(node.operand, indent)
            return self.pair(f"-{a}", f"-{da}", indent) if isinstance(node.op, ast.USub) else (a, da)
        if isinstance(node, ast.IfExp):
            return self.conditional(node, indent)
        if isinstance(node, ast.BinOp):
            a, da = self.walk(node.left, indent)
            b, db = self.walk(node.right, indent)
            ops = {
                ast.Add: (f"{a}+{b}", f"{da}+{db}"),
                ast.Sub: (f"{a}-{b}", f"{da}-{db}"),
                ast.Mult: (f"{a}*{b}", f"{da}*{b}+{a}*{db}"),
                ast.Div: (f"{a}/{b}", f"({da}-@*{db})/{b}"),
                ast.Pow: (f"pow({a},{b})", f"({da}==0.0 || {b}==0.0 ? 0.0 : {da}*{b}*pow({a},{b}-1.0)) + ({db}==0.0 ? 0.0 : {db}*@*log({a}))"),
            }
            if type(node.op) in ops:
                return self.pair(*ops[type(node.op)], indent)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            name = node.func.id
            if name in UNARY and len(node.args) == 1:
                a, da = self.walk(node.args[0], indent)
                func, derivative = UNARY[name]
                slope = derivative.format(x=a, y="@")
                return self.pair(f"{func}({a})", f"{da}==0.0 ? 0.0 : {da}*({slope})", indent)
            if name in ("min", "max") and len(node.args) == 2:
                a, da = self.walk(node.args[0], indent)
                b, db = self.walk(node.args[1], indent)
                op = "<=" if name == "min" else ">="
                self.emit(f"if (!isfinite({a}) || !isfinite({b})) return 0;", indent)
                return self.pair(f"{a}{op}{b} ? {a} : {b}", f"{a}{op}{b} ? {da} : {db}", indent)
        raise ValueError(f"unsupported expression near {ast.dump(node, include_attributes=False)}")


def compile_expression(expression, ports, name="user_expression"):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name) or len(ports) > 16:
        raise ValueError("expected a C identifier and at most 16 ports")
    if len(ports) != len(set(ports)) or any(
        not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", p) or keyword.iskeyword(p) or p in {*UNARY, *CONSTANTS, "time", "min", "max"} for p in ports
    ):
        raise ValueError("port names must be unique identifiers and cannot shadow a built-in")
    body = Expression(ports)
    tree = ast.parse(expression, mode="eval")
    value, derivative = body.walk(tree.body, 2)
    return "\n".join([
        "#include <math.h>", "#include <stddef.h>", "",
        f"int sim_abm_{name}(void *ctx, double t, const double *x, size_t count,",
        "                            double *value, double *partials)", "{",
        "    (void)ctx; (void)t; (void)x;",
        f"    if (count != {len(ports)} || !value || (count && !x)) return 0;",
        "    const size_t passes = partials && count ? count : 1;",
        "    for (size_t column = 0; column < passes; ++column) {",
        *body.lines, f"        if (!isfinite({value}) || (partials && !isfinite({derivative}))) return 0;",
        f"        *value = {value};", f"        if (partials && count) partials[column] = {derivative};",
        "    }", "    return 1;", "}", "",
    ])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("expression")
    cli.add_argument("--name", default="user_expression", help="suffix of the generated sim_abm_ function")
    cli.add_argument("--ports", nargs="*", default=[])
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    try:
        code = compile_expression(args.expression, args.ports, args.name)
    except (SyntaxError, ValueError, OverflowError) as exc:
        cli.error(str(exc))
    args.output.write_text(code, encoding="utf-8")


if __name__ == "__main__":
    main()
