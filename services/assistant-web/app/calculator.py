# SPDX-License-Identifier: AGPL-3.0-or-later
"""An exact calculator for the model, which is unreliable at arithmetic.

This is a small parser and not Python: it has numbers, operators, and a fixed list of
functions, and no way to reach anything else. Whole numbers and decimals are exact
fractions, so 0.1 + 0.2 is 0.3. Notation that people read in two ways is refused with
the unambiguous spelling, because a wrong sum looks exactly like a right one.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, DecimalException, localcontext
from fractions import Fraction

from .tool_error import ToolError


MAX_EXPRESSION_CHARS = 500
MAX_DEPTH = 40
MAX_BITS = 13_000  # Just under the 4,300 digits that Python will print.
MAX_FLOAT_EXPONENT = 300
MAX_SHOWN_DIGITS = 60

Number = Fraction | float

_TOKEN = re.compile(
    r"\s*(?:(?P<number>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3}(?![\w.]))?)"
    r"|(?P<name>[A-Za-z_][A-Za-z_0-9]*)"
    r"|(?P<op>\*\*|//|[-+*/^%!(),]))"
)
_GROUPED = re.compile(r"(?<![\w.,])\d{1,3}(?:,\d{3})+(?![\d,])(?:\.\d+)?")
_REPLACEMENTS = str.maketrans(
    {"×": "*", "·": "*", "÷": "/", "−": "-", "–": "-", "—": "-", "²": "^2 ", "³": "^3 ",
     "π": " pi ", "$": " ", "€": " ", "£": " ", "[": "(", "]": ")", "=": " "}
)  # fmt: skip


def _too_large() -> ToolError:
    return ToolError("The result is too large for this calculator")


def _bits(value: Fraction) -> int:
    return max(value.numerator.bit_length(), value.denominator.bit_length())


def _checked(value: Number) -> Number:
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ToolError("That calculation has no finite real result")
        return value
    if _bits(value) > MAX_BITS:
        raise _too_large()
    return value


def _whole(value: Number, name: str) -> int:
    if isinstance(value, float) or value.denominator != 1:
        raise ToolError(f"{name} needs whole numbers")
    return value.numerator


def _root(value: Fraction, degree: int) -> Fraction | None:
    """The exact root of a fraction, when it has one."""
    if value < 0 or _bits(value) > 4_000:
        return None

    def whole_root(number: int) -> int | None:
        if degree == 2:
            guess = math.isqrt(number)
            return guess if guess * guess == number else None
        low, high = 0, 1 << (number.bit_length() // degree + 1)
        while low <= high:
            middle = (low + high) // 2
            power = middle**degree
            if power == number:
                return middle
            low, high = (middle + 1, high) if power < number else (low, middle - 1)
        return None

    top, bottom = whole_root(value.numerator), whole_root(value.denominator)
    return Fraction(top, bottom) if top is not None and bottom else None


def _power(base: Number, exponent: Number) -> Number:
    if isinstance(base, Fraction) and isinstance(exponent, Fraction):
        if exponent.denominator == 1:
            power = exponent.numerator
            if base == 0 and power < 0:
                raise ToolError("That divides by zero")
            if base not in (0, 1, -1) and _bits(base) * abs(power) > MAX_BITS:
                return _long_power(base, power)
            return base**power if abs(base) != 1 else (base if power % 2 else Fraction(1))
        if exponent.denominator <= 64 and abs(exponent.numerator) <= 64:
            root = _root(base, exponent.denominator)
            if root is not None and not (root == 0 and exponent < 0):
                return _power(root, Fraction(exponent.numerator))
    if base < 0 and not (isinstance(exponent, Fraction) and exponent.denominator == 1):
        raise ToolError("That is not a real number")
    if base == 0 and exponent < 0:
        raise ToolError("That divides by zero")
    return math.pow(float(base), float(exponent))


def _long_power(base: Fraction, power: int) -> float:
    """A power whose exact digits run into the thousands, like daily interest."""
    if abs(power * _ln(abs(base)) / math.log(10)) > MAX_FLOAT_EXPONENT:
        raise _too_large()
    with localcontext() as context:
        context.prec = 60
        result = float((Decimal(abs(base.numerator)) / Decimal(base.denominator)) ** power)
    return -result if base < 0 and power % 2 else result


def _square_root(value: Number) -> Number:
    if value < 0:
        raise ToolError("The square root of a negative number is not a real number")
    return _power(value, Fraction(1, 2)) if isinstance(value, Fraction) else math.sqrt(value)


def _cube_root(value: Number) -> Number:
    if isinstance(value, Fraction):
        root = _root(abs(value), 3)
        if root is not None:
            return root if value >= 0 else -root
    return math.cbrt(float(value))


def _logarithm(value: Number, base: Number | None = None) -> Number:
    if base is None:
        raise ToolError("Write ln(x) for the natural logarithm or log10(x) for base 10")
    if value <= 0 or base <= 0 or base == 1:
        raise ToolError("That logarithm is not a real number")
    if isinstance(value, Fraction) and isinstance(base, Fraction):
        # 1000 in base 10 is exactly 3, which floating point misses by a hair.
        guess = round(_ln(value) / _ln(base))
        if abs(guess) <= 4_000 and _bits(base) * abs(guess) <= MAX_BITS and base**guess == value:
            return Fraction(guess)
    return _ln(value) / _ln(base)


def _ln(value: Number) -> float:
    if value <= 0:
        raise ToolError("The logarithm of zero or a negative number is not a real number")
    if isinstance(value, Fraction):
        return math.log(value.numerator) - math.log(value.denominator)
    return math.log(value)


def _factorial(value: Number) -> Number:
    number = _whole(value, "A factorial")
    if number < 0:
        raise ToolError("A factorial needs a whole number that is not negative")
    if number > 1_400:
        raise _too_large()
    return Fraction(math.factorial(number))


def _choose(function: Callable[[int, int], int], name: str) -> Callable[..., Number]:
    def run(total: Number, chosen: Number) -> Number:
        n, k = _whole(total, name), _whole(chosen, name)
        if not 0 <= n <= 10_000 or not 0 <= k <= 10_000:
            raise ToolError(f"{name} needs whole numbers from 0 to 10,000")
        if min(k, n) * max(n, 1).bit_length() > 4 * MAX_BITS:
            raise _too_large()
        return Fraction(function(n, k))

    return run


def _modulo(value: Number, divisor: Number) -> Number:
    if divisor == 0:
        raise ToolError("That divides by zero")
    return value % divisor


def _round(value: Number, digits: Number = Fraction(0)) -> Number:
    places = _whole(digits, "The number of decimal places")
    if not -300 <= places <= 300:
        raise ToolError("That is too many decimal places")
    exact = value if isinstance(value, Fraction) else Fraction(value)
    scaled = abs(exact) * Fraction(10) ** places
    # Half away from zero, as taught in school; Python rounds halves to even.
    rounded = Fraction(math.floor(scaled + Fraction(1, 2))) / Fraction(10) ** places
    return rounded if exact >= 0 else -rounded


def _trigonometry(function: Callable[[float], float]) -> Callable[[Number], Number]:
    # sin(pi) comes out as 0.00000000000000012, which only confuses.
    return lambda value: round(function(float(value)), 14)


def _tangent(value: Number) -> Number:
    result = math.tan(float(value))
    if abs(result) > 1e15:
        raise ToolError("The tangent is not defined there")
    return round(result, 14)


def _arc(function: Callable[[float], float]) -> Callable[[Number], Number]:
    return lambda value: function(float(value))


def _mean(*values: Number) -> Number:
    return sum(values, Fraction(0)) / len(values)


def _median(*values: Number) -> Number:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def _whole_result(function: Callable[..., int], name: str) -> Callable[..., Number]:
    return lambda *values: Fraction(function(*(_whole(value, name) for value in values)))


# name: (function, fewest arguments, most arguments)
_FUNCTIONS: dict[str, tuple[Callable[..., Number], int, int]] = {
    "sqrt": (_square_root, 1, 1),
    "cbrt": (_cube_root, 1, 1),
    "abs": (abs, 1, 1),
    "round": (_round, 1, 2),
    "floor": (lambda value: Fraction(math.floor(value)), 1, 1),
    "ceil": (lambda value: Fraction(math.ceil(value)), 1, 1),
    "min": (min, 1, 100),
    "max": (max, 1, 100),
    "sum": (lambda *values: sum(values, Fraction(0)), 1, 100),
    "mean": (_mean, 1, 100),
    "median": (_median, 1, 100),
    "mod": (_modulo, 2, 2),
    "gcd": (_whole_result(math.gcd, "gcd"), 1, 100),
    "lcm": (_whole_result(math.lcm, "lcm"), 1, 100),
    "factorial": (_factorial, 1, 1),
    "comb": (_choose(math.comb, "comb"), 2, 2),
    "perm": (_choose(math.perm, "perm"), 2, 2),
    "exp": (lambda value: math.exp(float(value)), 1, 1),
    "ln": (_ln, 1, 1),
    "log": (_logarithm, 1, 2),
    "log10": (lambda value: _logarithm(value, Fraction(10)), 1, 1),
    "log2": (lambda value: _logarithm(value, Fraction(2)), 1, 1),
    "sin": (_trigonometry(math.sin), 1, 1),
    "cos": (_trigonometry(math.cos), 1, 1),
    "tan": (_tangent, 1, 1),
    "asin": (_arc(math.asin), 1, 1),
    "acos": (_arc(math.acos), 1, 1),
    "atan": (_arc(math.atan), 1, 1),
    "rad": (_arc(math.radians), 1, 1),
    "deg": (_arc(math.degrees), 1, 1),
}
_FUNCTIONS |= {
    "average": _FUNCTIONS["mean"],
    "ncr": _FUNCTIONS["comb"],
    "npr": _FUNCTIONS["perm"],
    "radians": _FUNCTIONS["rad"],
    "degrees": _FUNCTIONS["deg"],
}
_CONSTANTS: dict[str, Number] = {"pi": math.pi, "e": math.e, "tau": math.tau}


@dataclass(slots=True)
class _Token:
    kind: str
    text: str


def _tokens(expression: str) -> list[_Token]:
    text = re.sub(r"√\s*(\d+(?:\.\d+)?)", r" sqrt(\1) ", expression).replace("√", " sqrt")
    text = re.sub(r"(?<=\d)\s*[xX]\s*(?=[\d.(])", "*", text.translate(_REPLACEMENTS))
    if not re.search(r"[A-Za-z]\w*\s*\([^()]*,", text):
        text = _GROUPED.sub(lambda match: match.group().replace(",", ""), text)
    elif _GROUPED.search(text):
        raise ToolError(
            "A comma like the one in max(1,234) can be read in two ways. Put a space after "
            "commas between values, and write numbers without thousands commas"
        )
    tokens: list[_Token] = []
    position, end = 0, len(text.rstrip())
    while position < end:
        match = _TOKEN.match(text, position)
        if match is None:
            raise ToolError(
                f"The calculator cannot read {text[position:].strip()[:20]!r}. "
                "Use numbers, + - * / ^ ( ) and function names"
            )
        kind = match.lastgroup or ""
        value = match.group(kind)
        if kind == "name":
            value = value.casefold()
            if value in {"of", "x", "times"}:
                kind, value = "op", "of" if value == "of" else "*"
            elif value == "mod" and not text[match.end() :].lstrip().startswith("("):
                kind = "op"
        tokens.append(_Token(kind, "^" if value == "**" else value))
        position = match.end()
    return tokens


class _Parser:
    def __init__(self, tokens: list[_Token]) -> None:
        self.tokens = tokens
        self.position = 0
        self.depth = 0

    def peek(self) -> _Token | None:
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def take_op(self, *operators: str) -> str | None:
        token = self.peek()
        if token and token.kind == "op" and token.text in operators:
            self.position += 1
            return token.text
        return None

    def parse(self) -> Number:
        value, _percent = self.sum()
        if token := self.peek():
            if token.kind != "op" or token.text == "(":
                raise ToolError("Write * for multiplication, like 2 * (3 + 4)")
            if token.text == ",":
                raise ToolError("Write numbers without thousands commas")
            raise ToolError(f"The calculation has an unexpected {token.text}")
        return value

    # Each level returns its value and whether it is nothing but a percentage.
    def sum(self) -> tuple[Number, bool]:
        value, percent = self.product()
        while operator := self.take_op("+", "-"):
            right, right_percent = self.product()
            if right_percent and not percent:
                raise ToolError(
                    "Adding or taking off a percentage can be read in two ways. "
                    "Write 80 * 1.15 to add 15% to 80, or 80 * 0.85 to take it off"
                )
            value = _checked(value + right if operator == "+" else value - right)
        return value, percent

    def product(self) -> tuple[Number, bool]:
        value, percent = self.unary()
        while operator := self.take_op("*", "/", "//", "of", "mod"):
            right, _right_percent = self.unary()
            percent = False
            if operator == "mod":
                value = _modulo(value, right)
                continue
            if operator in {"*", "of"}:
                value = _checked(value * right)
                continue
            if right == 0:
                raise ToolError("That divides by zero")
            value = _checked(value / right)
            if operator == "//":
                value = Fraction(math.floor(value))
        return value, percent

    def unary(self) -> tuple[Number, bool]:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ToolError("The calculation is nested too deeply")
        try:
            if operator := self.take_op("-", "+"):
                value, percent = self.unary()
                return (-value if operator == "-" else value), percent
            return self.power()
        finally:
            self.depth -= 1

    def power(self) -> tuple[Number, bool]:
        base, percent = self.postfix()
        if self.take_op("^"):
            exponent, _percent = self.unary()
            return _checked(_power(base, exponent)), False
        return base, percent

    def postfix(self) -> tuple[Number, bool]:
        value, percent = self.primary(), False
        while operator := self.take_op("!", "%"):
            if operator == "!":
                if self.take_op("!"):
                    raise ToolError("Two ! in a row can be read in two ways. Use factorial(...)")
                value, percent = _checked(_factorial(value)), False
                continue
            following = self.peek()
            if following and (following.kind != "op" or following.text == "("):
                raise ToolError(
                    "% means percent here. Write mod(10, 3) for a remainder, "
                    "or 10% * 3 for a percentage"
                )
            value, percent = value / 100, True
        return value, percent

    def primary(self) -> Number:
        token = self.peek()
        if token is None:
            raise ToolError("The calculation is incomplete")
        self.position += 1
        if token.kind == "number":
            return _checked(Fraction(Decimal(token.text)))
        if token.kind == "name":
            if token.text in _CONSTANTS:
                return _CONSTANTS[token.text]
            return self.call(token.text)
        if token.text == "(":
            value, _percent = self.sum()
            if not self.take_op(")"):
                raise ToolError("The calculation has an unclosed bracket")
            return value
        raise ToolError(f"The calculation has an unexpected {token.text}")

    def call(self, name: str) -> Number:
        entry = _FUNCTIONS.get(name)
        if entry is None:
            raise ToolError(
                f"The calculator has no {name[:30]!r}. It has {', '.join(sorted(_FUNCTIONS))}, "
                "and the constants pi, e and tau"
            )
        function, fewest, most = entry
        if not self.take_op("("):
            raise ToolError(f"Write {name}(...) with brackets")
        values = [self.sum()[0]]
        while self.take_op(","):
            values.append(self.sum()[0])
        if not self.take_op(")"):
            raise ToolError("The calculation has an unclosed bracket")
        if not fewest <= len(values) <= most:
            raise ToolError(
                f"{name} takes {fewest if fewest == most else f'{fewest} to {most}'} "
                "values. Write numbers in it without thousands commas"
            )
        return _checked(function(*values))


def evaluate(expression: str) -> Number:
    """Work out one expression, or raise a ToolError that says how to write it."""
    if len(expression) > MAX_EXPRESSION_CHARS:
        raise ToolError(f"The calculation is longer than {MAX_EXPRESSION_CHARS} characters")
    tokens = _tokens(expression)
    if not tokens:
        raise ToolError("There is no calculation to work out")
    try:
        return _checked(_Parser(tokens).parse())
    except OverflowError as exc:
        raise _too_large() from exc
    except (ValueError, ArithmeticError, DecimalException) as exc:
        raise ToolError("That calculation has no real result") from exc


def _exact_decimal(value: Fraction, longest: int) -> str | None:
    """Write a fraction out in full when its decimals end within reason."""
    denominator, places = value.denominator, 0
    for factor in (2, 5):
        count = 0
        while denominator % factor == 0:
            denominator //= factor
            count += 1
        places = max(places, count)
    if denominator != 1:
        return None
    digits = str(abs(value.numerator) * 10**places // value.denominator)
    if len(digits) > longest or places > 20:
        return None
    digits = digits.rjust(places + 1, "0")
    whole, decimals = (digits[:-places], digits[-places:]) if places else (digits, "")
    sign = "-" if value < 0 else ""
    return f"{sign}{int(whole):,}" + (f".{decimals}" if decimals else "")


def _rounded(value: Number, significant: int = 12) -> str:
    with localcontext() as context:
        context.prec = significant
        if isinstance(value, float):
            number = +Decimal(repr(value))
        else:
            number = Decimal(value.numerator) / Decimal(value.denominator)
        number = number.normalize()
    if number == 0:
        return "0"
    exponent = number.adjusted()
    if -7 <= exponent < 21:
        return f"{number:,f}"
    mantissa = f"{number.scaleb(-exponent).normalize():f}"
    return f"{mantissa} × 10^{exponent}"


def describe(
    value: Number, significant: int = 12, longest: int = MAX_SHOWN_DIGITS
) -> dict[str, object]:
    """The result as text to copy, and whether it is exact."""
    if isinstance(value, Fraction):
        exact = _exact_decimal(value, longest)
        if exact is not None:
            return {"result": exact, "exact": True}
        described: dict[str, object] = {"result": _rounded(value, significant), "exact": False}
        if value.denominator < 10_000 and abs(value.numerator) < 1_000_000:
            described["exact_fraction"] = f"{value.numerator}/{value.denominator}"
        return described
    return {"result": _rounded(value, significant), "exact": False}


def calculate(expression: str) -> dict[str, object]:
    return {"expression": " ".join(expression.split()), **describe(evaluate(expression))}
