"""Behavioral tests for plot filters and transform orchestration."""

from __future__ import annotations

import base64
import re

import numpy as np
import pytest
import xarray as xr
from fastapi import HTTPException
from numpy.polynomial import Polynomial

from api import figures, filters, plots, units
from api.models import TransformPlotRequest


@pytest.fixture
def line_figure():
    return {
        "data": [{"type": "scatter", "x": [0, 1, 2, 3, 4], "y": [1, 2, 4, 8, 16]}],
        "layout": {
            "title": {"text": "Device Wafer Sample Run"},
            "xaxis": {"title": {"text": "Gate (V)"}},
            "yaxis": {"title": {"text": "Current (A)"}},
        },
    }


@pytest.fixture
def heat_figure():
    return {
        "data": [
            {
                "type": "heatmap",
                "x": [0, 1, 2],
                "y": [0, 1, 2],
                "z": [[1.0, 2.0, 3.0], [2.0, 4.0, 6.0], [3.0, 6.0, 9.0]],
                "coloraxis": "coloraxis",
            }
        ],
        "layout": {
            "title": "Heat Map",
            "xaxis": {"title": {"text": "X"}},
            "yaxis": {"title": {"text": "Y"}},
            "coloraxis": {"colorbar": {"title": {"text": "Z"}}},
        },
    }


def _axis(figure, name):
    return filters._extract_axis_data(figure["data"][0], name)


def test_savgol_defaults_to_x_axis():
    assert filters.DEFAULT_SAVGOL_OPTS["axis"] == 0


def test_number_option_and_polynomial_helpers():
    assert filters._format_number(0.0001) == "1.000e-04"
    assert filters._format_number(12.3456, 2) == "12.35"
    assert filters._safe_init(None, "x", 3) == 3
    assert filters._safe_init({"x": 4}, "x", 3) == 4
    polynomial = Polynomial([1, -2e-3, 3.7e-10])
    scientific = filters._pprint_poly(polynomial, "scientific")
    engineering = filters._pprint_poly(polynomial, "engineering")
    assert scientific == r"$3.7\times 10^{-10}\,x^{2} - 2\times 10^{-3}\,x + 1$"
    assert engineering == r"$370\times 10^{-12}\,x^{2} - 2\times 10^{-3}\,x + 1$"


def test_extract_axis_data_supports_all_frontend_encodings():
    raw = np.array([1.0, 2.0], dtype=np.float64)
    encoded = {"dtype": "f8", "bdata": base64.b64encode(raw.tobytes()).decode()}

    assert np.array_equal(filters._extract_axis_data({"x": [1, 2]}, "x"), [1, 2])
    assert np.array_equal(
        filters._extract_axis_data(
            {"x": {"_inputArray": {"1": 20, "0": 10, "length": 2}}}, "x"
        ),
        [10, 20],
    )
    assert np.array_equal(filters._extract_axis_data({"x": encoded}, "x"), raw)
    assert np.array_equal(
        filters._extract_axis_data({"x": np.array([encoded], dtype=object)}, "x"),
        raw,
    )
    with pytest.raises(ValueError, match="No x-axis"):
        filters._extract_axis_data({}, "x")
    with pytest.raises(ValueError, match="unsupported format"):
        filters._extract_axis_data({"x": "bad"}, "x")


@pytest.mark.parametrize(
    ("name", "options"),
    [
        ("diff", {}),
        ("savgol", {"window": 3, "polyorder": 1}),
        ("sma", {"window": 2}),
        ("normalize", {"axis": "y"}),
        ("log_scale", {}),
        ("polyfit", {"deg": 2, "window": [0, 4]}),
        ("transform", {"operation": "multiply", "factor": 2}),
        ("bg_corr_constant", {"points": [{"x": 0, "y": 1}]}),
        (
            "bg_corr_linear",
            {"points": [{"x": 0, "y": 1}, {"x": 4, "y": 5}]},
        ),
    ],
)
def test_one_dimensional_filters_produce_plot_data(line_figure, name, options):
    result, warnings = filters.apply_filters(
        [name], {name: options}, line_figure, fig_num_axes=1
    )

    assert result["data"]
    assert isinstance(warnings, list)
    if name == "polyfit":
        assert len(result["data"]) == 2
    else:
        assert len(_axis(result, "y")) == 5


@pytest.mark.parametrize(
    ("name", "options"),
    [
        ("flip", {}),
        ("diff_x", {}),
        ("diff_y", {}),
        ("savgol", {"window": 3, "polyorder": 1, "axis": 2}),
        ("normalize", {"axis": "z"}),
        ("normalize", {"axis": "x"}),
        ("normalize", {"axis": "y"}),
        ("gamma_corr", {"gamma": 2, "gain": 1}),
        ("log_corr", {"gain": 1, "inv": False}),
        ("sig_corr", {"cutoff": 0.5, "gain": 5}),
        ("rescale_intensity", {}),
        ("log_scale", {}),
        ("rotate", {"angle": 90}),
        ("transform", {"operation": "multiply", "factor": 2}),
        ("bg_corr_constant", {"points": [{"z": 1}]}),
        ("bg_corr_row_mean", {"points": [{"row_idx": 0}]}),
        ("bg_corr_col_mean", {"points": [{"col_idx": 0}]}),
        (
            "bg_corr_plane",
            {
                "points": [
                    {"x": 0, "y": 0, "z": 0},
                    {"x": 1, "y": 0, "z": 1},
                    {"x": 0, "y": 1, "z": 1},
                ]
            },
        ),
    ],
)
def test_two_dimensional_filters_produce_heatmap_data(heat_figure, name, options):
    result, warnings = filters.apply_filters(
        [name], {name: options}, heat_figure, fig_num_axes=2
    )

    assert _axis(result, "z").size > 0
    assert isinstance(warnings, list)


def test_smoothing_interpolates_non_finite_values(line_figure):
    line_figure["data"][0]["y"] = [1, np.nan, np.inf, 4, 5]

    result, warnings = filters.apply_filters(
        ["savgol"],
        {"savgol": {"window": 3, "polyorder": 1}},
        line_figure,
        1,
    )

    assert np.isfinite(_axis(result, "y")).all()
    assert warnings == ["Interpolated missing data for Smoothing"]


def test_differentiation_infers_derived_units(line_figure):
    result, _warnings = filters.apply_filters(["diff"], {"diff": {}}, line_figure, 1)

    assert result["layout"]["yaxis"]["title"]["text"] == (
        r"$\frac{\mathrm{d}\,\mathrm{Current}}"
        r"{\mathrm{d}\,\mathrm{Gate}}\;\left(\mathrm{S}\right)$"
    )
    assert result["layout"]["meta"]["qimchi_units"]["y"]["label"] == "dCurrent/dGate"
    assert result["layout"]["meta"]["qimchi_units"]["y"]["unit"] == "S"
    assert result["layout"]["meta"]["qimchi_units"]["y"]["engineering_titles"][
        "-9"
    ] == (
        r"$\frac{\mathrm{d}\,\mathrm{Current}}"
        r"{\mathrm{d}\,\mathrm{Gate}}\;\left(\mathrm{nS}\right)$"
    )

    reverse = {
        **line_figure,
        "layout": {
            **line_figure["layout"],
            "xaxis": {"title": {"text": "Current (A)"}},
            "yaxis": {"title": {"text": "Voltage (V)"}},
        },
    }
    result, _warnings = filters.apply_filters(["diff"], {"diff": {}}, reverse, 1)
    assert result["layout"]["meta"]["qimchi_units"]["y"]["unit"] == "Ω"


def test_heatmap_differentiation_keeps_a_compact_colorbar_title(heat_figure):
    result, _warnings = filters.apply_filters(
        ["diff_x"], {"diff_x": {}}, heat_figure, 2
    )

    coloraxis = result["layout"]["coloraxis"]
    assert coloraxis["colorbar"]["title"]["text"] == ""
    title = next(
        annotation
        for annotation in result["layout"]["annotations"]
        if annotation["name"] == "qimchi-colorbar-title"
    )
    assert title["text"] == (r"$\frac{\mathrm{d}z}{\mathrm{d}y}$")
    assert coloraxis["cmin"] <= coloraxis["cmax"]


@pytest.mark.parametrize("name", ["diff_x", "diff_y"])
def test_heatmap_differentiation_waits_for_a_second_line(heat_figure, name, caplog):
    heat_figure["data"][0].update(y=[0], z=[[1.0, 2.0, 3.0]])
    if name == "diff_y":
        heat_figure["data"][0].update(x=[0], y=[0, 1, 2], z=[[1.0], [2.0], [3.0]])

    with caplog.at_level("ERROR", logger="qimchi"):
        result, warnings = filters.apply_filters([name], {name: {}}, heat_figure, 2)

    assert not caplog.records
    assert len(warnings) == 1 and "at least two points" in warnings[0]
    assert np.array_equal(_axis(result, "z").ravel(), _axis(heat_figure, "z").ravel())


def test_line_differentiation_waits_for_a_second_point(line_figure):
    line_figure["data"][0].update(x=[0], y=[1])

    result, warnings = filters.apply_filters(["diff"], {"diff": {}}, line_figure, 1)

    assert "at least two points" in warnings[0]
    assert list(_axis(result, "y")) == [1]


def test_line_differentiation_along_a_constant_axis_is_refused(line_figure):
    line_figure["data"][0].update(x=[0, 0, 0, 0, 0])
    line_figure["layout"]["xaxis"]["title"]["text"] = "R^SPCHSH^pulse_time"

    result, warnings = filters.apply_filters(["diff"], {"diff": {}}, line_figure, 1)

    assert "same value at every point" in warnings[0]
    assert list(_axis(result, "y")) == [1, 2, 4, 8, 16]


@pytest.mark.parametrize("name, axis", [("diff_x", "y"), ("diff_y", "x")])
def test_heatmap_differentiation_along_a_constant_axis_is_refused(
    heat_figure, name, axis
):
    flat = _axis(heat_figure, axis)
    heat_figure["data"][0][axis] = [float(flat[0])] * len(flat)

    result, warnings = filters.apply_filters([name], {name: {}}, heat_figure, 2)

    assert "same value at every point" in warnings[0]
    assert np.array_equal(_axis(result, "z").ravel(), _axis(heat_figure, "z").ravel())


def test_derivative_title_escapes_carets(line_figure):
    line_figure["layout"]["xaxis"]["title"]["text"] = "R^SPCHSH^pulse_time"

    result, _warnings = filters.apply_filters(["diff"], {"diff": {}}, line_figure, 1)

    title = result["layout"]["yaxis"]["title"]["text"]
    assert r"R{\hat{}}SPCHSH{\hat{}}pulse\_time" in title
    assert "^" not in title.replace(r"\hat{}", "")


def test_differentiation_keeps_fraction_when_engineering_prefix_changes(line_figure):
    line_figure["layout"]["xaxis"]["title"]["text"] = "Plunger Gate 2 (V)"
    line_figure["layout"]["yaxis"]["title"]["text"] = "Top Gate Leakage (A)"

    result, _warnings = filters.apply_filters(["diff"], {"diff": {}}, line_figure, 1)

    titles = result["layout"]["meta"]["qimchi_units"]["y"]["engineering_titles"]
    assert titles["-9"] == (
        r"$\frac{\mathrm{d}\,\mathrm{Top\ Gate\ Leakage}}"
        r"{\mathrm{d}\,\mathrm{Plunger\ Gate\ 2}}"
        r"\;\left(\mathrm{nS}\right)$"
    )


def test_scale_preserves_latex_derivative_axis_title(line_figure):
    result, _warnings = filters.apply_filters(
        ["diff", "transform"],
        {"diff": {}, "transform": {"operation": "g0"}},
        line_figure,
        1,
    )

    title = result["layout"]["yaxis"]["title"]["text"]
    assert title.startswith(
        r"$\frac{\mathrm{d}\,\mathrm{Current}}{\mathrm{d}\,\mathrm{Gate}}"
    )
    # dI/dV is a conductance, so dividing it by G0 leaves a bare quantum count.
    assert r"\left[\times \frac{e^{2}}{h}\;(G_{0})\right]" in title
    assert r"\left(" not in title
    definition = result["layout"]["meta"]["qimchi_units"]["y"]
    assert definition["title_template"]["kind"] == "derivative"
    assert all(r"\frac" in value for value in definition["engineering_titles"].values())


def test_scale_preserves_compact_latex_heatmap_derivative_title(heat_figure):
    result, _warnings = filters.apply_filters(
        ["diff_x", "transform"],
        {"diff_x": {}, "transform": {"operation": "g0"}},
        heat_figure,
        2,
    )

    title = next(
        annotation["text"]
        for annotation in result["layout"]["annotations"]
        if annotation["name"] == "qimchi-colorbar-title"
    )
    assert title.startswith(r"$\frac{\mathrm{d}z}{\mathrm{d}y}")
    assert r"\left[\times \frac{e^{2}}{h}\;(G_{0})\right]" in title
    definition = result["layout"]["meta"]["qimchi_units"]["z"]
    assert definition["title_template"]["compact"] is True
    assert all(r"\frac" in value for value in definition["engineering_titles"].values())


def test_user_transform_infers_or_overrides_result_unit(line_figure):
    multiplied, _warnings = filters.apply_filters(
        ["transform"],
        {
            "transform": {
                "operation": "multiply",
                "factor": 2,
                "factor_unit": "V",
                "result_label": "Power",
            }
        },
        line_figure,
        1,
    )
    assert np.array_equal(_axis(multiplied, "y"), [2, 4, 8, 16, 32])
    assert multiplied["layout"]["yaxis"]["title"]["text"] == (
        r"$\mathrm{Power}\;\left(\mathrm{W}\right)$"
    )

    inverted, _warnings = filters.apply_filters(
        ["transform"],
        {"transform": {"operation": "inverse"}},
        line_figure,
        1,
    )
    assert np.allclose(_axis(inverted, "y"), [1, 0.5, 0.25, 0.125, 0.0625])
    assert inverted["layout"]["yaxis"]["title"]["text"] == (
        r"$\mathrm{1/Current}\;\left(\frac{1}{\mathrm{A}}\right)$"
    )


@pytest.fixture
def conductance_figure():
    return {
        "data": [{"type": "scatter", "x": [0, 1, 2, 3, 4], "y": [1, 2, 4, 8, 16]}],
        "layout": {
            "xaxis": {"title": {"text": "Gate (V)"}},
            "yaxis": {"title": {"text": "Conductance (S)"}},
        },
    }


@pytest.mark.parametrize(
    ("operation", "expression"),
    [
        ("g0", "e^2 / h (G_0)"),
        ("2g0", "2e^2 / h (2G_0)"),
    ],
)
def test_conductance_scaled_by_a_quantum_constant_is_dimensionless(
    conductance_figure, operation, expression
):
    """A conductance over G0 counts quanta, so it divides and loses its unit."""
    result, _warnings = filters.apply_filters(
        ["transform"],
        {"transform": {"operation": operation}},
        conductance_figure,
        1,
    )

    factor = float(filters.SCALE_QUANTITIES[operation]["value"])
    assert np.allclose(_axis(result, "y"), np.array([1, 2, 4, 8, 16]) / factor)
    definition = result["layout"]["meta"]["qimchi_units"]["y"]
    assert definition["unit"] == ""
    assert definition["label"].endswith(f"[x {expression}]")


def test_resistance_scaled_by_the_resistance_quantum_is_dimensionless():
    figure = {
        "data": [{"type": "scatter", "x": [0], "y": [1]}],
        "layout": {
            "xaxis": {"title": {"text": "Gate (V)"}},
            "yaxis": {"title": {"text": "Resistance (kΩ)"}},
        },
    }

    result, _warnings = filters.apply_filters(
        ["transform"],
        {"transform": {"operation": "r0"}},
        figure,
        1,
    )

    # 1 kΩ, so the prefix folds into the value before R0 divides it out.
    assert np.allclose(
        _axis(result, "y"),
        [1000.0 / float(filters.SCALE_QUANTITIES["r0"]["value"])],
    )
    definition = result["layout"]["meta"]["qimchi_units"]["y"]
    assert definition["unit"] == ""
    assert result["layout"]["yaxis"]["title"]["text"] == (
        r"$\mathrm{Resistance}\;\left[\times \frac{h}{e^{2}}\;(R_{0})\right]$"
    )


def test_scale_reads_a_legacy_multiplied_quantity_label(line_figure):
    """Plots saved before 0.7.0 recorded the suffix as "[x ...]"."""
    line_figure["layout"]["yaxis"]["title"]["text"] = (
        "Conductance [x e^2 / h (G_0)] (S)"
    )

    result, _warnings = filters.apply_filters(
        ["transform"],
        {"transform": {"operation": "multiply", "factor": 2.0}},
        line_figure,
        1,
    )

    assert result["layout"]["yaxis"]["title"]["text"] == (
        r"$\mathrm{Conductance}\;\left[\times \frac{e^{2}}{h}\;(G_{0})\right]"
        r"\;\left(\mathrm{S}\right)$"
    )


def test_polynomial_fit_renders_compact_descending_terms():
    figure = {
        "data": [
            {
                "type": "scatter",
                "x": [0.0, 1.0, 2.0, 3.0],
                "y": [1e-3, 3.003e-3, 7.006e-3, 13.009e-3],
            }
        ],
        "layout": {
            "xaxis": {"title": {"text": "Voltage (V)"}},
            "yaxis": {"title": {"text": "Current (A)"}},
        },
    }
    result, _warnings = filters.apply_filters(
        ["polyfit"], {"polyfit": {"deg": 2, "window": [0, 3]}}, figure, 1
    )
    equation = result["layout"]["annotations"][0]["text"]

    assert equation.startswith("$") and equation.endswith("$")
    assert result["layout"]["showlegend"] is False
    assert result["layout"]["annotations"][0]["name"] == (
        filters.POLYFIT_ANNOTATION_NAME
    )
    fit_meta = result["layout"]["meta"][filters.POLYFIT_META_KEY]
    assert equation == fit_meta["engineering"]
    assert "scientific" not in fit_meta
    assert all(
        int(exponent) % 3 == 0
        for exponent in re.findall(r"10\^{(-?\d+)}", fit_meta["engineering"])
    )
    assert equation.index("^{2}") < equation.rindex(r"\,x")
    assert "Voltage" not in equation
    assert "Current" not in equation
    assert r"\mathrm" not in equation
    assert "=" not in equation


def test_polynomial_fit_defaults_to_degree_two(line_figure):
    result, _warnings = filters.apply_filters(
        ["polyfit"], {"polyfit": {}}, line_figure, 1
    )
    assert result["data"][1]["name"] == "Fit (deg=2)"


def test_polynomial_fit_preserves_latex_title_from_prior_derivative(line_figure):
    result, _warnings = filters.apply_filters(
        ["diff", "polyfit"],
        {"diff": {}, "polyfit": {"deg": 2, "window": [0, 4]}},
        line_figure,
        1,
    )
    assert result["layout"]["yaxis"]["title"]["text"] == (
        r"$\frac{\mathrm{d}\,\mathrm{Current}}"
        r"{\mathrm{d}\,\mathrm{Gate}}"
        r"\;\left(\mathrm{S}\right)$"
    )
    assert result["layout"]["meta"]["qimchi_units"]["y"]["engineering_titles"][
        "-9"
    ] == (
        r"$\frac{\mathrm{d}\,\mathrm{Current}}"
        r"{\mathrm{d}\,\mathrm{Gate}}"
        r"\;\left(\mathrm{nS}\right)$"
    )


@pytest.mark.parametrize(
    ("filter_name", "options"),
    [
        ("savgol", {"window": 3, "polyorder": 1}),
        ("sma", {"window": 2}),
        ("log_scale", {}),
        ("bg_corr_constant", {"points": [{"x": 0, "y": 1}]}),
    ],
)
def test_data_filters_preserve_latex_title_from_prior_derivative(
    line_figure, filter_name, options
):
    result, _warnings = filters.apply_filters(
        ["diff", filter_name],
        {"diff": {}, filter_name: options},
        line_figure,
        1,
    )

    expected = (
        r"$\frac{\mathrm{d}\,\mathrm{Current}}"
        r"{\mathrm{d}\,\mathrm{Gate}}"
        r"\;\left(\mathrm{S}\right)$"
    )
    assert result["layout"]["yaxis"]["title"]["text"] == expected
    assert (
        result["layout"]["meta"]["qimchi_units"]["y"]["title_template"]["kind"]
        == "derivative"
    )


@pytest.mark.parametrize(
    ("filter_name", "options"),
    [
        ("flip", {}),
        ("bg_corr_constant", {"points": [{"z": 1}]}),
    ],
)
def test_heatmap_data_filters_preserve_compact_derivative_title(
    heat_figure, filter_name, options
):
    result, _warnings = filters.apply_filters(
        ["diff_x", filter_name],
        {"diff_x": {}, filter_name: options},
        heat_figure,
        2,
    )

    title = next(
        annotation["text"]
        for annotation in result["layout"]["annotations"]
        if annotation["name"] == "qimchi-colorbar-title"
    )
    assert title == r"$\frac{\mathrm{d}z}{\mathrm{d}y}$"
    assert (
        result["layout"]["meta"]["qimchi_units"]["z"]["title_template"]["compact"]
        is True
    )


def _colorbar_title(figure):
    return next(
        annotation["text"]
        for annotation in figure["layout"]["annotations"]
        if annotation["name"] == "qimchi-colorbar-title"
    )


@pytest.mark.parametrize(
    ("method", "note"), [("max", "normalized"), ("zscore", "z-score")]
)
def test_normalize_titles_its_unitless_result(line_figure, method, note):
    result, _warnings = filters.apply_filters(
        ["normalize"], {"normalize": {"method": method}}, line_figure, 1
    )

    assert result["layout"]["yaxis"]["title"]["text"] == f"Current, {note}"


def test_normalize_keeps_a_derivative_title_without_its_unit(line_figure):
    result, _warnings = filters.apply_filters(
        ["diff", "normalize"],
        {"diff": {}, "normalize": {"method": "zscore"}},
        line_figure,
        1,
    )

    assert result["layout"]["yaxis"]["title"]["text"] == (
        r"$\frac{\mathrm{d}\,\mathrm{Current}}"
        r"{\mathrm{d}\,\mathrm{Gate}},\ \text{z-score}$"
    )
    assert (
        result["layout"]["meta"]["qimchi_units"]["y"]["title_template"]["kind"]
        == "derivative"
    )


def test_normalize_keeps_a_compact_derivative_title(heat_figure):
    result, _warnings = filters.apply_filters(
        ["diff_x", "normalize"],
        {"diff_x": {}, "normalize": {"axis": "z"}},
        heat_figure,
        2,
    )

    assert (
        _colorbar_title(result)
        == r"$\frac{\mathrm{d}z}{\mathrm{d}y},\ \text{normalized}$"
    )


def test_line_z_score_has_zero_mean_and_unit_spread(line_figure):
    result, _warnings = filters.apply_filters(
        ["normalize"], {"normalize": {"method": "zscore"}}, line_figure, 1
    )

    y = _axis(result, "y")
    np.testing.assert_allclose([y.mean(), y.std()], [0, 1], atol=1e-12)


@pytest.mark.parametrize(("axis", "over"), [("z", None), ("x", 0), ("y", 1)])
def test_heatmap_z_score_by_map_column_or_row(heat_figure, axis, over):
    result, _warnings = filters.apply_filters(
        ["normalize"],
        {"normalize": {"method": "zscore", "axis": axis}},
        heat_figure,
        2,
    )

    z = _axis(result, "z").reshape(3, 3)
    np.testing.assert_allclose(z.mean(axis=over), 0, atol=1e-12)
    np.testing.assert_allclose(z.std(axis=over), 1, atol=1e-12)
    assert _colorbar_title(result) == "Z, z-score"


def test_z_score_of_a_constant_row_is_empty_not_an_error(heat_figure):
    heat_figure["data"][0]["z"][0] = [5.0, 5.0, 5.0]
    result, warnings = filters.apply_filters(
        ["normalize"],
        {"normalize": {"method": "zscore", "axis": "y"}},
        heat_figure,
        2,
    )

    z = _axis(result, "z").reshape(3, 3)
    assert np.isnan(z[0]).all()
    assert np.isfinite(z[1:]).all()
    assert warnings == []


def test_heatmap_x_derivative_uses_dz_over_dx(heat_figure):
    result, _warnings = filters.apply_filters(
        ["diff_y"], {"diff_y": {}}, heat_figure, 2
    )

    title = next(
        annotation["text"]
        for annotation in result["layout"]["annotations"]
        if annotation["name"] == "qimchi-colorbar-title"
    )
    assert title == r"$\frac{\mathrm{d}z}{\mathrm{d}x}$"


def test_filter_order_noop_and_unknown_filter(line_figure):
    assert filters.apply_filters([], {}, line_figure, 1) is line_figure
    result, _warnings = filters.apply_filters(
        ["diff", "normalize"],
        {"diff": {}, "normalize": {"axis": "y"}},
        line_figure,
        1,
    )
    assert result["layout"]["title"]["text"] == "Device Wafer Sample Run"

    with pytest.raises(ValueError, match="No definition"):
        filters.apply_filters(["unknown"], {"unknown": {}}, line_figure, 1)


def test_measurement_plot_title_shortens_only_qanary_ids():
    common = {
        "Experiment Name": "Single gate sweep",
        "Device Type": "IHPCVD6",
        "Wafer ID": "00602_A3",
        "Sample Name": "device-4",
    }
    qanary = {
        **common,
        "Measurement ID": "1-40d7d11d-cbd9-48f4-9921-1ae6ac3a67fa",
    }
    qcodes_like = {
        **common,
        "Measurement ID": "40d7d11d-cbd9-48f4-9921-1ae6ac3a67fa",
    }

    assert figures.format_measurement_plot_title(qanary, "fallback") == (
        "Single gate sweep: 1-40d7d11d* (IHPCVD6 00602_A3_device-4)"
    )
    assert figures.format_measurement_plot_title(qcodes_like, "fallback") == (
        "Single gate sweep: 40d7d11d-cbd9-48f4-9921-1ae6ac3a67fa "
        "(IHPCVD6 00602_A3_device-4)"
    )
    assert figures.format_measurement_plot_title({}, "fallback") == "fallback"


def test_generate_transform_plot_supports_both_plot_types(
    monkeypatch, line_figure, heat_figure
):
    dataset = type("Dataset", (), {"dims": {"x": 3}})()
    monkeypatch.setattr("api.data_loader.load_dataset_sync", lambda _path: dataset)
    monkeypatch.setattr(
        plots,
        "create_line_plots",
        lambda **_kwargs: [{"plotJson": line_figure}],
    )
    monkeypatch.setattr(
        plots,
        "create_heat_maps",
        lambda **_kwargs: [{"plotJson": heat_figure}],
    )

    line, warnings = filters._generate_plot_json_for_transform(
        fpath="run.nc",
        indeps=["x"],
        deps=["y"],
        plot_type="LinePlot",
        slider={},
        filters_order=["diff"],
        filters_opts={"diff": {}},
        swap_xy=False,
    )
    heat, _ = filters._generate_plot_json_for_transform(
        fpath="run.nc",
        indeps=["x", "y"],
        deps=["z"],
        plot_type="HeatMap",
        slider={},
        filters_order=[],
        filters_opts={},
        swap_xy=True,
    )
    assert line["data"] and warnings == []
    assert heat == heat_figure

    with pytest.raises(HTTPException) as unsupported:
        filters._generate_plot_json_for_transform(
            fpath="run.nc",
            indeps=[],
            deps=[],
            plot_type="Other",
            slider={},
            filters_order=[],
            filters_opts={},
            swap_xy=False,
        )
    assert unsupported.value.status_code == 400


@pytest.mark.asyncio
async def test_transform_endpoint_success_missing_context_and_failure(
    monkeypatch, line_figure
):
    request = TransformPlotRequest(plot_ref="ref", filters_order=[], filters_opts={})
    monkeypatch.setattr(
        plots,
        "get_plot_context",
        lambda _ref: {
            "fpath": "run.nc",
            "indeps": ["x"],
            "deps": ["y"],
            "plotType": "LinePlot",
        },
    )
    monkeypatch.setattr(
        filters,
        "_generate_plot_json_for_transform",
        lambda **_kwargs: (line_figure, ["warning"]),
    )
    response = await filters.transform_plot_endpoint(request)
    assert response.plot_ref == "ref"
    assert response.warnings == ["warning"]

    monkeypatch.setattr(plots, "get_plot_context", lambda _ref: None)
    with pytest.raises(HTTPException) as missing:
        await filters.transform_plot_endpoint(request)
    assert missing.value.status_code == 404

    monkeypatch.setattr(plots, "get_plot_context", lambda _ref: {"broken": True})
    with pytest.raises(HTTPException) as failed:
        await filters.transform_plot_endpoint(request)
    assert failed.value.status_code == 500


@pytest.mark.asyncio
async def test_transform_takes_back_a_released_context_from_the_request(
    monkeypatch, line_figure
):
    from api.models import PlotContext

    plots._PLOT_CONTEXTS.clear()
    seen = {}

    def render(**kwargs):
        seen.update(kwargs)
        return line_figure, []

    monkeypatch.setattr(filters, "_generate_plot_json_for_transform", render)
    request = TransformPlotRequest(
        plot_ref="released",
        context=PlotContext(
            fpath="run.nc", indeps=["x"], deps=["y"], plotType="LinePlot"
        ),
    )

    response = await filters.transform_plot_endpoint(request)

    assert response.plot_ref == "released"
    assert seen["fpath"] == "run.nc" and seen["deps"] == ["y"]
    # Later requests can use the restored server context.
    assert plots.get_plot_context("released")["fpath"] == "run.nc"
    plots._PLOT_CONTEXTS.clear()


@pytest.mark.asyncio
async def test_transform_prefers_the_servers_own_context(monkeypatch, line_figure):
    from api.models import PlotContext

    plots._PLOT_CONTEXTS.clear()
    plots.register_plot_context(
        "known",
        {"fpath": "server.nc", "indeps": ["x"], "deps": ["y"], "plotType": "LinePlot"},
    )
    seen = {}

    def render(**kwargs):
        seen.update(kwargs)
        return line_figure, []

    monkeypatch.setattr(filters, "_generate_plot_json_for_transform", render)
    await filters.transform_plot_endpoint(
        TransformPlotRequest(
            plot_ref="known",
            context=PlotContext(
                fpath="client.nc", indeps=["x"], deps=["y"], plotType="LinePlot"
            ),
        )
    )

    assert seen["fpath"] == "server.nc"
    plots._PLOT_CONTEXTS.clear()


def test_filtered_colorbar_title_is_enlarged(heat_figure):
    """MathJax shrinks a fraction, so a derivative colorbar title sizes up."""
    plain = units.colorbar_title_annotation(
        r"$\mathrm{Signal}\;\left(\mathrm{V}\right)$"
    )
    assert plain["font"]["size"] == units.COLORBAR_TITLE_FONT_SIZE

    result, _warnings = filters.apply_filters(
        ["diff_x"], {"diff_x": {}}, heat_figure, 2
    )
    filtered = next(
        annotation
        for annotation in result["layout"]["annotations"]
        if annotation["name"] == "qimchi-colorbar-title"
    )
    assert filtered["font"]["size"] == units.COLORBAR_TITLE_MATH_FONT_SIZE
    assert units.COLORBAR_TITLE_MATH_FONT_SIZE > units.COLORBAR_TITLE_FONT_SIZE


def test_scaled_colorbar_title_keeps_the_plain_font_size(heat_figure):
    """A fraction inside the scale suffix sits beside a full-sized label."""
    result, _warnings = filters.apply_filters(
        ["transform"],
        {"transform": {"operation": "2g0"}},
        heat_figure,
        2,
    )

    scaled = next(
        annotation
        for annotation in result["layout"]["annotations"]
        if annotation["name"] == "qimchi-colorbar-title"
    )
    assert r"\frac" in scaled["text"]
    assert scaled["font"]["size"] == units.COLORBAR_TITLE_FONT_SIZE


def test_a_transform_slices_at_the_slider_position_before_filtering(monkeypatch):
    """Regenerated transforms must retain the selected slider position."""
    import numpy as np
    import xarray as xr

    # signal(field, x) -- a distinct line per field value.
    dataset = xr.Dataset(
        {"signal": (("field", "x"), np.array([[0.0, 1.0, 2.0], [10.0, 11.0, 12.0]]))},
        coords={"x": [0.0, 1.0, 2.0], "field": [0.0, 1.0]},
        attrs={"path": "/data/run.nc"},
    )
    monkeypatch.setattr("api.data_loader.load_dataset_sync", lambda _path: dataset)

    def y_of(slider):
        plot_json, _ = filters._generate_plot_json_for_transform(
            fpath="run.nc",
            indeps=["x"],
            deps=["signal"],
            plot_type="LinePlot",
            slider=slider,
            filters_order=[],
            filters_opts={},
            swap_xy=False,
        )
        # Plotly encodes the arrays as binary, so decode them the way the
        # filters themselves do.
        return list(filters._extract_axis_data(plot_json["data"][0], "y"))

    assert y_of({"field": {"value": 1.0}}) == [10.0, 11.0, 12.0]
    # No slider means the default slice, which is the lowest coordinate value.
    assert y_of({}) == [0.0, 1.0, 2.0]


def test_polyfit_fits_the_slice_the_slider_selects(monkeypatch):
    """The fitted coefficients follow the slice, not the default one."""
    import numpy as np
    import xarray as xr

    # Two lines with clearly different slopes: 1 at field=0, 5 at field=1.
    x = np.array([0.0, 1.0, 2.0, 3.0])
    dataset = xr.Dataset(
        {"signal": (("field", "x"), np.array([x * 1.0, x * 5.0]))},
        coords={"x": x, "field": [0.0, 1.0]},
        attrs={"path": "/data/run.nc"},
    )
    monkeypatch.setattr("api.data_loader.load_dataset_sync", lambda _path: dataset)

    def fitted_slope(slider):
        plot_json, _ = filters._generate_plot_json_for_transform(
            fpath="run.nc",
            indeps=["x"],
            deps=["signal"],
            plot_type="LinePlot",
            slider=slider,
            filters_order=["polyfit"],
            filters_opts={"polyfit": {"deg": 1}},
            swap_xy=False,
        )
        coefficients = plot_json["layout"]["meta"][filters.POLYFIT_META_KEY][
            "coefficients"
        ]
        return coefficients[1]

    assert fitted_slope({"field": {"value": 1.0}}) == pytest.approx(5.0)
    assert fitted_slope({}) == pytest.approx(1.0)


def test_filters_that_need_a_swept_axis_are_refused_on_a_measured_one():
    figure = {
        "data": [{"x": [0.0, 0.5, 1.0, 0.5], "y": [1.0, 2.0, 3.0, 2.0]}],
        "layout": {
            "meta": {
                "qimchi_axes": {
                    "x": {"variable": "measured_gate", "dependent": True},
                    "y": {"variable": "current", "dependent": True},
                }
            }
        },
    }

    for name, options in (
        ("diff", {}),
        ("savgol", filters.DEFAULT_SAVGOL_OPTS),
        ("sma", {"window": 3}),
        ("polyfit", {"deg": 1}),
    ):
        result, warnings = filters.apply_filters(
            filters_order=[name],
            filters_opts={name: options},
            fig=figure,
            fig_num_axes=1,
        )
        assert result == figure, f"{name} must leave the figure alone"
        assert any("swept x axis" in warning for warning in warnings), name


def test_the_same_filters_still_run_on_a_swept_axis():
    dataset = xr.Dataset(
        {"current": ("gate", np.array([1.0, 2.0, 3.0, 4.0]))},
        coords={"gate": np.array([0.0, 1.0, 2.0, 3.0])},
    )
    figure = figures.Line({}, dataset, ["gate"], ["current"]).plot().to_dict()

    result, warnings = filters.apply_filters(
        filters_order=["diff"], filters_opts={"diff": {}}, fig=figure, fig_num_axes=1
    )

    assert not any("swept x axis" in warning for warning in warnings)
    assert result is not figure, "the derivative should have produced a new figure"


@pytest.mark.parametrize("with_meta", [True, False])
def test_rotated_axis_titles_are_valid_tex(heat_figure, with_meta):
    x = {"label": "Plunger P1", "unit": "mV"}
    y = {"label": "Plunger P2", "unit": "mV"}
    heat_figure["layout"]["xaxis"]["title"]["text"] = units.axis_title(x)
    heat_figure["layout"]["yaxis"]["title"]["text"] = units.axis_title(y)
    if with_meta:
        heat_figure["layout"]["meta"] = units.unit_layout_meta(x=x, y=y)

    result, _warnings = filters.apply_filters(
        ["rotate"], {"rotate": {"angle": 45}}, heat_figure, fig_num_axes=2
    )

    for axis in ("xaxis", "yaxis"):
        title = result["layout"][axis]["title"]["text"]
        assert title.count("$") == 2 and title.startswith("$") and title.endswith("$")
        assert title.count("{") == title.count("}")
        assert r"\mathrm{Plunger\ P1}" in title and r"\mathrm{mV}" in title
    # At 45 degrees, output columns combine x and y equally.
    assert r"+ 0.707\," in result["layout"]["xaxis"]["title"]["text"]
    assert result["layout"]["yaxis"]["title"]["text"].startswith(r"$-0.707\,")


def test_rotation_drops_the_prefixed_titles_of_the_unrotated_axes(heat_figure):
    x = {"label": "Plunger P1", "unit": "mV"}
    y = {"label": "Plunger P2", "unit": "mV"}
    heat_figure["layout"]["meta"] = units.unit_layout_meta(x=x, y=y)
    assert "engineering_titles" in heat_figure["layout"]["meta"]["qimchi_units"]["x"]

    result, _warnings = filters.apply_filters(
        ["rotate"], {"rotate": {"angle": 45}}, heat_figure, fig_num_axes=2
    )

    for axis in ("x", "y"):
        definition = result["layout"]["meta"]["qimchi_units"][axis]
        assert "engineering_titles" not in definition
        assert definition["unit"] == "mV"


def _rotated(z, x, y, angle):
    figure = {
        "data": [{"type": "heatmap", "x": list(x), "y": list(y), "z": z.tolist()}],
        "layout": {
            "xaxis": {"title": {"text": "X"}},
            "yaxis": {"title": {"text": "Y"}},
        },
    }
    result, _warnings = filters.apply_filters(
        ["rotate"], {"rotate": {"angle": angle}}, figure, fig_num_axes=2
    )
    return result


@pytest.mark.parametrize("angle", [30, 45, 100, -20])
def test_a_rotated_heat_map_has_coordinates_for_every_cell(angle):
    x = np.linspace(-0.001, 0.001, 21)
    y = np.linspace(0.0, 2.6, 27)
    result = _rotated(np.ones((27, 21)), x, y, angle)

    rows, columns = _axis(result, "y").size, _axis(result, "x").size
    assert _axis(result, "z").size == rows * columns
    # Rotation preserves the input axis spacing.
    np.testing.assert_allclose(np.diff(_axis(result, "x")), x[1] - x[0])
    np.testing.assert_allclose(np.diff(_axis(result, "y")), y[1] - y[0])


@pytest.mark.parametrize("angle", [30, 45, 100, -20])
@pytest.mark.parametrize("spot", [(4, 5), (20, 14), (13, 10)])
def test_a_rotated_point_can_be_traced_back_to_the_data(angle, spot):
    x = np.linspace(-0.001, 0.001, 21)
    y = np.linspace(0.0, 2.6, 27)
    z = np.zeros((27, 21))
    row, col = spot
    z[row - 1 : row + 2, col - 1 : col + 2] = 1.0
    result = _rotated(z, x, y, angle)

    rotated = np.nan_to_num(_axis(result, "z")).reshape(
        _axis(result, "y").size, _axis(result, "x").size
    )
    hit_rows, hit_cols = np.nonzero(rotated == 1.0)
    u = _axis(result, "x")[hit_cols].mean()
    v = _axis(result, "y")[hit_rows].mean()

    rotation = result["layout"]["meta"]["qimchi_rotation"]
    rotated_index = [
        (v - rotation["rows"]["start"]) / rotation["rows"]["step"],
        (u - rotation["columns"]["start"]) / rotation["columns"]["step"],
    ]
    found_row, found_col = (
        np.array(rotation["matrix"]) @ rotated_index + rotation["offset"]
    )
    assert found_row == pytest.approx(row, abs=0.75)
    assert found_col == pytest.approx(col, abs=0.75)
    assert rotation["x"] == pytest.approx(list(x))
    assert rotation["y"] == pytest.approx(list(y))


def test_heatmap_hover_follows_a_filter_that_changes_z():
    import numpy as np
    import xarray as xr

    from api.figures import HeatMap

    dataset = xr.Dataset(
        {
            "v": (
                ("a", "b"),
                np.arange(9.0).reshape(3, 3),
                {"label": "Ratio", "unit": ""},
            )
        },
        coords={
            "a": ("a", [0.0, 1.0, 2.0], {"label": "Voltage 1", "unit": "V"}),
            "b": ("b", [0.0, 1.0, 2.0], {"label": "Voltage 2", "unit": "V"}),
        },
    )
    figure = HeatMap({}, dataset, ["a", "b"], ["v"]).plot().to_dict()

    result, _warnings = filters.apply_filters(["diff_x"], {"diff_x": {}}, figure, 2)

    assert result["data"][0]["hovertemplate"] == (
        "Voltage 2: %{x:.3~s}V<br>Voltage 1: %{y:.3~s}V<br>"
        "dz/dy: %{z:.3~s} 1/V<extra></extra>"
    )


def _z(figure):
    rows = np.size(_axis(figure, "y"))
    return np.asarray(_axis(figure, "z"), dtype=float).reshape(rows, -1)


def _bias_heat_figure(current_unit: str = "nA"):
    import xarray as xr

    from api.figures import HeatMap

    bias = np.linspace(-1.0, 1.0, 21)
    gate = np.array([0.0, 1.0])
    # First sweep: I = V_b nA. Second sweep: I = 0.
    current = np.vstack([bias, np.zeros_like(bias)])
    dataset = xr.Dataset(
        {"i": (("g", "b"), current, {"label": "Current", "unit": current_unit})},
        coords={
            "g": ("g", gate, {"label": "Gate", "unit": "V"}),
            "b": ("b", bias, {"label": "Bias", "unit": "V"}),
        },
    )
    return HeatMap({}, dataset, ["g", "b"], ["i"]).plot().to_dict()


def test_r_in_correction_moves_the_bias_axis_to_the_sample_voltage():
    figure = _bias_heat_figure()

    result, _warnings = filters.apply_filters(
        ["r_in_correction"],
        {"r_in_correction": {"r_in": 0.5, "r_in_unit": "GΩ", "bias_axis": "x"}},
        figure,
        2,
    )

    # The first sweep has V_S = V_b / 2.
    grid = np.asarray(_axis(result, "x"), dtype=float)
    assert grid[0] == pytest.approx(-1.0)
    assert grid[-1] == pytest.approx(1.0)
    first_row = _z(result)[0]
    inside = np.abs(grid) <= 0.5
    np.testing.assert_allclose(first_row[inside], 2 * grid[inside], atol=1e-9)
    assert np.isnan(first_row[~inside]).all()
    assert result["layout"]["meta"]["qimchi_units"]["x"]["label"] == "Sample bias"
    assert result["data"][0]["hovertemplate"].startswith("Sample bias: ")


def test_r_in_correction_without_a_resistor_changes_nothing():
    figure = _bias_heat_figure()
    z = _z(figure)

    result, _warnings = filters.apply_filters(
        ["r_in_correction"],
        {"r_in_correction": {"r_in": 0, "r_in_unit": "kΩ", "bias_axis": "x"}},
        figure,
        2,
    )

    np.testing.assert_allclose(_z(result), z)


def test_r_in_correction_works_along_y_and_before_other_filters():
    figure = _bias_heat_figure()
    swapped = {
        **figure,
        "data": [
            {
                **figure["data"][0],
                "x": _axis(figure, "y").tolist(),
                "y": _axis(figure, "x").tolist(),
                "z": _z(figure).T.tolist(),
            }
        ],
    }
    units = swapped["layout"]["meta"]["qimchi_units"]
    units["x"], units["y"] = units["y"], units["x"]

    result, _warnings = filters.apply_filters(
        ["r_in_correction", "flip"],
        {
            "r_in_correction": {"r_in": 0.5, "r_in_unit": "GΩ", "bias_axis": "y"},
            "flip": {},
        },
        swapped,
        2,
    )

    grid = np.asarray(_axis(result, "y"), dtype=float)
    first_column = _z(result)[:, 0]
    inside = np.abs(grid) <= 0.5
    np.testing.assert_allclose(first_column[inside], -2 * grid[inside], atol=1e-9)


def test_a_qcodes_plot_is_titled_by_its_run_with_the_database_underneath():
    title = figures.plot_title_layout(
        {
            "guid": "aaaaaaaa-0000-0000-0000-000000000000",
            "run_id": 3,
            "ds_name": "R_vs_T",
            "exp_name": "cooldown",
            "sample_name": "some_sample",
            "qcodes_db_path": "/data/cooldown.db",
            "path": "/data/cooldown.db#run_id=3",
        },
        "fallback",
    )

    assert title["text"] == "3 | R_vs_T"
    # Omit the duplicate experiment name and QCoDeS' default sample name.
    assert title["subtitle"]["text"] == "cooldown.db"
    assert figures.plot_top_margin(title) > figures.plot_top_margin({})


def test_a_file_plot_is_titled_by_its_file_and_folder():
    title = figures.plot_title_layout({"path": "/data/cooldown-1/map.nc"}, "fallback")

    assert title["text"] == "map.nc"
    assert title["subtitle"]["text"] == "cooldown-1"


def test_a_datatree_node_plot_is_titled_by_its_group_and_file():
    title = figures.plot_title_layout(
        {"path": "/data/cooldown-1/pinchoff.nc#dt_path=/LP_Pinchoff"}, "fallback"
    )

    assert title["text"] == "LP_Pinchoff"
    assert title["subtitle"]["text"] == "pinchoff.nc"


def test_a_quantify_plot_is_titled_by_its_name_and_tuid():
    title = figures.plot_title_layout(
        {"tuid": "20260911-120000-123-abcdef", "name": "Rabi", "path": "/q/x.hdf5"},
        "fallback",
    )

    assert (title["text"], title["subtitle"]["text"]) == (
        "Rabi",
        "20260911-120000-123-abcdef",
    )


def test_qanary_titles_are_unchanged_and_unnamed_data_keeps_the_fallback():
    qanary = {
        "Experiment Name": "Gate sweep",
        "Measurement ID": "1-40d7d11d-cbd9-48f4-9921-1ae6ac3a67fa",
        "path": "/data/1-40d7d11d-cbd9-48f4-9921-1ae6ac3a67fa.zarr",
    }

    title = figures.plot_title_layout(qanary, "fallback")
    assert title["text"] == "Gate sweep: 1-40d7d11d*"
    assert "subtitle" not in title
    assert figures.plot_title_layout({}, "signal vs gate")["text"] == "signal vs gate"


def test_figures_carry_the_measurement_start():
    dataset = xr.Dataset(
        {"current": (("bias", "gate"), np.arange(6.0).reshape(2, 3))},
        coords={"bias": [0.0, 1.0], "gate": [0.0, 1.0, 2.0]},
    )
    qanary = {"Timestamp": "2026-08-17T20:25:24+02:00"}
    line = figures.Line(qanary, dataset, ["gate"], ["current"]).plot().to_dict()
    heatmap = figures.HeatMap(qanary, dataset, ["bias", "gate"], ["current"]).plot()

    assert line["layout"]["meta"]["qimchi_measured_at"] == qanary["Timestamp"]
    assert (
        heatmap.to_dict()["layout"]["meta"]["qimchi_measured_at"] == qanary["Timestamp"]
    )
    assert figures.measured_at_meta({"run_timestamp": np.float64(1.7e9)}) == {
        "qimchi_measured_at": 1.7e9
    }
    assert figures.measured_at_meta({"Timestamp": "N/A"}) == {}
    assert (
        "qimchi_measured_at"
        not in (
            figures.Line({}, dataset, ["gate"], ["current"])
            .plot()
            .to_dict()["layout"]["meta"]
        )
    )


def test_measurement_start_reads_qanary_qcodes_elicit_and_quantify():
    qanary = {"Timestamp": "2026-08-17T20:25:24+02:00"}
    assert figures.measurement_start(qanary) == "2026-08-17T20:25:24+02:00"
    assert figures.measurement_start({"run_timestamp": "2026-08-17 20:25:24"}) == (
        "2026-08-17 20:25:24"
    )
    elicit = {"elicit version": "cda75c98", "date": "2026-11-09 16:17:24.829546"}
    assert figures.measurement_start(elicit) == "2026-11-09 16:17:24"
    assert figures.measurement_start({"date": "2026-11-09"}) is None
    quantify = {"tuid": "20260902-172313-694-c1732f"}
    assert figures.measurement_start(quantify) == "2026-09-02 17:23:13"
    assert figures.measurement_start({"tuid": "fake-3d"}) is None
    assert figures.measurement_start({"run_timestamp": -1}) is None


def test_long_titles_are_shortened_in_the_middle():
    title = figures.plot_title_layout(
        {"path": "/data/" + "a" * 40 + "_the_end_of_a_very_long_name.nc"}, "fallback"
    )

    assert len(title["text"]) == 48
    assert title["text"].startswith("aaaa")
    assert title["text"].endswith("long_name.nc")


@pytest.mark.asyncio
async def test_a_transform_leaves_the_event_loop_free(monkeypatch, line_figure):
    import asyncio
    import time

    def slow_render(**_kwargs):
        time.sleep(0.4)
        return line_figure, []

    monkeypatch.setattr(filters, "_generate_plot_json_for_transform", slow_render)
    monkeypatch.setattr(
        plots,
        "get_plot_context",
        lambda _ref: {
            "fpath": "run.nc",
            "indeps": ["x"],
            "deps": ["y"],
            "plotType": "LinePlot",
        },
    )
    lags: list[float] = []

    async def heartbeat() -> None:
        while True:
            before = time.perf_counter()
            await asyncio.sleep(0.02)
            lags.append(time.perf_counter() - before - 0.02)

    beating = asyncio.create_task(heartbeat())
    await asyncio.sleep(0.05)
    await filters.transform_plot_endpoint(TransformPlotRequest(plot_ref="ref"))
    await asyncio.sleep(0.05)
    beating.cancel()

    assert lags and max(lags) < 0.15, f"the event loop stalled for {max(lags):.2f}s"


@pytest.mark.asyncio
async def test_a_live_transform_shares_the_live_fetch(monkeypatch, line_figure):
    from api import data_loader

    dataset = object()
    fetched: list[str] = []
    seen: dict = {}

    async def load_async(ref):
        fetched.append(ref)
        return dataset

    def render(**kwargs):
        seen.update(kwargs)
        return line_figure, []

    def no_sync_load(_ref):
        raise AssertionError("a live transform must not fetch on its own")

    monkeypatch.setattr(data_loader, "load_dataset_async", load_async)
    monkeypatch.setattr(data_loader, "load_dataset_sync", no_sync_load)
    monkeypatch.setattr(filters, "_generate_plot_json_for_transform", render)
    monkeypatch.setattr(
        plots,
        "get_plot_context",
        lambda _ref: {
            "fpath": "memory://live-1",
            "indeps": ["x"],
            "deps": ["y"],
            "plotType": "LinePlot",
        },
    )

    await filters.transform_plot_endpoint(TransformPlotRequest(plot_ref="ref"))

    assert fetched == ["memory://live-1"]
    assert seen["dataset"] is dataset


def _image_figure(z, x, y, *, x_unit="V", y_unit="V", measured_x=False):
    meta = {"qimchi_axes": {"x": {"variable": "P1", "dependent": True}}}
    return {
        "data": [
            {
                "type": "heatmap",
                "x": np.asarray(x).tolist(),
                "y": np.asarray(y).tolist(),
                "z": np.asarray(z).tolist(),
                "coloraxis": "coloraxis",
            }
        ],
        "layout": {
            "title": "Map",
            "xaxis": {"title": {"text": f"P1 ({x_unit})"}},
            "yaxis": {"title": {"text": f"P2 ({y_unit})"}},
            "coloraxis": {"colorbar": {"title": {"text": "Current (nA)"}}},
            **({"meta": meta} if measured_x else {}),
        },
    }


def _line_map(x, y, lines, width=0.03, noise=0.0):
    """A heat map holding bright straight lines y = slope * x + intercept."""
    xx, yy = np.meshgrid(x, y)
    z = sum(
        np.exp(-((yy - (slope * xx + intercept)) ** 2) / (2 * width**2))
        for slope, intercept in lines
    )
    return z + noise * np.random.default_rng(0).normal(size=xx.shape)


def _report(figure):
    return next(
        annotation["text"]
        for annotation in figure["layout"]["annotations"]
        if annotation["name"] == filters.DETECTED_LINES_ANNOTATION_NAME
    )


def _slopes(report):
    return [float(value) for value in re.findall(r"slope (-?[\d.e+-]+)", report)]


def test_fft_of_a_line_plot_finds_a_sine_with_its_amplitude():
    x = np.linspace(0, 10, 401)[:-1]
    y = 3 * np.sin(4 * np.pi * x) + 1
    figure = {
        "data": [{"type": "scatter", "x": x.tolist(), "y": y.tolist()}],
        "layout": {
            "title": "t",
            "xaxis": {"title": {"text": "Gate (V)"}},
            "yaxis": {"title": {"text": "Current (nA)"}},
        },
    }

    result, warnings = filters.apply_filters(
        ["fft"], {"fft": {"window": "none"}}, figure, 1
    )

    frequencies, amplitude = _axis(result, "x"), _axis(result, "y")
    assert warnings == []
    assert frequencies[np.argmax(amplitude)] == pytest.approx(2.0)
    assert amplitude.max() == pytest.approx(3.0)
    # The mean is removed by default, so nothing is left at zero frequency.
    assert amplitude[0] == pytest.approx(0.0, abs=1e-9)
    definitions = result["layout"]["meta"][units.UNIT_META_KEY]
    assert definitions["x"]["label"] == "Frequency along Gate"
    assert definitions["x"]["unit"] == "1/V"
    assert definitions["y"]["label"] == "Current amplitude"
    assert result["layout"]["meta"][filters.NEW_AXES_META_KEY] is True


def test_fft_resamples_uneven_steps_and_warns(line_figure):
    line_figure["data"][0]["x"] = [0, 1, 2, 4, 5, 6]
    line_figure["data"][0]["y"] = [0, 1, 0, 0, 1, 0]

    result, warnings = filters.apply_filters(["fft"], {"fft": {}}, line_figure, 1)

    assert len(_axis(result, "x")) == 4
    assert any("uneven" in warning for warning in warnings)


def test_fft_refuses_a_measured_x_axis(line_figure):
    line_figure["layout"]["meta"] = {
        "qimchi_axes": {"x": {"variable": "Vout", "dependent": True}}
    }

    result, warnings = filters.apply_filters(["fft"], {"fft": {}}, line_figure, 1)

    assert result is line_figure
    assert warnings == [
        "An FFT requires a swept x axis; 'Vout' is measured data, "
        "so the filter was skipped"
    ]


@pytest.mark.parametrize("axis", ["x", "y", "both"])
def test_heat_map_fft_transforms_only_the_chosen_axes(axis):
    x = np.linspace(0, 1, 64, endpoint=False)
    y = np.linspace(0, 2, 32, endpoint=False)
    z = np.sin(2 * np.pi * 8 * x)[None, :] + np.sin(2 * np.pi * 4 * y)[:, None]

    result, warnings = filters.apply_filters(
        ["fft"], {"fft": {"axis": axis, "window": "none"}}, _image_figure(z, x, y), 2
    )

    definitions = result["layout"]["meta"][units.UNIT_META_KEY]
    assert warnings == []
    assert definitions["x"]["label"].startswith("Frequency") == (axis != "y")
    assert definitions["y"]["label"].startswith("Frequency") == (axis != "x")
    spectrum = _axis(result, "z").reshape(len(_axis(result, "y")), -1)
    if axis == "x":
        assert _axis(result, "x")[np.argmax(spectrum[0])] == pytest.approx(8)
        assert np.allclose(_axis(result, "y"), y)
    if axis == "both":
        fx, fy = _axis(result, "x"), _axis(result, "y")
        assert spectrum[fy == 0][0, np.abs(fx) == 8] == pytest.approx([1, 1])
        assert spectrum[np.abs(fy) == 4][:, fx == 0].ravel() == pytest.approx([1, 1])


def test_heat_map_fft_leaves_out_lines_not_measured_yet():
    x = np.linspace(0, 1, 16)
    y = np.linspace(0, 1, 8)
    z = np.ones((8, 16))
    z[6:] = np.nan
    z[5, 10:] = np.nan

    result, warnings = filters.apply_filters(
        ["fft"], {"fft": {"axis": "x"}}, _image_figure(z, x, y), 2
    )

    assert len(_axis(result, "y")) == 6
    assert warnings == ["6 unmeasured points were filled with the mean for the FFT."]


def test_heat_map_fft_refuses_a_measured_axis():
    figure = _image_figure(np.ones((4, 4)), range(4), range(4), measured_x=True)

    result, warnings = filters.apply_filters(["fft"], {"fft": {"axis": "x"}}, figure, 2)

    assert np.array_equal(_axis(result, "x"), range(4))
    assert "measured data" in warnings[0]


@pytest.mark.parametrize(
    ("direction", "expected"), [("x", 2.0), ("y", 0.0), ("magnitude", 2.0)]
)
def test_sobel_gives_the_change_per_grid_step(direction, expected):
    z = np.tile(2.0 * np.arange(8), (6, 1))
    z[0, 0] = np.nan

    result, _warnings = filters.apply_filters(
        ["sobel"],
        {"sobel": {"direction": direction}},
        _image_figure(z, range(8), range(6)),
        2,
    )

    edges = _axis(result, "z").reshape(6, 8)
    assert np.isnan(edges[0, 0])
    assert edges[3, 3] == pytest.approx(expected)


@pytest.mark.parametrize("direction", ["x", "y"])
def test_sobel_follows_the_data_on_an_axis_swept_high_to_low(direction):
    x, y = np.arange(8.0), np.arange(6.0)
    z = 2.0 * x[None, :] + 3.0 * y[:, None]
    if direction == "x":
        x, z = x[::-1], z[:, ::-1]
    else:
        y, z = y[::-1], z[::-1, :]

    result, _warnings = filters.apply_filters(
        ["sobel"], {"sobel": {"direction": direction}}, _image_figure(z, x, y), 2
    )

    # The values rise with x and y, so the change per step is positive however stored.
    expected = 2.0 if direction == "x" else 3.0
    assert _axis(result, "z").reshape(6, 8)[3, 3] == pytest.approx(expected)


@pytest.mark.parametrize("reverse", ["x", "y", "both"])
def test_line_direction_reads_the_angle_as_drawn_on_reversed_axes(reverse):
    x = y = np.linspace(-1, 1, 101)
    z = _line_map(x, y, [(1.0, 0.0)], width=0.1)
    if reverse in ("x", "both"):
        x, z = x[::-1], z[:, ::-1]
    if reverse in ("y", "both"):
        y, z = y[::-1], z[::-1, :]

    result, _warnings = filters.apply_filters(
        ["structure_tensor"], {"structure_tensor": {}}, _image_figure(z, x, y), 2
    )

    assert np.nanmedian(_axis(result, "z")) == pytest.approx(45, abs=2)


def test_heat_map_fft_on_both_axes_shows_a_wave_at_its_amplitude():
    x, y = np.arange(64) * 0.1, np.arange(48) * 0.2
    xx, yy = np.meshgrid(x, y)
    z = 4 * np.cos(2 * np.pi * (1.25 * xx + 0.625 * yy)) + 7

    result, _warnings = filters.apply_filters(
        ["fft"],
        {"fft": {"axis": "both", "window": "none", "remove_mean": False}},
        _image_figure(z, x, y),
        2,
    )

    spectrum = _axis(result, "z").reshape(48, 64)
    # Both mirror peaks read 4, as a line plot's FFT would; the mean stays 7.
    assert np.sort(spectrum.ravel())[-3:] == pytest.approx([4, 4, 7])
    assert spectrum[24, 32] == pytest.approx(7)


def test_structure_tensor_reports_the_main_line_slope_in_data_units():
    x = np.linspace(-1, 1, 101)
    y = np.linspace(-4, 4, 121)
    z = _line_map(x, y, [(2.0, 0.0)], width=0.15)

    result, _warnings = filters.apply_filters(
        ["structure_tensor"], {"structure_tensor": {}}, _image_figure(z, x, y), 2
    )

    assert _slopes(_report(result)) == pytest.approx([2.0], rel=0.05)
    assert _report(result).endswith(" V/V")
    # Both axes are in volts, so the map shows the true angle of a slope of 2.
    assert np.nanmedian(_axis(result, "z")) == pytest.approx(
        np.degrees(np.arctan(2.0)), abs=2
    )
    assert (
        result["layout"]["meta"][units.UNIT_META_KEY]["z"]["label"] == "Line direction"
    )
    assert result["layout"]["meta"][units.UNIT_META_KEY]["z"]["unit"] == "°"


def test_structure_tensor_reports_the_most_common_direction_when_lines_cross():
    x = np.linspace(-1, 1, 220)
    y = np.linspace(-1.5, 1.5, 200)
    z = _line_map(x, y, [(-0.8, 0.6), (-0.8, -0.4), (2.5, 0.2)], width=0.04)

    result, _warnings = filters.apply_filters(
        ["structure_tensor"], {"structure_tensor": {}}, _image_figure(z, x, y), 2
    )

    assert _slopes(_report(result)) == pytest.approx([-0.8], rel=0.05)


def test_structure_tensor_accounts_for_axis_units_on_a_square_plot():
    x = np.linspace(0, 2, 101)
    y = np.linspace(0, 0.5, 81)
    # Corner to corner, which a square plot draws at 45 degrees.
    z = _line_map(x, y, [(0.25, 0.0)], width=0.02)

    result, _warnings = filters.apply_filters(
        ["structure_tensor"],
        {"structure_tensor": {}},
        _image_figure(z, x, y, x_unit="V", y_unit="T"),
        2,
    )

    assert np.nanmedian(_axis(result, "z")) == pytest.approx(45, abs=2)
    definition = result["layout"]["meta"][units.UNIT_META_KEY]["z"]
    assert definition["label"] == "Line direction on a square plot"


def test_structure_tensor_can_show_coherence():
    x = np.linspace(-1, 1, 51)
    z = _line_map(x, x, [(1.0, 0.0)], width=0.1)

    result, _warnings = filters.apply_filters(
        ["structure_tensor"],
        {"structure_tensor": {"show": "coherence"}},
        _image_figure(z, x, x),
        2,
    )

    coherence = _axis(result, "z")
    assert 0.9 < np.nanmax(coherence) <= 1 + 1e-9


def test_radon_draws_each_line_with_its_slope_on_a_reversed_axis():
    x = np.linspace(50, -50, 200)
    y = np.linspace(-80, 80, 180)
    z = _line_map(x, y, [(-1.2, 10), (0.3, -20)], width=1.5, noise=0.05)

    result, warnings = filters.apply_filters(
        ["radon"],
        {"radon": {"lines": 3}},
        _image_figure(z, x, y, x_unit="mV", y_unit="mV"),
        2,
    )

    assert warnings == []
    report = _report(result)
    assert report.startswith("Line 1: slope ")
    assert "<br>Line 2: slope " in report
    assert report.count("mV/mV") == 2
    # The two lines are equally strong, so either may come first.
    assert sorted(_slopes(report)) == pytest.approx([-1.2, 0.3], rel=0.02)
    shapes = result["layout"]["shapes"]
    assert [shape["name"] for shape in shapes] == [
        "qimchi-detected-line-1",
        "qimchi-detected-line-2",
    ]
    steep = shapes[_slopes(report).index(min(_slopes(report)))]
    assert steep["y0"] == pytest.approx(-1.2 * steep["x0"] + 10, abs=2)
    assert steep["y1"] == pytest.approx(-1.2 * steep["x1"] + 10, abs=2)
    assert filters.NEW_AXES_META_KEY not in result["layout"].get("meta", {})


def test_radon_can_show_the_transform_itself():
    x = np.linspace(-1, 1, 40)
    z = _line_map(x, x, [(0.0, 0.2)], width=0.05)

    result, _warnings = filters.apply_filters(
        ["radon"], {"radon": {"show": "sinogram"}}, _image_figure(z, x, x), 2
    )

    angles = _axis(result, "x")
    assert angles[0] == 0
    assert angles[-1] == pytest.approx(179.5)
    sinogram = _axis(result, "z").reshape(len(_axis(result, "y")), -1)
    # A horizontal line stands out most when summed along direction 0.
    assert np.argmax(sinogram.max(axis=0)) == 0
    assert result["layout"]["meta"][filters.NEW_AXES_META_KEY] is True


def test_radon_reports_when_it_finds_no_lines():
    figure = _image_figure(np.zeros((10, 10)), range(10), range(10))

    result, warnings = filters.apply_filters(["radon"], {"radon": {}}, figure, 2)

    assert warnings == ["No straight lines were found in this heat map."]
    assert not result["layout"].get("shapes")


def _two_tones(x):
    """A slow sine plus a fast one of a tenth the amplitude."""
    return np.sin(2 * np.pi * 2 * x), 0.1 * np.sin(2 * np.pi * 40 * x)


def test_butterworth_low_pass_removes_fast_noise_from_a_line():
    x = np.linspace(0, 1, 500)
    slow, fast = _two_tones(x)
    figure = {
        "data": [{"type": "scatter", "x": x.tolist(), "y": (slow + fast).tolist()}],
        "layout": {
            "title": "t",
            "xaxis": {"title": {"text": "Gate (V)"}},
            "yaxis": {"title": {"text": "Current (nA)"}},
        },
    }

    result, warnings = filters.apply_filters(
        ["butterworth"], {"butterworth": {"cutoff": 0.05}}, figure, 1
    )

    assert warnings == []
    # Filtering forwards and backwards leaves the slow sine in place.
    assert np.max(np.abs(_axis(result, "y") - slow)[50:-50]) < 0.02


def test_butterworth_high_pass_keeps_only_the_fast_part_and_the_gaps():
    x = np.linspace(0, 1, 500)
    slow, fast = _two_tones(x)
    y = slow + fast
    y[100] = np.nan
    figure = {
        "data": [{"type": "scatter", "x": x.tolist(), "y": y.tolist()}],
        "layout": {
            "title": "t",
            "xaxis": {"title": {"text": "Gate (V)"}},
            "yaxis": {"title": {"text": "Current (nA)"}},
        },
    }

    result, _warnings = filters.apply_filters(
        ["butterworth"],
        {"butterworth": {"kind": "highpass", "cutoff": 0.05}},
        figure,
        1,
    )

    filtered = _axis(result, "y")
    assert np.isnan(filtered[100])
    assert np.nanmax(np.abs(filtered - fast)[150:-50]) < 0.02


@pytest.mark.parametrize(
    ("axis", "smooth_rows", "smooth_columns"),
    [
        ("x", True, False),
        ("y", False, True),
        ("both", True, True),
    ],
)
def test_butterworth_smooths_a_heat_map_along_the_chosen_axes(
    axis, smooth_rows, smooth_columns
):
    x = np.linspace(0, 1, 200)
    y = np.linspace(0, 1, 150)
    slow_x, fast_x = _two_tones(x)
    slow_y, fast_y = _two_tones(y)
    z = (slow_x + fast_x)[None, :] + (slow_y + fast_y)[:, None]

    result, warnings = filters.apply_filters(
        ["butterworth"],
        {"butterworth": {"axis": axis, "cutoff": 0.1}},
        _image_figure(z, x, y),
        2,
    )

    smoothed = _axis(result, "z").reshape(150, 200)

    def wiggle(values):
        return np.std(np.diff(values, 2))

    row = wiggle(smoothed[75, 40:-40]) / wiggle(z[75, 40:-40])
    column = wiggle(smoothed[30:-30, 100]) / wiggle(z[30:-30, 100])
    assert warnings == []
    assert (row < 0.1) == smooth_rows
    assert (column < 0.1) == smooth_columns


def test_butterworth_warns_about_uneven_steps(line_figure):
    line_figure["data"][0]["x"] = [0, 1, 2, 4, 5, 6]
    line_figure["data"][0]["y"] = [0, 1, 0, 0, 1, 0]

    _result, warnings = filters.apply_filters(
        ["butterworth"], {"butterworth": {}}, line_figure, 1
    )

    assert warnings == [
        "The steps along Gate are uneven, and the Butterworth filter treats them as even."
    ]


def test_butterworth_refuses_a_measured_heat_map_axis():
    figure = _image_figure(np.ones((6, 6)), range(6), range(6), measured_x=True)

    _result, warnings = filters.apply_filters(
        ["butterworth"], {"butterworth": {"axis": "x"}}, figure, 2
    )

    assert "measured data" in warnings[0]


def test_sobel_draws_no_false_edge_where_a_live_map_stops():
    x, y = np.linspace(0, 1, 40), np.linspace(0, 1, 30)
    z = 3 * x[None, :] + 5 * y[:, None]
    z[20:, :] = np.nan

    result, _warnings = filters.apply_filters(
        ["sobel"], {"sobel": {}}, _image_figure(z, x, y), 2
    )

    edges = _axis(result, "z").reshape(30, 40)
    assert np.all(np.isnan(edges[20:]))
    # The newest row reads like the rows before it, not like an edge.
    assert np.nanmax(edges[19]) <= 1.01 * np.nanmax(edges[10])


def test_butterworth_keeps_the_newest_rows_of_a_live_map():
    x, y = np.linspace(0, 1, 60), np.linspace(0, 1, 50)
    clean = np.cos(2 * np.pi * 1.5 * y)[:, None] * np.ones((1, 60))
    z = clean.copy()
    z[30:, :] = np.nan

    result, _warnings = filters.apply_filters(
        ["butterworth"],
        {"butterworth": {"axis": "y", "cutoff": 0.3}},
        _image_figure(z, x, y),
        2,
    )

    smoothed = _axis(result, "z").reshape(50, 60)
    assert np.all(np.isnan(smoothed[30:]))
    assert np.abs(smoothed[25:30] - clean[25:30]).max() < 0.05


def test_find_lines_ignores_extra_requested_lines_without_distinct_peaks():
    x, y = np.linspace(-1, 1, 201), np.linspace(-2, 2, 181)
    z = _line_map(x, y, [(0.8, 0.0), (-1.0, 1.0)], width=0.04)

    result, _warnings = filters.apply_filters(
        ["radon"], {"radon": {"lines": 5}}, _image_figure(z, x, y), 2
    )

    assert sorted(_slopes(_report(result))) == pytest.approx([-1.0, 0.8], rel=0.05)


def test_find_lines_is_not_biased_by_line_length_or_unmeasured_edges():
    # Model edge strengths after R_in correction: positive throughout a
    # funnel-shaped measured region, with bright columns at its narrow end.
    x, y = np.linspace(0.15, 0.3, 51), np.linspace(-1, 1, 201)
    rng = np.random.default_rng(0)
    z = 0.2 + 0.05 * rng.random((y.size, x.size))
    z[:, 3:7] += 0.6
    z += _line_map(x, y, [(0.4, 0.3), (-0.4, -0.35)], width=0.01)
    half_width = 0.45 + 3 * (x - 0.15)
    z[np.abs(y)[:, None] > half_width[None, :]] = np.nan

    result, _warnings = filters.apply_filters(
        ["radon"], {"radon": {"lines": 2}}, _image_figure(z, x, y), 2
    )

    assert sorted(_slopes(_report(result))) == pytest.approx([-0.4, 0.4], rel=0.15)


def test_find_lines_draws_a_broad_band_once():
    x, y = np.linspace(0, 1, 51), np.linspace(-1, 1, 201)
    z = _line_map(x, y, [(0.0, 0.0)], width=0.15, noise=0.02)

    result, _warnings = filters.apply_filters(
        ["radon"], {"radon": {"lines": 2}}, _image_figure(z, x, y), 2
    )

    assert len(result["layout"]["shapes"]) == 1
    assert _slopes(_report(result)) == pytest.approx([0.0], abs=0.05)


def test_line_direction_reports_when_no_direction_is_clear():
    z = np.random.default_rng(3).normal(size=(60, 60))

    result, _warnings = filters.apply_filters(
        ["structure_tensor"],
        {"structure_tensor": {}},
        _image_figure(z, range(60), range(60)),
        2,
    )

    assert _report(result) == "No clear line direction"
