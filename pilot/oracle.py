"""Standalone pinned oracle: interpret a tiny pure-Python subset, never exec candidate source."""
import ast
import json
import operator
from pathlib import Path

# A fixture init pins both this exact interpreter and the active task's case table.
TASK = None
TASKS = {
    "shipping": ("For nonnegative integer n (VND), return 0 at/above 699000, otherwise 30000.",
                 ((0, 30000), (1, 30000), (399000, 30000), (698999, 30000), (699000, 0),
                  (699001, 0), (777777, 0), (1000000, 0), (2000000, 0))),
    "warranty": ("For nonnegative integer n (whole months elapsed), return 1 from month 0 through month 24 inclusive, otherwise 0.",
                 ((0, 1), (1, 1), (12, 1), (23, 1), (24, 1), (25, 0), (26, 0), (36, 0), (120, 0))),
    "restock": ("For n nonnegative units on hand, return 1 only when fewer than 5 units remain.",
                ((0, 1), (1, 1), (3, 1), (4, 1), (5, 0), (6, 0), (10, 0), (20, 0), (100, 0))),
    "bulk": ("For n items, return 20 percent at/above 50, 10 percent at/above 10, otherwise 0.",
             ((0, 0), (1, 0), (9, 0), (10, 10), (11, 10), (49, 10), (50, 20), (51, 20), (100, 20))),
    "deposit": ("For n nonnegative order-total VND, return n // 5 at/above 500000, otherwise 0.",
                ((0, 0), (1, 0), (499998, 0), (499999, 0), (500000, 100000),
                 (500001, 100000), (500004, 100000), (500005, 100001), (899999, 179999))),
}
COMPARE = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
           ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}
MATH = {ast.Add: operator.add, ast.Sub: operator.sub, ast.FloorDiv: operator.floordiv}


def _interpret(expr, n, depth=0):
    if depth > 16:
        raise ValueError("Expression exceeds depth limit")
    sub = lambda x: _interpret(x, n, depth + 1)
    if isinstance(expr, ast.Constant) and type(expr.value) is int and abs(expr.value) <= 10000000:
        return expr.value
    if isinstance(expr, ast.Name) and expr.id == "n":
        return n
    if isinstance(expr, ast.IfExp):
        # Independently reject disallowed syntax even on an unexercised branch.
        a, b, condition = sub(expr.body), sub(expr.orelse), sub(expr.test)
        if type(condition) is bool:
            return a if condition else b
    if isinstance(expr, ast.Compare) and 1 <= len(expr.ops) <= 2:
        if any(type(op) not in COMPARE for op in expr.ops):
            raise ValueError("Unsupported comparison operator")
        # Validate every operand before comparison, even after a false link.
        values = [sub(expr.left), *(sub(node) for node in expr.comparators)]
        if any(type(value) is not int for value in values):
            raise ValueError("Comparison operands must be integers")
        return all(COMPARE[type(op)](a, b) for op, a, b in zip(expr.ops, values, values[1:]))
    if isinstance(expr, ast.BinOp) and type(expr.op) in MATH:
        a, b = sub(expr.left), sub(expr.right)
        if type(a) is int and type(b) is int and (not isinstance(expr.op, ast.FloorDiv) or b != 0):
            return MATH[type(expr.op)](a, b)
    raise ValueError("Unsupported expression")


def evaluate_source(task, source):
    """Return ran, passed, correct for this fixture; invalid structure executes zero tests."""
    cases = TASKS[task][1]
    try:
        if len(source) > 4096:
            raise ValueError("Source exceeds bound")
        (func,) = ast.parse(source).body
        if (not isinstance(func, ast.FunctionDef) or func.name != "rule" or func.decorator_list or
                func.returns is not None or getattr(func, "type_params", ())):
            raise ValueError("Unexpected function")
        args = func.args
        if (len(args.args) != 1 or args.args[0].arg != "n" or args.args[0].annotation is not None or
                args.posonlyargs or args.kwonlyargs or args.defaults or args.vararg or args.kwarg):
            raise ValueError("Unexpected argument list")
        (reply,) = func.body
        if not isinstance(reply, ast.Return):
            raise ValueError("Expected one return")
        got = [_interpret(reply.value, sample) for sample, expected in cases]
        verdicts = [type(value) is int and value == expected
                    for value, (_, expected) in zip(got, cases)]
    except (SyntaxError, ValueError, ArithmeticError, RecursionError):
        return {"ran": 0, "passed": False, "correct": 0}
    return {"ran": len(verdicts), "passed": all(verdicts), "correct": sum(verdicts)}


if __name__ == "__main__":
    path = Path("candidate.py")
    if TASK not in TASKS or not path.is_file() or path.is_symlink():
        print(json.dumps({"ran": 0, "passed": False, "correct": 0}))
    else:
        with path.open("rb") as stream:
            body = stream.read(4097)
        try:
            result = evaluate_source(TASK, body.decode("utf-8"))
        except UnicodeError:
            result = {"ran": 0, "passed": False, "correct": 0}
        print(json.dumps(result))
