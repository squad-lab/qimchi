"""Tests for semantic plot-unit normalization, algebra, and formatting."""

from __future__ import annotations

import warnings

import numpy as np
import xarray as xr

from api import units
from api.figures import HeatMap, Line
from api.units import (
    axis_definition_from_figure,
    coefficient_unit,
    divide_units,
    format_quantity,
    inverse_unit,
    multiply_units,
    render_unit,
    sanitize_label,
    sanitize_unit,
)


def test_labels_and_units_are_sanitized_centrally():
    assert sanitize_label(" <b>Drain&nbsp;current</b>  ") == "Drain current"
    assert sanitize_unit("Ohms") == "Ω"
    assert sanitize_unit("uA") == "µA"
    assert sanitize_unit("volts") == "V"


def test_unit_algebra_simplifies_compatible_compounds():
    assert render_unit(divide_units("V", "A")) == "Ω"
    assert render_unit(divide_units("A", "V")) == "S"
    assert render_unit(divide_units("V", "mA")) == "kΩ"
    assert render_unit(multiply_units("A", "V")) == "W"
    assert render_unit(inverse_unit("s")) == "Hz"
    assert render_unit(coefficient_unit("A", "V", 2)) == "S/V"


def test_fit_quantities_move_to_an_engineering_prefix_without_fixed_precision():
    assert format_quantity(1.2e-3, "V") == "1.2 mV"
    assert format_quantity(1.23456789e3, "Ω") == "1.2345679 kΩ"
    assert format_quantity(-2e-6, "A", latex=True) == r"-2\,\mu\mathrm{A}"


def test_hover_quantities_round_to_at_most_two_decimal_places():
    assert format_quantity(-42.8901e-12, "A", max_decimals=2) == "-42.89 pA"
    assert format_quantity(-0.36004, "V", max_decimals=2) == "-360.04 mV"
    assert format_quantity(1.2, "deg", max_decimals=2) == "1.2 deg"


def test_line_figure_uses_instrument_attrs_and_preserves_semantic_metadata():
    dataset = xr.Dataset(
        {"current": ("gate", np.array([1e-6, 2e-6, 3e-6]))},
        coords={"gate": np.array([0.0, 1e-3, 2e-3])},
    )
    dataset["gate"].attrs = {"label": "<b>Gate&nbsp;bias</b>", "units": "volts"}
    dataset["current"].attrs = {"long_name": "Drain current", "unit": "uA"}
    metadata = {
        "gate": {"label": "metadata gate", "unit": "mV"},
        "current": {"label": "metadata current", "unit": "A"},
    }

    figure = Line(metadata, dataset, ["gate"], ["current"]).plot().to_dict()

    assert figure["layout"]["xaxis"]["title"]["text"] == (
        r"$\mathrm{Gate\ bias}\;\left(\mathrm{V}\right)$"
    )
    assert figure["layout"]["yaxis"]["title"]["text"] == (
        r"$\mathrm{Drain\ current}\;\left(\mu\mathrm{A}\right)$"
    )
    assert figure["layout"]["xaxis"]["exponentformat"] == "power"
    assert figure["layout"]["xaxis"]["tickformat"] == ""
    assert figure["layout"]["yaxis"]["showexponent"] == "last"
    assert axis_definition_from_figure(figure, "x") == {
        "label": "Gate bias",
        "unit": "V",
    }
    assert axis_definition_from_figure(figure, "y") == {
        "label": "Drain current",
        "unit": "µA",
    }
    assert figure["layout"]["meta"]["qimchi_units"]["x"]["engineering_scale"] == 1
    assert figure["layout"]["meta"]["qimchi_units"]["x"]["engineering_titles"][
        "-3"
    ] == (r"$\mathrm{Gate\ bias}\;\left(\mathrm{mV}\right)$")


def test_heatmap_carries_z_unit_metadata_and_latex_colorbar():
    dataset = xr.Dataset(
        {"voltage": (("gate", "bias"), np.arange(9.0).reshape(3, 3))},
        coords={"gate": [0.0, 1.0, 2.0], "bias": [0.0, 1.0, 2.0]},
    )
    dataset["gate"].attrs = {"label": "Gate", "unit": "V"}
    dataset["bias"].attrs = {"label": "Bias", "unit": "A"}
    dataset["voltage"].attrs = {"label": "Signal", "unit": "volts"}

    figure = HeatMap({}, dataset, ["gate", "bias"], ["voltage"]).plot().to_dict()

    assert axis_definition_from_figure(figure, "z") == {
        "label": "Signal",
        "unit": "V",
    }
    assert figure["layout"]["coloraxis"]["colorbar"]["title"]["text"] == ""
    colorbar_title = next(
        annotation
        for annotation in figure["layout"]["annotations"]
        if annotation["name"] == "qimchi-colorbar-title"
    )
    assert colorbar_title["text"] == (r"$\mathrm{Signal}\;\left(\mathrm{V}\right)$")
    assert colorbar_title["textangle"] == 0
    assert colorbar_title["font"]["size"] == units.COLORBAR_TITLE_FONT_SIZE
    assert figure["layout"]["coloraxis"]["colorbar"]["exponentformat"] == "power"
    # SI-suffixed labels keep a live colorbar from re-flowing the plot.
    assert figure["layout"]["coloraxis"]["colorbar"]["tickformat"] == "~s"
    assert figure["layout"]["coloraxis"]["colorbar"]["showexponent"] == "last"
    assert figure["layout"]["coloraxis"]["colorbar"]["title"]["side"] == "top"
    assert figure["layout"]["coloraxis"]["colorbar"]["x"] == 1.02
    assert figure["layout"]["coloraxis"]["colorbar"]["thickness"] == 20
    # The gutter is measured from the title so it is never clipped.
    assert figure["layout"]["margin"]["r"] == units.colorbar_gutter_px(
        colorbar_title["text"]
    )
    assert figure["layout"]["margin"]["r"] >= units.COLORBAR_GUTTER_MIN_PX


def test_inverse_units_carry_an_engineering_prefix():
    """A per-volt axis at 10^3 reads "per mV" -- the prefix inverts."""
    definition = units._axis_unit_layout_definition({"label": "dz/dx", "unit": "1/V"})
    titles = definition["engineering_titles"]

    assert titles["3"] != titles["0"]
    assert r"\frac{1}{\mathrm{mV}}" in titles["3"]
    assert r"\frac{1}{\mathrm{kV}}" in titles["-3"]


def test_squared_unit_scales_match_the_value_exponent():
    """mV² is 10^-6 V², so its scale exponent is -6 rather than -3.

    Keyed under -3, the frontend would divide ticks by 10^-3 under a title
    that means 10^-6.

    """
    definition = units._axis_unit_layout_definition({"label": "P", "unit": "V^2"})

    assert all(int(key) % 6 == 0 for key in definition["engineering_units_text"])
    assert definition["engineering_units_text"]["-6"] == "mV²"
    assert "-3" not in definition["engineering_units_text"]


def test_units_that_cannot_carry_a_prefix_offer_no_engineering_scales():
    """A prefix cannot go on 1/V² without changing what it means."""
    definition = units._axis_unit_layout_definition({"label": "P", "unit": "1/V^2"})

    assert list(definition["engineering_titles"]) == ["0"]


def test_values_in_squared_units_keep_their_prefix():
    assert units.format_quantity(0.0021, "m^2") == "2100 mm²"
    assert units.format_quantity(2.1e-6, "m^2") == "2.1 mm²"
    assert units.format_quantity(4e-6, "A^2") == "4 mA²"
    assert units.render_unit("mm^2") == "mm²"
    assert units.render_unit("kV^2") == "kV²"


def test_rate_unit_is_not_rewritten_as_frequency_times_unit():
    assert units.render_unit("V/s") == "V/s"
    assert units.format_quantity(0.002, "V/s") == "2 mV/s"
    assert units.render_unit("1/s") == "Hz"


def test_hover_titles_are_plain_text():
    """Plotly renders hover text as HTML, so TeX would show as its source."""
    assert units.plain_axis_title({"label": "Voltage 1", "unit": "V"}) == (
        "Voltage 1 (V)"
    )
    assert units.plain_axis_title({"label": "Ratio", "unit": ""}) == "Ratio"


def test_figure_hover_templates_avoid_latex():
    dataset = xr.Dataset(
        {"voltage": (("gate", "bias"), np.arange(9.0).reshape(3, 3))},
        coords={"gate": [0.0, 1.0, 2.0], "bias": [0.0, 1.0, 2.0]},
    )
    dataset["gate"].attrs = {"label": "Voltage 1", "unit": "V"}
    dataset["bias"].attrs = {"label": "Voltage 2", "unit": "V"}
    dataset["voltage"].attrs = {"label": "Voltmeter", "unit": "V"}

    heatmap = HeatMap({}, dataset, ["gate", "bias"], ["voltage"]).plot().to_dict()
    template = heatmap["data"][0]["hovertemplate"]
    assert "$" not in template
    assert r"\mathrm" not in template
    assert template.startswith("Voltage 2: %{x:.3~s}V")

    line = Line({}, dataset.isel(bias=0), ["gate"], ["voltage"]).plot().to_dict()
    line_template = line["data"][0]["hovertemplate"]
    assert "$" not in line_template
    assert line_template.startswith("Voltage 1: %{x:.3~s}V")


def test_colorbar_gutter_grows_with_the_title_then_shrinks_the_type():
    """A long title must not be clipped, nor eat the plot without limit."""
    plain = r"$\mathrm{Voltmeter}\;\left(\mathrm{V}\right)$"
    everything = (
        r"$\frac{\mathrm{d}z}{\mathrm{d}x}"
        r"\;\left[\times \frac{2e^{2}}{h}\;(2G_{0})\right]"
        r"\;\left(\frac{1}{\mu\mathrm{A}}\right)$"
    )

    # A bare label needs no more than the minimum gutter.
    assert units.colorbar_gutter_px(r"$\mathrm{Z}$") == units.COLORBAR_GUTTER_MIN_PX
    # "Voltmeter (V)" overflowed the old fixed gutter; it now gets its own.
    assert units.colorbar_gutter_px(plain) > units.COLORBAR_GUTTER_MIN_PX
    assert units.colorbar_title_font_size(plain) == units.COLORBAR_TITLE_FONT_SIZE

    # Past the cap the type steps down instead of the plot shrinking further.
    assert units.colorbar_gutter_px(everything) <= units.COLORBAR_GUTTER_MAX_PX
    assert units.colorbar_title_font_size(everything) < units.COLORBAR_TITLE_FONT_SIZE
    assert (
        units.colorbar_title_font_size(everything) >= units.COLORBAR_TITLE_MIN_FONT_SIZE
    )


def test_filtering_a_heatmap_widens_its_gutter():
    dataset = xr.Dataset(
        {"voltage": (("gate", "bias"), np.arange(9.0).reshape(3, 3))},
        coords={"gate": [0.0, 1.0, 2.0], "bias": [0.0, 1.0, 2.0]},
    )
    dataset["gate"].attrs = {"label": "Voltage 1", "unit": "V"}
    dataset["bias"].attrs = {"label": "Voltage 2", "unit": "V"}
    dataset["voltage"].attrs = {"label": "Voltmeter", "unit": "V"}
    figure = HeatMap({}, dataset, ["gate", "bias"], ["voltage"]).plot()
    before = figure.layout.margin.r

    units.set_figure_colorbar_title(
        figure,
        r"$\frac{\mathrm{d}z}{\mathrm{d}x}"
        r"\;\left[\times \frac{2e^{2}}{h}\;(2G_{0})\right]"
        r"\;\left(\mathrm{S}\right)$",
    )

    assert figure.layout.margin.r > before


def test_unit_metadata_carries_plain_text_for_non_tex_labels():
    current = units.unit_layout_meta(z={"label": "I", "unit": "A"})["qimchi_units"]["z"]
    assert current["unit_text"] == "A"
    assert current["engineering_units_text"]["-12"] == "pA"

    inverse = units.unit_layout_meta(z={"label": "g", "unit": "1/V"})["qimchi_units"][
        "z"
    ]
    assert inverse["engineering_units_text"]["3"] == "1/mV"

    opaque = units.unit_layout_meta(z={"label": "S21", "unit": "dB"})["qimchi_units"][
        "z"
    ]
    assert opaque["unit_text"] == "dB"
    assert opaque["engineering_units_text"] == {}


def test_hover_entries_carry_the_unit_on_the_value():
    assert units.hover_entry({"label": "Voltage 1", "unit": "V"}, "x") == (
        "Voltage 1: %{x:.3~s}V"
    )
    assert units.hover_entry({"label": "Ratio", "unit": ""}, "y") == (
        "Ratio: %{y:.3~s}"
    )


def test_small_values_without_an_si_unit_hover_with_a_prefix():
    # Two decimals showed a 200 pA reading with no unit as "0".
    data = xr.Dataset(
        {"signal": ("gate", np.linspace(2e-13, 2e-10, 5))},
        coords={"gate": np.linspace(0.3, 0.9, 5)},
    )
    data["gate"].attrs["units"] = "I"

    assert Line({}, data, ["gate"], ["signal"]).plot().data[0].hovertemplate == (
        "gate (I): %{x:.3~s}<br>signal: %{y:.3~s}<extra></extra>"
    )


def test_hover_shows_the_digits_a_narrow_sweep_changes_in():
    # Three significant digits read 3.555 GHz and 3.556 GHz both as 3.56 GHz.
    data = xr.Dataset(
        {"S21": ("freq", np.linspace(0.1, 0.9, 101))},
        coords={"freq": np.linspace(3.555e9, 3.556e9, 101)},
    )
    data["freq"].attrs["units"] = "Hz"

    template = Line({}, data, ["freq"], ["S21"]).plot().data[0].hovertemplate

    assert template == "freq: %{x:.6~s}Hz<br>S21: %{y:.3~s}<extra></extra>"


def test_hover_digits_follow_the_typical_step():
    rng = np.random.default_rng(0)

    assert units.hover_digits(np.linspace(0, 1, 101)) == 3
    assert units.hover_digits(np.linspace(3.555e9, 3.556e9, 1001)) == 7
    assert units.hover_digits(np.arange(1580.0)) == 4
    assert units.hover_digits(1e-10 + 1e-12 * rng.standard_normal(200)) == 4
    assert units.hover_digits(np.full(10, 2.0)) == 3
    assert units.hover_digits(["a", "b"]) == 3


def test_hover_digits_of_missing_values_warn_about_nothing():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert units.hover_digits(np.full(10, np.nan)) == 3


def test_latex_text_escapes_what_mathjax_would_read_as_math():
    # Elicit names its coordinates like this; a bare ^ is a double exponent.
    assert units.latex_text("R^SPCHSH^time") == r"R{\hat{}}SPCHSH{\hat{}}time"
    assert units.latex_text("a~b $5") == r"a{\sim}b \$5"
    assert units.latex_text("a\\b") == r"a\backslash{}b"


def test_a_prefixed_unit_keeps_the_plain_hover_form():
    assert units.hover_entry({"label": "Bias", "unit": "mV"}, "z") == (
        "Bias (mV): %{z:.3~s}"
    )


def test_hover_does_not_prefix_units_that_cannot_take_a_prefix():
    # A prefix on V²/Hz would read as (aV)²/Hz, so the unit moves into the label.
    assert units.hover_entry({"label": "intensity", "unit": "V^2/Hz"}, "y") == (
        "intensity (V²/Hz): %{y:.3~s}"
    )
    assert (
        units.hover_entry({"label": "current", "unit": "A"}, "y")
        == "current: %{y:.3~s}A"
    )


def test_hertz_is_preserved_as_written():
    assert units.render_unit("V^2/Hz") == "V²/Hz"
    assert units.render_unit("kHz") == "kHz"
    # 1/s from unit algebra, such as an FFT of a time axis, still reads as Hz.
    assert units.render_unit(units.inverse_unit("s")) == "Hz"
    assert units.render_unit(units.inverse_unit("Hz")) == "1/Hz"
