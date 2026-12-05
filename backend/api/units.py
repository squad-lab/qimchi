"""Normalize and display units without changing the underlying plot data."""

from __future__ import annotations

import base64
import math
import re
from dataclasses import dataclass
from html import unescape
from typing import Any, Mapping

import numpy as np

UNIT_META_KEY = "qimchi_units"
COLORBAR_TITLE_ANNOTATION_NAME = "qimchi-colorbar-title"
COLORBAR_TITLE_FONT_SIZE = 16
COLORBAR_TITLE_MATH_FONT_SIZE = 20
COLORBAR_TITLE_MIN_FONT_SIZE = 12
# The colorbar title lives in the figure's right margin. Cap how much of the
# plot a long one may claim, and shrink the type once it hits that cap.
COLORBAR_GUTTER_MIN_PX = 110
COLORBAR_GUTTER_MAX_PX = 180
# Covers the annotation's 0.02-paper offset from the plot's right edge.
COLORBAR_GUTTER_PADDING_PX = 16
# 6.75 is also a little bit off, but the best compromise for now
COLORBAR_TITLE_XSHIFT_PX = 6.75
COLORBAR_TITLE_YSHIFT_PX = -8
# Fira Sans glyph width adjusted for MathJax's smaller fraction terms.
_COLORBAR_GLYPH_EM = 0.45
TITLE_TEMPLATE_KEY = "title_template"

_PREFIXES: tuple[tuple[str, int], ...] = (
    ("Y", 24),
    ("Z", 21),
    ("E", 18),
    ("P", 15),
    ("T", 12),
    ("G", 9),
    ("M", 6),
    ("k", 3),
    ("", 0),
    ("m", -3),
    ("µ", -6),
    ("n", -9),
    ("p", -12),
    ("f", -15),
    ("a", -18),
    ("z", -21),
    ("y", -24),
)
_PREFIX_TO_EXPONENT = dict(_PREFIXES)
_EXPONENT_TO_PREFIX = {exponent: prefix for prefix, exponent in _PREFIXES}

_UNIT_ALIASES = {
    "": "",
    "1": "",
    "a.u.": "a.u.",
    "a.u": "a.u.",
    "arb": "a.u.",
    "arb.": "a.u.",
    "arbitraryunits": "a.u.",
    "ohm": "Ω",
    "ohms": "Ω",
    "Ohm": "Ω",
    "Ohms": "Ω",
    "Ω": "Ω",
    "volt": "V",
    "volts": "V",
    "amp": "A",
    "amps": "A",
    "ampere": "A",
    "amperes": "A",
    "siemens": "S",
    "second": "s",
    "seconds": "s",
    "u": "µ",
}

# Derived units are expanded for algebra and collapsed again for display.  New
# identities belong here rather than in plotting or filter code.
_UNIT_FACTORS: dict[str, dict[str, int]] = {
    "Ω": {"V": 1, "A": -1},
    "S": {"A": 1, "V": -1},
    "W": {"V": 1, "A": 1},
}
_DERIVED_FACTORS: tuple[tuple[dict[str, int], str], ...] = (
    ({"V": 1, "A": -1}, "Ω"),
    ({"A": 1, "V": -1}, "S"),
    ({"s": -1}, "Hz"),
    ({"V": 1, "A": 1}, "W"),
)

# Hz is preferred over 1/s for clarity
_KNOWN_BASE_UNITS = {
    "A",
    "Hz",
    "C",
    "F",
    "H",
    "J",
    "K",
    "Pa",
    "T",
    "V",
    "Wb",
    "cd",
    "g",
    "m",
    "mol",
    "rad",
    "s",
}
_SUPERSCRIPT_TO_ASCII = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
_ASCII_TO_SUPERSCRIPT = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")

_ELEMENTARY_CHARGE = 1.602176634e-19
_PLANCK_CONSTANT = 6.62607015e-34
SCALE_QUANTITIES: dict[str, dict[str, float | str]] = {
    "g0": {
        "value": _ELEMENTARY_CHARGE**2 / _PLANCK_CONSTANT,
        "unit": "S",
        "expression": "e^2 / h (G_0)",
        "latex_expression": r"\frac{e^{2}}{h}\;(G_{0})",
    },
    "2g0": {
        "value": 2 * _ELEMENTARY_CHARGE**2 / _PLANCK_CONSTANT,
        "unit": "S",
        "expression": "2e^2 / h (2G_0)",
        "latex_expression": r"\frac{2e^{2}}{h}\;(2G_{0})",
    },
    "r0": {
        "value": _PLANCK_CONSTANT / _ELEMENTARY_CHARGE**2,
        "unit": "Ω",
        "expression": "h / e^2 (R_0)",
        "latex_expression": r"\frac{h}{e^{2}}\;(R_{0})",
    },
}


@dataclass(frozen=True)
class Unit:
    """A symbolic unit expression and its scale relative to canonical units."""

    factors: tuple[tuple[str, int], ...] = ()
    scale: float = 1.0
    opaque: str | None = None

    @classmethod
    def from_parts(
        cls,
        factors: Mapping[str, int] | None = None,
        scale: float = 1.0,
        opaque: str | None = None,
    ) -> Unit:
        normalized = tuple(
            sorted(
                (symbol, power) for symbol, power in (factors or {}).items() if power
            )
        )
        return cls(normalized, scale, opaque)

    @property
    def factor_map(self) -> dict[str, int]:
        return dict(self.factors)

    @property
    def is_dimensionless(self) -> bool:
        return not self.factors and not self.opaque

    def multiply(self, other: Unit) -> Unit:
        if self.opaque or other.opaque:
            return Unit(opaque=_join_opaque(self, other, "·"))
        factors = self.factor_map
        for symbol, power in other.factors:
            factors[symbol] = factors.get(symbol, 0) + power
        return Unit.from_parts(factors, self.scale * other.scale)

    def divide(self, other: Unit) -> Unit:
        if self.opaque or other.opaque:
            return Unit(opaque=_join_opaque(self, other, "/"))
        factors = self.factor_map
        for symbol, power in other.factors:
            factors[symbol] = factors.get(symbol, 0) - power
        return Unit.from_parts(factors, self.scale / other.scale)

    def power(self, exponent: int) -> Unit:
        if self.opaque:
            return Unit(opaque=f"({self.opaque})^{exponent}")
        return Unit.from_parts(
            {symbol: power * exponent for symbol, power in self.factors},
            self.scale**exponent,
        )


def _join_opaque(left: Unit, right: Unit, operator: str) -> str:
    return f"{render_unit(left)} {operator} {render_unit(right)}".strip()


def sanitize_label(value: Any, fallback: str = "") -> str:
    """Return a safe, compact plain-text instrument label."""
    text = unescape(str(value or ""))
    text = re.sub(r"<[^>]*>", "", text)
    text = " ".join(text.split()).strip()
    return text or fallback


def _normalize_unit_text(value: Any) -> str:
    text = unescape(str(value or "")).strip()
    text = text.replace("μ", "µ").replace("Ω", "Ω")
    text = text.replace("⋅", "·").replace("×", "·")
    text = re.sub(r"\s+", "", text)
    return _UNIT_ALIASES.get(text, text)


def _split_prefixed_symbol(token: str) -> tuple[str, int] | None:
    token = _UNIT_ALIASES.get(token, token)
    if token in _UNIT_FACTORS or token in _KNOWN_BASE_UNITS:
        return token, 0
    for prefix, exponent in (*_PREFIXES, ("u", -6)):
        if not prefix or not token.startswith(prefix):
            continue
        symbol = _UNIT_ALIASES.get(token[len(prefix) :], token[len(prefix) :])
        if symbol in _UNIT_FACTORS or symbol in _KNOWN_BASE_UNITS:
            return symbol, exponent
    return None


def _parse_factor(token: str) -> tuple[str, int, int] | None:
    if not token:
        return None
    token = token.strip("()")
    exponent = 1
    match = re.fullmatch(r"(.+?)\^\(?(-?\d+)\)?", token)
    if match:
        token, exponent_text = match.groups()
        exponent = int(exponent_text)
    else:
        match = re.fullmatch(r"(.+?)([⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+)", token)
        if match:
            token, exponent_text = match.groups()
            exponent = int(exponent_text.translate(_SUPERSCRIPT_TO_ASCII))
    parsed = _split_prefixed_symbol(token)
    if parsed is None:
        return None
    symbol, prefix_exponent = parsed
    return symbol, exponent, prefix_exponent * exponent


def parse_unit(value: Any) -> Unit:
    """Parse common SI expressions while preserving unknown domain units."""
    text = _normalize_unit_text(value)
    if not text:
        return Unit()
    if text == "a.u.":
        return Unit(opaque=text)

    parts = re.split(r"([/·*])", text)
    factors: dict[str, int] = {}
    scale_exponent = 0
    sign = 1
    for part in parts:
        if not part:
            continue
        if part in ("·", "*"):
            continue
        if part == "/":
            sign = -1
            continue
        if part == "1":
            continue
        parsed = _parse_factor(part)
        if parsed is None:
            return Unit(opaque=text)
        symbol, power, prefix_power = parsed
        expanded = _UNIT_FACTORS.get(symbol, {symbol: 1})
        for base_symbol, base_power in expanded.items():
            factors[base_symbol] = (
                factors.get(base_symbol, 0) + sign * power * base_power
            )
        scale_exponent += sign * prefix_power
    return Unit.from_parts(factors, 10.0**scale_exponent)


def _power_text(power: int, *, latex: bool) -> str:
    if power == 1:
        return ""
    return f"^{{{power}}}" if latex else str(power).translate(_ASCII_TO_SUPERSCRIPT)


def _canonical_symbol(factors: Mapping[str, int]) -> str | None:
    compact = {symbol: power for symbol, power in factors.items() if power}
    for derived_factors, symbol in _DERIVED_FACTORS:
        if compact == derived_factors:
            return symbol
    if len(compact) == 1:
        symbol, power = next(iter(compact.items()))
        if power == 1:
            return symbol
    return None


def _factor_derived_units(factors: Mapping[str, int]) -> dict[str, int]:
    """Greedily expose derived units inside larger compound expressions."""
    remaining = {symbol: power for symbol, power in factors.items() if power}
    rendered: dict[str, int] = {}
    for identity, symbol in _DERIVED_FACTORS:
        # To ensure V/s is left as-is and not as Hz·V
        # 1/s alone is shown as Hz (see _canonical_symbol)
        if all(power < 0 for power in identity.values()):
            continue
        while all(
            remaining.get(base, 0) >= power
            if power > 0
            else remaining.get(base, 0) <= power
            for base, power in identity.items()
        ):
            for base, power in identity.items():
                remaining[base] = remaining.get(base, 0) - power
                if remaining[base] == 0:
                    del remaining[base]
            rendered[symbol] = rendered.get(symbol, 0) + 1
    for symbol, power in remaining.items():
        rendered[symbol] = rendered.get(symbol, 0) + power
    return rendered


def _format_symbol(symbol: str, *, latex: bool) -> str:
    if not latex:
        return symbol

    prefix = ""
    base = symbol
    if len(symbol) > 1 and symbol[0] in _PREFIX_TO_EXPONENT:
        prefix, base = symbol[0], symbol[1:]

    if base == "Ω":
        prefix_text = (
            r"\mu" if prefix == "µ" else rf"\mathrm{{{prefix}}}" if prefix else ""
        )
        return prefix_text + r"\Omega"
    if prefix == "µ":
        return rf"\mu\mathrm{{{base}}}"
    return rf"\mathrm{{{prefix}{base}}}"


def _engineering_exponent(scale: float) -> int | None:
    if not math.isfinite(scale) or scale <= 0:
        return None
    exponent = round(math.log10(scale))
    if not math.isclose(scale, 10.0**exponent, rel_tol=1e-12):
        return None
    return exponent if exponent in _EXPONENT_TO_PREFIX else None


def _split_factors(
    factors: Mapping[str, int],
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    factors = _factor_derived_units(factors)
    numerator = [(symbol, power) for symbol, power in factors.items() if power > 0]
    denominator = [(symbol, -power) for symbol, power in factors.items() if power < 0]
    return sorted(numerator), sorted(denominator)


def _prefix_power(factors: Mapping[str, int]) -> int:
    """
    Return the power of the prefixed factor, or 0 when no prefix is valid.

    Prefix the first numerator factor. Its power scales the prefix, so mm² is
    10⁻⁶ m². For reciprocal units, prefix a first-power denominator factor;
    for example, 1/mV is 10³/V.

    """
    if _canonical_symbol(factors):
        return 1
    numerator, denominator = _split_factors(factors)
    if numerator:
        return numerator[0][1]
    if denominator and denominator[0][1] == 1:
        return 1
    return 0


def _format_factors(
    factors: Mapping[str, int], *, prefix_exponent: int = 0, latex: bool = False
) -> str:
    """
    Format a unit with ``prefix_exponent`` applied to its first factor.

    The exponent applies to the symbol: 3 on m² produces km², or 10⁶ m².

    """
    canonical = _canonical_symbol(factors)
    prefix = _EXPONENT_TO_PREFIX.get(prefix_exponent)
    if canonical and prefix is not None:
        symbol = f"{prefix}{canonical}"
        return _format_symbol(symbol, latex=latex)

    numerator, denominator = _split_factors(factors)
    if prefix_exponent and prefix is not None:
        if numerator:
            numerator[0] = (f"{prefix}{numerator[0][0]}", numerator[0][1])
        elif denominator and denominator[0][1] == 1:
            # 1/V displayed at 10³ means "per mV": the prefix inverts.
            inverse_prefix = _EXPONENT_TO_PREFIX.get(-prefix_exponent)
            if inverse_prefix is not None:
                denominator[0] = (f"{inverse_prefix}{denominator[0][0]}", 1)

    def join(items: list[tuple[str, int]]) -> str:
        separator = r"\," if latex else "·"
        rendered = separator.join(
            f"{_format_symbol(symbol, latex=latex)}{_power_text(power, latex=latex)}"
            for symbol, power in items
        )
        return rendered

    top = join(numerator) or ("1" if denominator else "")
    bottom = join(denominator)
    if not bottom:
        return top
    return f"\\frac{{{top}}}{{{bottom}}}" if latex else f"{top}/{bottom}"


def render_unit(unit: Unit | str | None, *, latex: bool = False) -> str:
    parsed = parse_unit(unit) if not isinstance(unit, Unit) else unit
    if parsed.opaque:
        return f"\\mathrm{{{parsed.opaque}}}" if latex else parsed.opaque
    if parsed.is_dimensionless:
        return ""
    exponent = _engineering_exponent(parsed.scale)
    power = _prefix_power(parsed.factor_map)
    if exponent is not None and (exponent == 0 or power):
        symbol_exponent = exponent // power if power else 0
        if (
            symbol_exponent * power == exponent
            and symbol_exponent in _EXPONENT_TO_PREFIX
        ):
            return _format_factors(
                parsed.factor_map, prefix_exponent=symbol_exponent, latex=latex
            )
    base = _format_factors(parsed.factor_map, latex=latex)
    scale_text = f"{parsed.scale:g}"
    return f"{scale_text}\\,{base}" if latex else f"{scale_text} {base}"


def sanitize_unit(value: Any) -> str:
    return render_unit(parse_unit(value))


def multiply_units(left: Unit | str | None, right: Unit | str | None) -> Unit:
    return (parse_unit(left) if not isinstance(left, Unit) else left).multiply(
        parse_unit(right) if not isinstance(right, Unit) else right
    )


def divide_units(numerator: Unit | str | None, denominator: Unit | str | None) -> Unit:
    return (
        parse_unit(numerator) if not isinstance(numerator, Unit) else numerator
    ).divide(
        parse_unit(denominator) if not isinstance(denominator, Unit) else denominator
    )


def inverse_unit(unit: Unit | str | None) -> Unit:
    return (parse_unit(unit) if not isinstance(unit, Unit) else unit).power(-1)


def coefficient_unit(y_unit: str | None, x_unit: str | None, power: int) -> Unit:
    return divide_units(y_unit, parse_unit(x_unit).power(power))


def _nearest_prefix_exponent(value_in_base_units: float) -> int:
    if not value_in_base_units or not math.isfinite(value_in_base_units):
        return 0
    magnitude = math.log10(abs(value_in_base_units))
    nearest_integer = round(magnitude)
    if math.isclose(magnitude, nearest_integer, abs_tol=1e-12):
        magnitude = float(nearest_integer)
    exponent = 3 * math.floor(magnitude / 3)
    return min(24, max(-24, exponent))


def _format_mantissa(
    value: float,
    max_decimals: int | None = None,
    significant_digits: int | None = None,
) -> str:
    # Prefix selection is the policy.  ``g`` merely avoids binary-float noise;
    # it is deliberately not a fixed significant-digit or decimal-place rule.
    if significant_digits is not None:
        return f"{value:.{significant_digits}g}"
    if max_decimals is not None:
        return f"{value:.{max_decimals}f}".rstrip("0").rstrip(".")
    return f"{value:.8g}"


def format_quantity(
    value: float,
    unit: Unit | str | None,
    *,
    latex: bool = False,
    max_decimals: int | None = None,
    significant_digits: int | None = None,
) -> str:
    """Move a scalar to its nearest engineering prefix for presentation."""
    parsed = parse_unit(unit) if not isinstance(unit, Unit) else unit
    if parsed.opaque:
        separator = r"\," if latex else " "
        return (
            f"{_format_mantissa(value, max_decimals, significant_digits)}{separator}"
            f"{render_unit(parsed, latex=latex)}"
        )
    value_in_base_units = value * parsed.scale
    power = _prefix_power(parsed.factor_map)
    # A prefix on m² moves the value by 10⁶ per step, so pick it from the
    # value's square root: 0.0021 m² is 2100 mm².
    prefix_exponent = (
        _nearest_prefix_exponent(abs(value_in_base_units) ** (1 / power))
        if power > 0
        else 0
    )
    displayed_value = value_in_base_units / (10.0 ** (prefix_exponent * max(power, 0)))
    unit_text = _format_factors(
        parsed.factor_map, prefix_exponent=prefix_exponent, latex=latex
    )
    mantissa = _format_mantissa(displayed_value, max_decimals, significant_digits)
    if not unit_text:
        return mantissa
    separator = r"\," if latex else " "
    return f"{mantissa}{separator}{unit_text}"


def axis_definition(
    label: Any, unit: Any = "", *, fallback: str = ""
) -> dict[str, str]:
    return {
        "label": sanitize_label(label, fallback),
        "unit": sanitize_unit(unit),
    }


def resolve_axis_definition(
    data: Any, metadata: Mapping[str, Any], variable: str
) -> dict[str, str]:
    """Resolve label/unit independently, preferring instrument-backed attrs."""
    attrs: Mapping[str, Any] = {}
    try:
        attrs = data[variable].attrs
    except (KeyError, TypeError, AttributeError):
        pass
    meta = metadata.get(variable, {}) if isinstance(metadata, Mapping) else {}
    if not isinstance(meta, Mapping):
        meta = {}
    label = (
        attrs.get("label") or attrs.get("long_name") or meta.get("label") or variable
    )
    unit = (
        attrs.get("unit")
        or attrs.get("units")
        or meta.get("unit")
        or meta.get("units")
        or ""
    )
    return axis_definition(label, unit, fallback=variable)


def scale_quantity_label_suffix(expression: Any) -> str:
    """Return the multiplier suffix for a quantity-scaled axis."""
    return f" [x {expression}]"


def _split_scale_suffix(label: Any) -> tuple[str, str]:
    clean_label = sanitize_label(label, "")
    for quantity in SCALE_QUANTITIES.values():
        expression = str(quantity["expression"])
        latex_expression = quantity["latex_expression"]
        # Accept the legacy division-style suffix.
        for suffix in (
            scale_quantity_label_suffix(expression),
            f" [/ {expression}]",
        ):
            if clean_label.endswith(suffix):
                return (
                    clean_label[: -len(suffix)],
                    rf"\;\left[\times {latex_expression}\right]",
                )
    return clean_label, ""


# Labels for the unitless result of each normalization method.
NORMALIZATION_NOTES = {"max": "normalized", "zscore": "z-score"}


def _derivative_note(label: Any) -> str:
    """Typeset a normalization method appended to a derivative label."""
    clean_label = sanitize_label(label, "")
    for note in NORMALIZATION_NOTES.values():
        if clean_label.endswith(f", {note}"):
            return rf",\ \text{{{note}}}"
    return ""


def _axis_title_with_rendered_unit(label: Any, latex_unit: str) -> str:
    clean_label, suffix_latex = _split_scale_suffix(label)

    latex_label = latex_text(clean_label).replace(" ", r"\ ")
    if not latex_unit and not suffix_latex:
        return clean_label
    unit_suffix = rf"\;\left({latex_unit}\right)" if latex_unit else ""
    return rf"$\mathrm{{{latex_label}}}{suffix_latex}{unit_suffix}$"


def axis_title(definition: Mapping[str, Any]) -> str:
    return _axis_title_with_rendered_unit(
        definition.get("label"),
        render_unit(definition.get("unit"), latex=True),
    )


def plain_axis_title(definition: Mapping[str, Any]) -> str:
    """Return a plain ``Label (unit)`` title for Plotly hover text."""
    normalized = axis_definition(definition.get("label"), definition.get("unit"))
    unit = render_unit(normalized["unit"])
    return f"{normalized['label']} ({unit})" if unit else normalized["label"]


HOVER_DIGITS = 3
_MAX_HOVER_DIGITS = 12
# Enough of an array to judge its step without copying a whole heat map.
_HOVER_STEP_SAMPLE = 100_000
_HOVER_VALUE_RE = re.compile(r"%\{(x|y|z|customdata):\.\d+~s\}")


def _numeric_values(values: Any) -> np.ndarray | None:
    if isinstance(values, Mapping) and "bdata" in values and "dtype" in values:
        try:
            array = np.frombuffer(
                base64.b64decode(values["bdata"]), dtype=values["dtype"]
            )
        except (TypeError, ValueError):
            return None
        shape = values.get("shape")
        if isinstance(shape, str) and shape:
            try:
                array = array.reshape([int(n) for n in shape.split(",")])
            except ValueError:
                pass
        return array
    if isinstance(values, np.ndarray):
        return values
    try:
        return np.asarray(values, dtype=float)
    except (TypeError, ValueError):
        return None


def hover_digits(values: Any) -> int:
    """Return enough significant digits to distinguish neighbouring values."""
    array = _numeric_values(values)
    if array is None or array.dtype.kind not in "fiu" or array.size < 2:
        return HOVER_DIGITS
    if array.dtype.kind == "f" and np.isnan(array).all():
        return HOVER_DIGITS
    with np.errstate(all="ignore"):
        largest = max(abs(float(np.nanmin(array))), abs(float(np.nanmax(array))))
    if not math.isfinite(largest) or largest == 0:
        return HOVER_DIGITS
    rows = array.reshape(-1, array.shape[-1]) if array.ndim > 1 else array[None, :]
    # Only the sample is copied, never a whole live heat map.
    sample = rows[
        : max(1, _HOVER_STEP_SAMPLE // rows.shape[1]), :_HOVER_STEP_SAMPLE
    ].astype(float)
    steps = np.abs(np.diff(sample, axis=-1)).ravel()
    steps = steps[np.isfinite(steps) & (steps > 0)]
    if not steps.size:
        return HOVER_DIGITS
    # The typical step, not the smallest: noise makes some steps arbitrarily small.
    step = float(np.median(steps))
    digits = math.floor(math.log10(largest)) - math.floor(math.log10(step)) + 1
    return min(_MAX_HOVER_DIGITS, max(HOVER_DIGITS, digits))


def fit_hover_precision(figure: Any) -> None:
    """Format hover values with precision based on data."""
    for trace in figure.data:
        template = getattr(trace, "hovertemplate", None)
        if not isinstance(template, str):
            continue
        digits: dict[str, int] = {}

        def _value(match: re.Match[str]) -> str:
            axis = match.group(1)
            if axis not in digits:
                digits[axis] = hover_digits(getattr(trace, axis, None))
            return f"%{{{axis}:.{digits[axis]}~s}}"

        fitted = _HOVER_VALUE_RE.sub(_value, template)
        if fitted != template:
            trace.hovertemplate = fitted


def _takes_prefix(unit: Unit) -> bool:
    """
    Whether an SI prefix can be written on the unit

    For example, V²·s would read as (mV)².

    """
    if _prefix_power(unit.factor_map) != 1:
        return False
    plain = _format_factors(unit.factor_map)
    return any(
        _format_factors(unit.factor_map, prefix_exponent=exponent) != plain
        for exponent in (-3, 3)
    )


def hover_entry(definition: Mapping[str, Any], placeholder: str) -> str:
    """Build a Plotly hover line with engineering notation."""
    normalized = axis_definition(definition.get("label"), definition.get("unit"))
    label = normalized["label"]
    unit = parse_unit(normalized["unit"])
    symbol = render_unit(unit)

    # Values without a unit to scale get a prefix too, or small ones would
    # read as 0. `fit_hover_precision` adds digits where the data needs them.
    value = f"%{{{placeholder}:.{HOVER_DIGITS}~s}}"
    if symbol and not unit.opaque and unit.scale == 1.0 and _takes_prefix(unit):
        # Separate a numeric value from units that begin with a digit.
        separator = " " if symbol[0].isdigit() else ""
        return f"{label}: {value}{separator}{symbol}"
    if symbol:
        return f"{label} ({symbol}): {value}"
    return f"{label}: {value}"


def _axis_unit_layout_definition(definition: Mapping[str, Any]) -> dict[str, Any]:
    """Add display-only engineering scales generated by the unit engine."""
    normalized = axis_definition(definition.get("label"), definition.get("unit"))
    parsed = parse_unit(normalized["unit"])
    enriched: dict[str, Any] = dict(normalized)
    enriched["engineering_scale"] = parsed.scale
    # Plain-text forms are for UI that cannot typeset TeX, such as slider labels.
    enriched["unit_text"] = render_unit(parsed)

    if parsed.opaque or parsed.is_dimensionless:
        enriched["engineering_units"] = {}
        enriched["engineering_units_text"] = {}
        enriched["engineering_titles"] = {}
        return enriched

    unprefixed = _format_factors(parsed.factor_map, latex=True)
    power = _prefix_power(parsed.factor_map)
    units: dict[str, str] = {}
    units_text: dict[str, str] = {}
    titles: dict[str, str] = {}
    for _prefix, exponent in _PREFIXES:
        latex_unit = _format_factors(
            parsed.factor_map,
            prefix_exponent=exponent,
            latex=True,
        )
        # Do not offer prefixes that the rendered unit cannot represent.
        if exponent and (not power or latex_unit == unprefixed):
            continue
        # Keyed by how far the values move: mm² is 10⁻⁶ m².
        key = str(exponent * power) if exponent else "0"
        units[key] = latex_unit
        units_text[key] = _format_factors(parsed.factor_map, prefix_exponent=exponent)
        titles[key] = _axis_title_with_rendered_unit(
            normalized["label"],
            latex_unit,
        )
    enriched["engineering_units"] = units
    enriched["engineering_units_text"] = units_text
    enriched["engineering_titles"] = titles
    return enriched


def axis_display_definition(definition: Mapping[str, Any]) -> dict[str, Any]:
    """Forms of the label, unit and the SI-prefixed unit used to show values."""
    return _axis_unit_layout_definition(definition)


def derivative_axis_title(
    numerator_label: Any,
    denominator_label: Any,
    unit: Unit | str | None,
    *,
    result_label: Any = "",
    compact: bool = False,
    compact_denominator: str = "x",
) -> str:
    """Render a derivative title for a full-sized Cartesian axis."""
    return _derivative_title_with_rendered_unit(
        numerator_label,
        denominator_label,
        render_unit(unit, latex=True),
        result_label=result_label,
        compact=compact,
        compact_denominator=compact_denominator,
    )


def _derivative_title_with_rendered_unit(
    numerator_label: Any,
    denominator_label: Any,
    latex_unit: str,
    *,
    result_label: Any = "",
    compact: bool = False,
    compact_denominator: str = "x",
) -> str:
    if compact:
        denominator_symbol = "y" if compact_denominator == "y" else "x"
        numerator_term = r"\mathrm{d}z"
        denominator_term = rf"\mathrm{{d}}{denominator_symbol}"
    else:
        numerator = latex_text(numerator_label).replace(" ", r"\ ")
        denominator = latex_text(denominator_label).replace(" ", r"\ ")
        numerator_term = rf"\mathrm{{d}}\,\mathrm{{{numerator}}}"
        denominator_term = rf"\mathrm{{d}}\,\mathrm{{{denominator}}}"
    _, scale_suffix = _split_scale_suffix(result_label)
    scale_suffix = scale_suffix or _derivative_note(result_label)
    unit_suffix = rf"\;\left({latex_unit}\right)" if latex_unit else ""
    return (
        rf"$\frac{{{numerator_term}}}{{{denominator_term}}}"
        rf"{scale_suffix}{unit_suffix}$"
    )


def colorbar_title_font_size(text: Any) -> int:
    """Fit a colorbar title to its gutter, starting fractions at a larger size."""
    body = sanitize_label(text, "").lstrip("$")
    base = (
        COLORBAR_TITLE_MATH_FONT_SIZE
        if body.startswith(r"\frac")
        else COLORBAR_TITLE_FONT_SIZE
    )
    length = _plain_latex_length(text)
    if length <= 0:
        return base
    budget = COLORBAR_GUTTER_MAX_PX - COLORBAR_GUTTER_PADDING_PX
    fitted = int(budget / ((length + 1) * _COLORBAR_GLYPH_EM))
    return max(COLORBAR_TITLE_MIN_FONT_SIZE, min(base, fitted))


def _plain_latex_length(text: Any) -> int:
    """Estimate rendered TeX width, counting a fraction by its longer term."""
    body = sanitize_label(text, "").strip("$")
    # Innermost fractions first, so nested ones collapse from the inside out.
    fraction = re.compile(r"\\frac\{([^{}]*)\}\{([^{}]*)\}")
    for _ in range(8):
        body, replaced = fraction.subn(
            lambda match: max(match.group(1), match.group(2), key=len), body
        )
        if not replaced:
            break
    body = re.sub(r"\\(?:mathrm|left|right|displaystyle)\b", "", body)
    body = re.sub(r"\\[;,!:> ]", " ", body)
    # Any remaining control sequence draws roughly one glyph (\times, \Omega).
    body = re.sub(r"\\[A-Za-z]+", "x", body)
    body = re.sub(r"[{}^_]", "", body)
    return len(body.strip())


def colorbar_gutter_px(title: Any, font_size: int | None = None) -> int:
    """Return a capped right gutter wide enough for the colorbar title."""
    size = font_size if font_size is not None else colorbar_title_font_size(title)
    # A glyph of slack covers the engineering prefix the frontend may add.
    estimate = (_plain_latex_length(title) + 1) * _COLORBAR_GLYPH_EM * size
    return int(
        min(
            COLORBAR_GUTTER_MAX_PX,
            max(COLORBAR_GUTTER_MIN_PX, estimate + COLORBAR_GUTTER_PADDING_PX),
        )
    )


def colorbar_title_annotation(text: str) -> dict[str, Any]:
    """Return the horizontal, MathJax-safe title used above heatmap colorbars."""
    return {
        "name": COLORBAR_TITLE_ANNOTATION_NAME,
        "text": text,
        "xref": "paper",
        "yref": "paper",
        "x": 1.02,
        "xshift": COLORBAR_TITLE_XSHIFT_PX,
        "y": 0.84,
        "yshift": COLORBAR_TITLE_YSHIFT_PX,
        "xanchor": "left",
        "yanchor": "bottom",
        "align": "left",
        "textangle": 0,
        "showarrow": False,
        "font": {"size": colorbar_title_font_size(text)},
    }


def set_figure_colorbar_title(figure: Any, title: str) -> None:
    """Set a heatmap title without Plotly's rotated-MathJax colorbar bug."""
    annotations = [
        annotation.to_plotly_json()
        if hasattr(annotation, "to_plotly_json")
        else dict(annotation)
        for annotation in (figure.layout.annotations or [])
    ]
    for index, annotation in enumerate(annotations):
        if annotation.get("name") == COLORBAR_TITLE_ANNOTATION_NAME:
            font = {**(annotation.get("font") or {})}
            font["size"] = colorbar_title_font_size(title)
            annotations[index] = {**annotation, "text": title, "font": font}
            break
    else:
        annotations.append(colorbar_title_annotation(title))
    figure.update_layout(
        annotations=annotations,
        coloraxis={"colorbar": {"title": {"text": ""}}},
        # A filter can lengthen the title; widen the gutter so it still fits.
        margin={"r": colorbar_gutter_px(title)},
    )


AXES_META_KEY = "qimchi_axes"


def unit_layout_meta(**axes: Mapping[str, Any]) -> dict[str, Any]:
    return {
        UNIT_META_KEY: {
            name: _axis_unit_layout_definition(value) for name, value in axes.items()
        }
    }


def axes_layout_meta(**kinds: Mapping[str, Any]) -> dict[str, Any]:
    """Record each axis variable and whether it contains measured data."""
    return {AXES_META_KEY: dict(kinds)}


def figure_axis_is_dependent(figure: Mapping[str, Any], axis: str) -> bool:
    """True when that axis of a built figure holds a measured quantity."""
    layout = figure.get("layout", {})
    meta = layout.get("meta", {}) if isinstance(layout, Mapping) else {}
    kinds = meta.get(AXES_META_KEY, {}) if isinstance(meta, Mapping) else {}
    entry = kinds.get(axis) if isinstance(kinds, Mapping) else None
    return bool(entry.get("dependent")) if isinstance(entry, Mapping) else False


def axis_definition_from_figure(figure: Mapping[str, Any], axis: str) -> dict[str, str]:
    layout = figure.get("layout", {})
    meta = layout.get("meta", {}) if isinstance(layout, Mapping) else {}
    definitions = meta.get(UNIT_META_KEY, {}) if isinstance(meta, Mapping) else {}
    definition = definitions.get(axis) if isinstance(definitions, Mapping) else None
    if isinstance(definition, Mapping):
        return axis_definition(definition.get("label"), definition.get("unit"))

    if axis == "z":
        title = (
            layout.get("coloraxis", {})
            .get("colorbar", {})
            .get("title", {})
            .get("text", "")
        )
    else:
        title_obj = layout.get(f"{axis}axis", {}).get("title", {})
        title = (
            title_obj.get("text", "") if isinstance(title_obj, Mapping) else title_obj
        )
    match = re.fullmatch(r"\s*(.*?)\s*\(([^()]*)\)\s*", str(title or ""))
    if match:
        return axis_definition(match.group(1), match.group(2))
    return axis_definition(title or axis.upper(), "")


def axis_title_template_from_figure(figure: Any, axis: str) -> dict[str, Any] | None:
    """Return structured title metadata retained by an earlier filter."""
    if isinstance(figure, Mapping):
        layout = figure.get("layout", {})
        meta = layout.get("meta", {}) if isinstance(layout, Mapping) else {}
    else:
        meta = dict(getattr(getattr(figure, "layout", None), "meta", None) or {})
    definitions = meta.get(UNIT_META_KEY, {}) if isinstance(meta, Mapping) else {}
    definition = definitions.get(axis) if isinstance(definitions, Mapping) else None
    template = (
        definition.get(TITLE_TEMPLATE_KEY) if isinstance(definition, Mapping) else None
    )
    return dict(template) if isinstance(template, Mapping) else None


def set_figure_hover_entry(
    figure: Any, axis: str, definition: Mapping[str, Any], label: Any = None
) -> None:
    """Update an axis entry in every trace's hover template."""
    entry = hover_entry(
        {"label": label or definition.get("label"), "unit": definition.get("unit")},
        axis,
    )
    placeholder = f"%{{{axis}"
    for trace in figure.data:
        template = getattr(trace, "hovertemplate", None)
        if not isinstance(template, str) or placeholder not in template:
            continue
        extra = "<extra></extra>" if template.endswith("<extra></extra>") else ""
        body = template[: len(template) - len(extra)]
        lines = [entry if placeholder in line else line for line in body.split("<br>")]
        trace.hovertemplate = "<br>".join(lines) + extra
    fit_hover_precision(figure)


def set_figure_axis_definition(
    figure: Any,
    axis: str,
    definition: Mapping[str, Any],
    *,
    update_title: bool = True,
) -> None:
    """Update semantic axis metadata and, by default, its displayed title."""
    normalized = axis_definition(definition.get("label"), definition.get("unit"))
    current_meta = dict(figure.layout.meta or {})
    definitions = dict(current_meta.get(UNIT_META_KEY, {}))
    enriched = _axis_unit_layout_definition(normalized)
    existing = definitions.get(axis)
    if not update_title and isinstance(existing, Mapping):
        existing_normalized = axis_definition(
            existing.get("label"), existing.get("unit")
        )
        if existing_normalized == normalized:
            for key in (TITLE_TEMPLATE_KEY, "engineering_titles"):
                if key in existing:
                    enriched[key] = existing[key]
    definitions[axis] = enriched
    current_meta[UNIT_META_KEY] = definitions
    figure.update_layout(meta=current_meta)
    if not update_title:
        return
    set_figure_hover_entry(figure, axis, normalized)
    title = axis_title(normalized)
    if axis == "z":
        set_figure_colorbar_title(figure, title)
    else:
        figure.update_layout(**{f"{axis}axis": {"title": {"text": title}}})


def set_figure_derivative_axis_definition(
    figure: Any,
    axis: str,
    numerator_label: Any,
    denominator_label: Any,
    definition: Mapping[str, Any],
    *,
    compact: bool = False,
    compact_denominator: str = "x",
) -> None:
    """Set derivative metadata without losing its TeX form during SI scaling."""
    normalized = axis_definition(definition.get("label"), definition.get("unit"))
    enriched = _axis_unit_layout_definition(normalized)
    enriched[TITLE_TEMPLATE_KEY] = {
        "kind": "derivative",
        "numerator_label": sanitize_label(numerator_label, "Y"),
        "denominator_label": sanitize_label(denominator_label, "X"),
        "compact": compact,
        "compact_denominator": compact_denominator,
    }
    enriched["engineering_titles"] = {
        exponent: _derivative_title_with_rendered_unit(
            numerator_label,
            denominator_label,
            latex_unit,
            result_label=normalized["label"],
            compact=compact,
            compact_denominator=compact_denominator,
        )
        for exponent, latex_unit in enriched["engineering_units"].items()
    }

    current_meta = dict(figure.layout.meta or {})
    definitions = dict(current_meta.get(UNIT_META_KEY, {}))
    definitions[axis] = enriched
    current_meta[UNIT_META_KEY] = definitions
    figure.update_layout(meta=current_meta)
    # Hover labels do not render TeX; use the plain-text title.
    compact_symbol = "y" if compact_denominator == "y" else "x"
    set_figure_hover_entry(
        figure,
        axis,
        normalized,
        label=f"dz/d{compact_symbol}" if compact else None,
    )

    title = derivative_axis_title(
        numerator_label,
        denominator_label,
        normalized["unit"],
        result_label=normalized["label"],
        compact=compact,
        compact_denominator=compact_denominator,
    )
    if axis == "z":
        set_figure_colorbar_title(figure, title)
    else:
        figure.update_layout(**{f"{axis}axis": {"title": {"text": title}}})


def latex_text(value: Any) -> str:
    """Escape ordinary text for use inside ``\\mathrm{...}``."""
    text = sanitize_label(value)
    replacements = {
        "\\": r"\backslash{}",
        "_": r"\_",
        "%": r"\%",
        "&": r"\&",
        "#": r"\#",
        "{": r"\{",
        "}": r"\}",
        "$": r"\$",
        # The app's MathJax has only the base and ams packages, so no \char.
        "^": r"{\hat{}}",
        "~": r"{\sim}",
    }
    return "".join(replacements.get(char, char) for char in text)
