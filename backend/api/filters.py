"""
FastAPI endpoints for applying filters to Plotly figures.
The filters are adapted from the Qimchi Dash app.

"""

import asyncio
import base64
import math
import warnings
from copy import deepcopy

import numpy as np
import xarray as xr
from fastapi import APIRouter, HTTPException
from numpy.polynomial.polynomial import Polynomial
from plotly import graph_objects as go

from .json_utils import sanitize_for_json

# Local imports
from .logger import logger
from .models import (
    TransformPlotRequest,
    TransformPlotResponse,
)
from .units import (
    NORMALIZATION_NOTES,
    SCALE_QUANTITIES,
    TITLE_TEMPLATE_KEY,
    UNIT_META_KEY,
    Unit,
    axis_definition,
    axis_definition_from_figure,
    axis_title_template_from_figure,
    divide_units,
    figure_axis_is_dependent,
    fit_hover_precision,
    inverse_unit,
    latex_text,
    multiply_units,
    parse_unit,
    render_unit,
    scale_quantity_label_suffix,
    set_figure_axis_definition,
    set_figure_derivative_axis_definition,
)


# Load scientific dependencies only when a filter needs them.
def savgol_filter(*args, **kwargs):
    from scipy.signal import savgol_filter as _savgol_filter

    return _savgol_filter(*args, **kwargs)


def affine_transform(*args, **kwargs):
    from scipy.ndimage import affine_transform as _affine_transform

    return _affine_transform(*args, **kwargs)


class _Exposure:
    def __getattr__(self, name: str):
        from skimage import exposure

        return getattr(exposure, name)


exposure = _Exposure()

# FastAPI Router
router = APIRouter()

# Default filter options
DEFAULT_SAVGOL_OPTS = {
    "window": 5,
    "polyorder": 2,
    # NOTE: -1 is default for savgol_filter AKA column-wise for 2D heatmap. "2" here means along both axes.
    # NOTE: See filters.py::Smooth.apply_2d() for more details.
    "axis": 0,
    "deriv": 0,
    "delta": 1.0,
    "mode": "interp",
    "cval": 0.0,
}

DEFAULT_SMA_WINDOW = 5

DEFAULT_NORM_AXIS = "z"
DEFAULT_NORM_METHOD = "max"

DEFAULT_GC_OPTS = {
    "gamma": 2.0,  # skimage default is 1.0
    "gain": 2.0,  # skimage default is 1.0
}

DEFAULT_LC_OPTS = {
    "gain": 1.0,
    "inv": False,
}

DEFAULT_SC_OPTS = {
    "cutoff": 0.5,
    "gain": 10.0,
}

DEFAULT_POLYFIT_OPTS = {
    "deg": 2,
    "window": [0, 1],  # TODOLATER: window
}

POLYFIT_META_KEY = "qimchi_polyfit"
POLYFIT_ANNOTATION_NAME = "qimchi-polyfit-equation"

# TODOLATER: Can allow specifying the range to scale to.
# TODOLATER: See: https://scikit-image.org/docs/stable/api/skimage.exposure.html#skimage.exposure.rescale_intensity
DEFAULT_RI_OPTS = {
    "in_range": "image",  # skimage default is "image"
}

DEFAULT_ROTA_OPTS = {
    "angle": 0,
}

DEFAULT_R_IN_CORRECTION_OPTS = {
    "r_in": 0.0,
    "r_in_unit": "kΩ",
    "bias_axis": "x",
}

DEFAULT_BUTTERWORTH_OPTS = {
    "kind": "lowpass",  # "lowpass" or "highpass"
    "cutoff": 0.2,  # Fraction of the highest frequency the steps can show
    "order": 4,
    "axis": "x",  # "x", "y" or "both" (heat maps only)
}

DEFAULT_FFT_OPTS = {
    "axis": "x",  # "x", "y" or "both" (heat maps only)
    "window": "hann",  # "hann" or "none"
    "remove_mean": True,
}

DEFAULT_SOBEL_OPTS = {
    "direction": "magnitude",  # "magnitude", "x" or "y"
}

DEFAULT_RADON_OPTS = {
    "show": "lines",  # "lines" or "sinogram"
    "lines": 1,
}

DEFAULT_STRUCTURE_TENSOR_OPTS = {
    "show": "orientation",  # "orientation" or "coherence"
    "sigma": 2.0,  # Averaging window, in grid steps
}

# Set when x and y no longer hold the measurement's coordinates, e.g. after an FFT.
NEW_AXES_META_KEY = "qimchi_new_axes"
DETECTED_LINE_SHAPE_NAME = "qimchi-detected-line"
DETECTED_LINES_ANNOTATION_NAME = "qimchi-detected-lines"
RADON_MAX_SIDE = 256
RADON_ANGLE_STEP = 0.5  # degrees
# Minimum line length relative to the longest measurable line at the same angle.
RADON_MIN_LENGTH = 0.7
# Exclude this many grid steps next to unmeasured regions, where derivatives can jump.
RADON_EDGE_STEPS = 3
# Lines weaker than this share of the strongest are left out.
RADON_WEAKEST = 0.3
# Below this, a point has no clear line direction.
MIN_COHERENCE = 0.3
# How far the most common direction must stand above the average to be reported.
DIRECTION_PROMINENCE = 4.0

# Supported resistance units in ohms.
_RESISTANCE_UNITS = {"Ω": 1.0, "kΩ": 1e3, "MΩ": 1e6, "GΩ": 1e9}


def _format_number(value: float, default_precision: float = 3) -> str:
    """Format extreme values in scientific notation and others at fixed precision."""
    if abs(value) < 0.001 or abs(value) >= 10000:
        return f"{value:.3e}"
    else:
        precision = default_precision
        return f"{value:.{precision}f}"


def _safe_init(options: dict, key: str, default: dict) -> dict:
    """Read an option or return its default."""
    return options.get(key, default) if options else default


def _format_latex_coefficient(value: float, notation: str = "scientific") -> str:
    """Format a coefficient to two significant figures in the chosen notation."""
    if value == 0 or not math.isfinite(value):
        return f"{value:.2g}"

    exponent = math.floor(math.log10(abs(value)))
    if notation == "engineering":
        exponent = 3 * math.floor(exponent / 3)
        upper_limit = 1000
    else:
        upper_limit = 10

    significand = value / (10.0**exponent)
    leading_power = math.floor(math.log10(abs(significand)))
    rounding_places = 1 - leading_power
    decimal_places = max(0, rounding_places)
    significand = round(significand, rounding_places)

    # Rounding 9.96 or 999.6 can move the significand into the next range.
    if abs(significand) >= upper_limit:
        exponent += 3 if notation == "engineering" else 1
        significand /= upper_limit
        leading_power = math.floor(math.log10(abs(significand)))
        rounding_places = 1 - leading_power
        decimal_places = max(0, rounding_places)
        significand = round(significand, rounding_places)

    rendered = f"{significand:.{decimal_places}f}"
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    if exponent == 0:
        return rendered
    return rf"{rendered}\times 10^{{{exponent}}}"


def _physical_polynomial_coefficients(poly: Polynomial) -> list[float]:
    physical = poly.convert()
    coefficient_scale = max((abs(float(value)) for value in physical.coef), default=0.0)
    zero_tolerance = np.finfo(float).eps * max(1.0, coefficient_scale) * 100
    return [
        0.0 if abs(float(value)) <= zero_tolerance else float(value)
        for value in physical.coef
    ]


def _pprint_poly(poly: Polynomial, notation: str = "scientific") -> str:
    """Render a polynomial as LaTeX."""

    # Convert mapped coefficients back to the plot's physical x coordinate.
    coefficients = _physical_polynomial_coefficients(poly)
    terms: list[str] = []
    for power in range(len(coefficients) - 1, -1, -1):
        coefficient = coefficients[power]
        if coefficient == 0 and power > 0:
            continue
        sign = "-" if coefficient < 0 else "+"
        rendered_coefficient = _format_latex_coefficient(abs(coefficient), notation)
        variable = ""
        if power == 1:
            variable = r"\,x"
        elif power > 1:
            variable = rf"\,x^{{{power}}}"
        term = f"{rendered_coefficient}{variable}"
        if not terms:
            terms.append(("-" if sign == "-" else "") + term)
        else:
            terms.append(f" {sign} {term}")

    expression = "".join(terms) or "0"
    poly_str = f"${expression}$"
    logger.debug(f"Pretty-printed polynomial equation: {poly_str}")
    return poly_str


def _extract_axis_data(data_dict: dict, axis_name: str) -> np.ndarray:
    """Extract an axis from direct, React ``_inputArray``, or encoded data."""
    if axis_name not in data_dict:
        raise ValueError(f"No {axis_name}-axis data found in figure")

    axis_data = data_dict[axis_name]

    # Handle the encoded format from go.Figure.to_dict()
    # This happens when a figure has been processed and converted back to dict
    if isinstance(axis_data, np.ndarray) and axis_data.dtype == object:
        # Check if it's the encoded format with dtype and bdata
        if len(axis_data) > 0 and isinstance(axis_data[0], dict):
            encoded_data = axis_data[0]
            if "dtype" in encoded_data and "bdata" in encoded_data:
                logger.debug(
                    f"Decoding {axis_name}-axis data from go.Figure encoded format"
                )
                # Decode the base64 encoded binary data
                binary_data = base64.b64decode(encoded_data["bdata"])
                # Create numpy array from binary data with the specified dtype
                dtype = encoded_data["dtype"]
                return np.frombuffer(binary_data, dtype=dtype)

    # Handle _inputArray format from React frontend
    if isinstance(axis_data, dict) and "_inputArray" in axis_data:
        # Extract from _inputArray if available - filter out metadata keys
        input_array = axis_data["_inputArray"]
        # Only include numeric keys (array indices), exclude metadata keys
        numeric_keys = [k for k in input_array.keys() if k.isdigit()]
        # Sort by numeric value to ensure correct order
        numeric_keys.sort(key=int)
        return np.array([input_array[k] for k in numeric_keys])

    # Handle direct array format
    elif isinstance(axis_data, (list, np.ndarray)):
        return np.array(axis_data)

    # Handle single encoded dict format (alternative encoding)
    elif isinstance(axis_data, dict) and "dtype" in axis_data and "bdata" in axis_data:
        logger.debug(f"Decoding {axis_name}-axis data from direct encoded dict format")
        # Decode the base64 encoded binary data
        binary_data = base64.b64decode(axis_data["bdata"])
        # Create numpy array from binary data with the specified dtype
        dtype = axis_data["dtype"]
        return np.frombuffer(binary_data, dtype=dtype)

    else:
        raise ValueError(
            f"Unable to extract {axis_name}-axis data: unsupported format {type(axis_data)}"
        )


class Filter:
    def __init__(
        self,
        figure: dict,
        num_axes: int,
        options: dict = None,
    ) -> None:
        """Initialize shared figure data and axis definitions."""
        self._name = self.__class__.__name__

        # Store original dict for data extraction
        self.figure = figure
        self.data = figure["data"]
        self.num_axes = num_axes
        self.options = options
        self.warnings = []

        # Extract axis data from the dict first
        dat = figure["data"][0]
        self.x_axis = _extract_axis_data(dat, "x")
        self.y_axis = _extract_axis_data(dat, "y")

        # Extract labels and title from the dict
        self.x_label = figure["layout"]["xaxis"]["title"]["text"]
        self.y_label = figure["layout"]["yaxis"]["title"]["text"]
        self.x_definition = axis_definition_from_figure(figure, "x")
        self.y_definition = axis_definition_from_figure(figure, "y")
        # Handle title that might be a string or a dict with 'text' key
        title_obj = figure["layout"].get("title", "")
        if isinstance(title_obj, dict):
            self.title = title_obj.get("text", "")
        else:
            self.title = str(title_obj) if title_obj else ""
        if self.num_axes == 2:
            # Extract z-axis data for 2D plots
            self.z_axis = _extract_axis_data(dat, "z")
            # Reshape z_axis if it's a 1D array
            if self.z_axis.ndim == 1:
                # Reshape to 2D array if it's a 1D array
                self.z_axis = self.z_axis.reshape((self.y_axis.size, self.x_axis.size))
            self.z_definition = axis_definition_from_figure(figure, "z")
            self.z_label = self.z_definition["label"]

        # Convert dict to go.Figure object after extracting data
        self.new_fig = go.Figure(figure)
        # Attach semantic metadata without flattening an existing MathJax axis
        # title (for example, a derivative produced by an earlier filter).
        set_figure_axis_definition(
            self.new_fig, "x", self.x_definition, update_title=False
        )
        set_figure_axis_definition(
            self.new_fig, "y", self.y_definition, update_title=False
        )
        if self.num_axes == 2:
            set_figure_axis_definition(
                self.new_fig, "z", self.z_definition, update_title=False
            )

    def apply(self, *args, **kwargs):
        """Apply the 1D or 2D implementation and return the figure and warnings."""
        try:
            match self.num_axes:
                case 1:
                    self.apply_1d(*args)  # ignore kwargs
                case 2:
                    self.apply_2d(*args, **kwargs)
                case _:
                    logger.error(
                        f"Filtering not supported for {self.num_axes}D plots. Only 1D and 2D plots are supported."
                    )
                    raise NotImplementedError(
                        f"Filtering not supported for {self.num_axes}D plots. Only 1D and 2D plots are supported."
                        # Re-scale the colorbar
                    )
        except (NotImplementedError, Exception) as err:
            # TODOLATER: Connect to Toast notifications
            logger.error(err, exc_info=True)

        fit_hover_precision(self.new_fig)
        # Convert go.Figure back to dict for API response
        return self.new_fig.to_dict(), self.warnings

    def _update_title(self, fil: str) -> None:
        """Leave the plot title unchanged; filter provenance is stored elsewhere."""
        del fil

    def _hmap_update(
        self,
        z_data: np.ndarray,
        fil: str,
        definition: dict[str, str] | None = None,
    ) -> None:
        """Replace heat-map values and rescale the color axis."""
        # Update the coloraxis properties
        self.new_fig.update_layout(
            coloraxis=dict(cmin=np.nanmin(z_data), cmax=np.nanmax(z_data))
        )
        # Update the z data for the first trace
        self.new_fig.data[0].z = z_data
        if definition is not None:
            set_figure_axis_definition(self.new_fig, "z", definition)
        self._update_title(fil)


class FlipHeatMap(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize a filter that negates heat-map values."""
        super().__init__(figure, num_axes, options)

    def apply_1d(self):
        """
        Not supported for 1D plots.

        """
        raise NotImplementedError("Flip  not supported for 1D plots.")

    def apply_2d(self):
        """
        Applies the flip heatmap filter to a 2D plot.

        """
        self._hmap_update(-self.z_axis, fil="Flip")


class Differentiate(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize numerical differentiation."""
        super().__init__(figure, num_axes, options)

    def _too_few_points(self, count: int, along: dict) -> bool:
        """Warn and return True when the axis has fewer than two points."""
        # A live measurement may have only one point along this axis.
        if count >= 2:
            return False
        logger.debug("Differentiate | skipped: %d point(s) along %s", count, along)
        self.warnings.append(
            f"The derivative along {along['label']} needs at least two points, "
            "so it is not applied yet."
        )
        return True

    def _does_not_change(self, values: np.ndarray, along: dict) -> bool:
        """Warn and return True when the axis has the same value at every point."""
        with np.errstate(all="ignore"):
            steps = np.diff(np.asarray(values, dtype=float))
        if np.any(np.isfinite(steps) & (steps != 0)):
            return False
        self.warnings.append(
            f"The derivative along {along['label']} is not applied, because "
            f"{along['label']} has the same value at every point."
        )
        return True

    def apply_1d(self):
        """
        Applies the differentiation filter to a 1D plot.

        """
        if self._too_few_points(self.y_axis.size, self.x_definition):
            return
        if self._does_not_change(self.x_axis, self.x_definition):
            return
        # Update y data and y-axis label
        self.new_fig.data[0].y = np.gradient(self.y_axis, self.x_axis)
        definition = axis_definition(
            f"d{self.y_definition['label']}/d{self.x_definition['label']}",
            render_unit(
                divide_units(self.y_definition["unit"], self.x_definition["unit"])
            ),
        )
        set_figure_derivative_axis_definition(
            self.new_fig,
            "y",
            self.y_definition["label"],
            self.x_definition["label"],
            definition,
        )
        self._update_title("d")

    def apply_2d(self, twod_axis=0):
        """
        Apples the differentiation filter to a 2D plot.

        Args:
            twod_axis (int): Axis along which to differentiate

        """
        if twod_axis in (0, 1) and self._too_few_points(
            self.z_axis.shape[twod_axis],
            self.y_definition if twod_axis == 0 else self.x_definition,
        ):
            return
        if twod_axis == 0 and self._does_not_change(self.y_axis, self.y_definition):
            return
        if twod_axis == 1 and self._does_not_change(self.x_axis, self.x_definition):
            return
        # For np.gradient with 2D data, we need to specify spacing for each axis
        # axis=0 corresponds to rows (y-direction), axis=1 corresponds to columns (x-direction)
        match twod_axis:
            case 0:
                # Differentiate along axis 0 (rows/y-direction)
                # Use y_axis spacing since axis 0 corresponds to y-direction
                z_data = np.gradient(self.z_axis, self.y_axis, axis=0)
                denominator = self.y_definition
                compact_denominator = "y"
                twod_axis_label = (
                    f"d{self.z_definition['label']}/d{denominator['label']}"
                )
            case 1:
                # Differentiate along axis 1 (columns/x-direction)
                # Use x_axis spacing since axis 1 corresponds to x-direction
                z_data = np.gradient(self.z_axis, self.x_axis, axis=1)
                denominator = self.x_definition
                compact_denominator = "x"
                twod_axis_label = (
                    f"d{self.z_definition['label']}/d{denominator['label']}"
                )
            case _:
                err = f"Invalid value of `twod_axis={twod_axis}` for differentiation."
                logger.error(err)
                raise ValueError(err)

        # Update the figure
        definition = axis_definition(
            twod_axis_label,
            render_unit(divide_units(self.z_definition["unit"], denominator["unit"])),
        )
        self._hmap_update(z_data, fil=twod_axis_label)
        set_figure_derivative_axis_definition(
            self.new_fig,
            "z",
            self.z_definition["label"],
            denominator["label"],
            definition,
            compact=True,
            compact_denominator=compact_denominator,
        )


class Scale(Filter):
    """Apply a user-requested scalar or quantity transformation to Y/Z."""

    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        super().__init__(figure, num_axes, options)
        self.operation = _safe_init(options, "operation", "multiply")
        self.factor = float(_safe_init(options, "factor", 1.0))
        self.factor_unit = str(_safe_init(options, "factor_unit", "") or "")
        self.result_unit = str(_safe_init(options, "result_unit", "") or "")
        self.result_label = str(_safe_init(options, "result_label", "") or "")

    def _transform(self, values: np.ndarray, definition: dict[str, str]):
        operation = self.operation
        if operation == "inverse":
            transformed = np.reciprocal(values.astype(float))
            inferred = inverse_unit(definition["unit"])
            label = f"1/{definition['label']}"
        elif operation == "multiply":
            transformed = values * self.factor
            inferred = multiply_units(definition["unit"], self.factor_unit)
            label = definition["label"]
        elif operation in SCALE_QUANTITIES:
            # Quantity scales express the data *in units of* the constant, so
            # they divide: a conductance in S over G0 (S) is dimensionless.
            quantity = SCALE_QUANTITIES[operation]
            transformed = values / float(quantity["value"])
            inferred = divide_units(definition["unit"], str(quantity["unit"]))
            label = (
                f"{self.result_label or definition['label']}"
                f"{scale_quantity_label_suffix(quantity['expression'])}"
            )
        else:
            raise ValueError(f"Unsupported scale operation: {operation}")

        if inferred.is_dimensionless and not math.isclose(inferred.scale, 1.0):
            transformed = transformed * inferred.scale
            inferred = Unit()
        unit = self.result_unit or render_unit(inferred)
        result_label = (
            label if operation in SCALE_QUANTITIES else self.result_label or label
        )
        return transformed, axis_definition(result_label, unit)

    def _set_axis_definition(self, axis: str, definition: dict[str, str]) -> None:
        template = axis_title_template_from_figure(self.new_fig, axis)
        if (
            not self.result_label
            and template is not None
            and template.get("kind") == "derivative"
        ):
            numerator = template.get("numerator_label", "Y")
            denominator = template.get("denominator_label", "X")
            if self.operation == "inverse":
                numerator, denominator = denominator, numerator
            set_figure_derivative_axis_definition(
                self.new_fig,
                axis,
                numerator,
                denominator,
                definition,
                compact=bool(template.get("compact", False)),
                compact_denominator=str(template.get("compact_denominator", "x")),
            )
            return
        set_figure_axis_definition(self.new_fig, axis, definition)

    def apply_1d(self):
        values, definition = self._transform(self.y_axis, self.y_definition)
        self.new_fig.data[0].y = values
        self._set_axis_definition("y", definition)

    def apply_2d(self):
        values, definition = self._transform(self.z_axis, self.z_definition)
        self._hmap_update(values, fil="Scale")
        self._set_axis_definition("z", definition)


class Smooth(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize Savitzky-Golay smoothing."""
        super().__init__(figure, num_axes, options)
        self.window = _safe_init(options, "window", DEFAULT_SAVGOL_OPTS["window"])
        self.polyorder = _safe_init(
            options, "polyorder", DEFAULT_SAVGOL_OPTS["polyorder"]
        )
        self.smooth_axis = _safe_init(options, "axis", DEFAULT_SAVGOL_OPTS["axis"])
        self.deriv = _safe_init(options, "deriv", DEFAULT_SAVGOL_OPTS["deriv"])
        self.mode = _safe_init(options, "mode", DEFAULT_SAVGOL_OPTS["mode"])
        self.cval = _safe_init(options, "cval", DEFAULT_SAVGOL_OPTS["cval"])
        self.delta = _safe_init(options, "delta", DEFAULT_SAVGOL_OPTS["delta"])

    def _fill_nans(self, data, axis=-1):
        if not np.any(np.isnan(data)) and not np.any(np.isinf(data)):
            return data

        data = np.copy(data)
        # Convert infs to nans for interpolation
        data[np.isinf(data)] = np.nan

        warning_text = "Interpolated missing data for Smoothing"
        if warning_text not in self.warnings:
            self.warnings.append(warning_text)

        def _fill_1d(arr):
            nans = np.isnan(arr)
            if not np.any(nans):
                return arr
            if np.all(nans):
                return np.zeros_like(arr)

            def nonzero_indices(values):
                return values.nonzero()[0]

            arr[nans] = np.interp(
                nonzero_indices(nans), nonzero_indices(~nans), arr[~nans]
            )
            return arr

        if data.ndim == 1:
            return _fill_1d(data)
        else:
            return np.apply_along_axis(_fill_1d, axis, data)

    def apply_1d(self):
        """
        Applies the smoothing filter to a 1D plot.

        """
        # Ensure window size doesn't exceed data length
        data_length = len(self.y_axis)
        safe_window = min(self.window, data_length)
        if safe_window % 2 == 0:
            safe_window -= 1  # Make it odd
        if safe_window < 3:
            safe_window = 3 if data_length >= 3 else data_length

        # Ensure polyorder is less than window length
        safe_polyorder = min(self.polyorder, safe_window - 1)

        # Log warnings if values were adjusted
        if safe_window != self.window:
            logger.warning(
                f"1D Smooth: Window size adjusted from {self.window} to {safe_window} (data has {data_length} points)"
            )
        if safe_polyorder != self.polyorder:
            logger.warning(
                f"1D Smooth: Polyorder adjusted from {self.polyorder} to {safe_polyorder}"
            )

        logger.debug(
            f"1D Smooth: Original window={self.window}, safe_window={safe_window}, polyorder={safe_polyorder}"
        )

        clean_y = self._fill_nans(self.y_axis)

        self.new_fig.data[0].y = savgol_filter(
            clean_y,
            window_length=safe_window,
            polyorder=safe_polyorder,
            deriv=self.deriv,
            delta=self.delta,
            mode=self.mode,
            cval=self.cval,
        )
        self._update_title("Sm")

    def apply_2d(self):
        """
        Applies the smoothing filter to a 2D plot.

        """
        logger.debug(
            f"Applying Smooth Filter (SavGol) with window={self.window}, polyorder={self.polyorder}, axis={self.smooth_axis}..."
        )

        def _get_safe_window_size(data_shape, axis, window_size):
            """Helper function to get a safe window size that doesn't exceed data dimensions."""
            if axis < len(data_shape):
                max_size = data_shape[axis]
                # Ensure window size is odd and less than or equal to data size
                safe_window = min(window_size, max_size)
                if safe_window % 2 == 0:
                    safe_window -= 1  # Make it odd
                if safe_window < 3:
                    safe_window = 3 if max_size >= 3 else max_size

                # Log warning if window size was adjusted
                if safe_window != window_size:
                    logger.warning(
                        f"Window size adjusted from {window_size} to {safe_window} (axis {axis} has {max_size} points)"
                    )

                return safe_window
            return window_size

        if self.smooth_axis == 2:
            # Smooth along the z-axis (depth) by applying Savitzky-Golay filter twice
            # First, smooth along the x-axis (rows) and then along the y-axis (columns)

            # Get safe window sizes for both axes
            window_x = _get_safe_window_size(self.z_axis.shape, 0, self.window)
            window_y = _get_safe_window_size(self.z_axis.shape, 1, self.window)

            # Ensure polyorder is valid for both windows
            safe_polyorder_x = min(self.polyorder, window_x - 1)
            safe_polyorder_y = min(self.polyorder, window_y - 1)

            if safe_polyorder_x != self.polyorder:
                logger.warning(
                    f"2D Smooth: Polyorder adjusted from {self.polyorder} to {safe_polyorder_x} for axis 0"
                )
            if safe_polyorder_y != self.polyorder:
                logger.warning(
                    f"2D Smooth: Polyorder adjusted from {self.polyorder} to {safe_polyorder_y} for axis 1"
                )

            logger.debug(
                f"Original window: {self.window}, Safe window for axis 0: {window_x}, axis 1: {window_y}"
            )

            # Axis 2 smooths each heat-map dimension in sequence.
            clean_z = self._fill_nans(self.z_axis, axis=0)

            z_data_x = savgol_filter(
                clean_z,
                window_length=window_x,
                polyorder=safe_polyorder_x,  # Use validated polyorder
                axis=0,
                deriv=self.deriv,
                delta=self.delta,
                mode=self.mode,
                cval=self.cval,
            )
            z_data = savgol_filter(
                z_data_x,
                window_length=window_y,
                polyorder=safe_polyorder_y,  # Use validated polyorder
                axis=1,
                deriv=self.deriv,
                delta=self.delta,
                mode=self.mode,
                cval=self.cval,
            )
        else:
            # Get safe window size for the specified axis
            safe_window = _get_safe_window_size(
                self.z_axis.shape, self.smooth_axis, self.window
            )
            safe_polyorder = min(self.polyorder, safe_window - 1)

            if safe_polyorder != self.polyorder:
                logger.warning(
                    f"2D Smooth: Polyorder adjusted from {self.polyorder} to {safe_polyorder} for axis {self.smooth_axis}"
                )

            logger.debug(
                f"Original window: {self.window}, Safe window for axis {self.smooth_axis}: {safe_window}"
            )

            clean_z = self._fill_nans(self.z_axis, axis=self.smooth_axis)

            z_data = savgol_filter(
                clean_z,
                window_length=safe_window,
                polyorder=safe_polyorder,  # Use validated polyorder
                axis=self.smooth_axis,
                deriv=self.deriv,
                delta=self.delta,
                mode=self.mode,
                cval=self.cval,
            )

        axis_label = "z"
        if self.smooth_axis == 0:
            axis_label = "x"
        elif self.smooth_axis == 1:
            axis_label = "y"

        # Update the figure
        self._hmap_update(z_data, fil=f"Sm({axis_label})")


class SimpleMovingAverage(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """
        Initialize a same-length simple moving average.
        # NOTE: Output length is same as the input length because of `mode="same"` in `np.convolve()`

        """
        super().__init__(figure, num_axes, options)
        self.window = _safe_init(options, "window", DEFAULT_SMA_WINDOW)

    def apply_1d(self):
        """
        Applies the simple moving average filter to a 1D plot.

        """
        logger.debug(f"{self.y_axis=}")

        # Ensure window size doesn't exceed data length
        data_length = len(self.y_axis)
        safe_window = min(self.window, data_length)

        if safe_window != self.window:
            logger.warning(
                f"SMA: Window size adjusted from {self.window} to {safe_window} (data has {data_length} points)"
            )

        logger.debug(
            f"SMA: Original window={self.window}, safe_window={safe_window}, data_length={data_length}"
        )

        self.new_fig.data[0].y = np.convolve(
            self.y_axis, np.ones(safe_window) / safe_window, mode="same"
        )
        self._update_title("SMA")

    def apply_2d(self):
        """
        Not supported for 2D plots.

        """
        raise NotImplementedError("Simple Moving Average not supported for 2D plots.")


class Normalize(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize normalization along the selected axis."""
        super().__init__(figure, num_axes, options)
        # str: "x" or "y" or "z"
        self.axis = _safe_init(options, "axis", DEFAULT_NORM_AXIS)
        # "max" divides by the largest magnitude; "zscore" standardizes.
        self.method = _safe_init(options, "method", DEFAULT_NORM_METHOD)

    def _normalized(self, values: np.ndarray, axis: int | None) -> np.ndarray:
        """Normalize over the whole array, or separately along each row or column."""
        with np.errstate(all="ignore"), warnings.catch_warnings():
            # Rows that are all NaN, or constant, become NaN.
            warnings.simplefilter("ignore", RuntimeWarning)
            if self.method == "zscore":
                mean = np.nanmean(values, axis=axis, keepdims=True)
                spread = np.nanstd(values, axis=axis, keepdims=True)
                return (values - mean) / spread
            return values / np.nanmax(np.abs(values), axis=axis, keepdims=True)

    def _set_definition(self, axis: str, definition: dict[str, str]) -> None:
        """Replace the unit with the normalization method in the axis title."""
        note = NORMALIZATION_NOTES.get(self.method, NORMALIZATION_NOTES["max"])
        result = axis_definition(f"{definition['label']}, {note}")
        template = axis_title_template_from_figure(self.new_fig, axis)
        if template is not None and template.get("kind") == "derivative":
            set_figure_derivative_axis_definition(
                self.new_fig,
                axis,
                template.get("numerator_label", "Y"),
                template.get("denominator_label", "X"),
                result,
                compact=bool(template.get("compact", False)),
                compact_denominator=str(template.get("compact_denominator", "x")),
            )
            return
        set_figure_axis_definition(self.new_fig, axis, result)

    def apply_1d(self):
        """
        Applies the normalization filter to a 1D plot.

        """
        self.new_fig.data[0].y = self._normalized(self.y_axis, None)
        self._set_definition("y", self.y_definition)
        self._update_title("Norm")

    def apply_2d(self):
        """
        Applies the normalization filter to a 2D plot.

        """
        logger.debug(f"Normalizing 2D plot along axis `{self.axis}`.")

        # z is [row, column] = [y, x], so x operates on columns and y on rows.
        match self.axis:
            case "z":
                z_data = self._normalized(self.z_axis, None)
            case "x":
                z_data = self._normalized(self.z_axis, 0)
            case "y":
                z_data = self._normalized(self.z_axis, 1)
            case _:
                err = f"Invalid value of `axis={self.axis}` for normalization."
                logger.error(err)
                raise ValueError(err)

        self._hmap_update(z_data, fil=f"Norm({self.axis})")
        self._set_definition("z", self.z_definition)


class GammaCorrection(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Gamma Correction Filter. Uses `skimage.exposure.adjust_gamma()`."""
        super().__init__(figure, num_axes, options)
        logger.debug(f"GammaCorrection | options: {options}")
        self.gamma = _safe_init(options, "gamma", DEFAULT_GC_OPTS["gamma"])
        self.gain = _safe_init(options, "gain", DEFAULT_GC_OPTS["gain"])

    def apply_1d(self):
        """
        Not supported for 1D plots.

        """
        raise NotImplementedError("Gamma Correction not supported for 1D plots.")

    def apply_2d(self):
        """
        Applies the gamma correction filter to a 2D plot.

        """
        logger.debug(
            f"Applying Gamma Correction with gamma={self.gamma}, gain={self.gain}..."
        )

        try:
            # Check if data has negative values
            if np.any(self.z_axis < 0):
                logger.warning(
                    "Gamma Correction: Data contains negative values. "
                    "Rescaling intensity to non-negative range for proper gamma correction."
                )
                # Rescale data to non-negative range first
                rescaled_data = exposure.rescale_intensity(
                    self.z_axis, out_range=(0, 1)
                )
                z_data = exposure.adjust_gamma(rescaled_data, self.gamma, self.gain)
            else:
                z_data = exposure.adjust_gamma(self.z_axis, self.gamma, self.gain)

            # Update the figure
            self._hmap_update(z_data, fil="γC")

        except Exception as e:
            logger.error(f"Failed to apply Gamma Correction: {e}")
            raise ValueError(f"Gamma Correction failed: {str(e)}")


class LogCorrection(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize logarithmic correction. Uses `skimage.exposure.adjust_log()`."""
        super().__init__(figure, num_axes, options)
        self.gain = _safe_init(options, "gain", DEFAULT_LC_OPTS["gain"])
        self.inv = _safe_init(options, "inv", DEFAULT_LC_OPTS["inv"])

    def apply_1d(self):
        """
        Not supported for 1D plots.

        """
        raise NotImplementedError("Logarithmic Correction not supported for 1D plots.")

    def apply_2d(self):
        """
        Applies the logarithmic correction filter to a 2D plot.

        """
        logger.debug(
            f"Applying Logarithmic Correction with gain={self.gain}, inv={self.inv}..."
        )

        try:
            # Check if data has negative values
            if np.any(self.z_axis < 0):
                logger.warning(
                    "Logarithmic Correction: Data contains negative values. "
                    "Rescaling intensity to non-negative range for proper log correction."
                )
                # Rescale data to non-negative range first
                rescaled_data = exposure.rescale_intensity(
                    self.z_axis, out_range=(0, 1)
                )
                z_data = exposure.adjust_log(
                    rescaled_data, gain=self.gain, inv=self.inv
                )
            else:
                z_data = exposure.adjust_log(self.z_axis, gain=self.gain, inv=self.inv)

            # Update the figure
            self._hmap_update(z_data, fil="logC")

        except Exception as e:
            logger.error(f"Failed to apply Logarithmic Correction: {e}")
            raise ValueError(f"Logarithmic Correction failed: {str(e)}")


class SigmoidCorrection(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize sigmoid correction. Uses `skimage.exposure.adjust_sigmoid()`."""
        super().__init__(figure, num_axes, options)
        self.cutoff = _safe_init(options, "cutoff", DEFAULT_SC_OPTS["cutoff"])
        self.gain = _safe_init(options, "gain", DEFAULT_SC_OPTS["gain"])

    def apply_1d(self):
        """
        Not supported for 1D plots.

        """
        raise NotImplementedError("Sigmoid Correction not supported for 1D plots.")

    def apply_2d(self):
        """
        Applies the sigmoid correction filter to a 2D plot.

        """
        logger.debug(
            f"Applying Sigmoid Correction with cutoff={self.cutoff}, gain={self.gain}..."
        )

        try:
            # Check if data has negative values
            if np.any(self.z_axis < 0):
                logger.warning(
                    "Sigmoid Correction: Data contains negative values. "
                    "Rescaling intensity to non-negative range for proper sigmoid correction."
                )
                # Rescale data to non-negative range first
                rescaled_data = exposure.rescale_intensity(
                    self.z_axis, out_range=(0, 1)
                )
                z_data = exposure.adjust_sigmoid(
                    rescaled_data, cutoff=self.cutoff, gain=self.gain
                )
            else:
                z_data = exposure.adjust_sigmoid(
                    self.z_axis, cutoff=self.cutoff, gain=self.gain
                )

            # Update the figure
            self._hmap_update(z_data, fil="σC")

        except Exception as e:
            logger.error(f"Failed to apply Sigmoid Correction: {e}")
            raise ValueError(f"Sigmoid Correction failed: {str(e)}")


class RescaleIntensity(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize min-max intensity rescaling. Uses `skimage.exposure.rescale_intensity()`."""
        super().__init__(figure, num_axes, options)
        self.in_range = _safe_init(options, "in_range", DEFAULT_RI_OPTS["in_range"])

    def apply_1d(self):
        """
        Not supported for 1D plots.

        """
        raise NotImplementedError("Rescale Intensity not supported for 1D plots.")

    def apply_2d(self):
        """
        Applies the rescale intensity filter to a 2D plot. Uses the min-max scaling method.
        # TODOLATER: Can allow specifying the range to scale to.
        # See: https://scikit-image.org/docs/stable/api/skimage.exposure.html#skimage.exposure.rescale_intensity

        """
        logger.debug("Applying Rescale Intensity...")
        z_data = exposure.rescale_intensity(self.z_axis)

        # Update the figure
        self._hmap_update(z_data, fil="ReC")


class LogScale(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize natural-log scaling."""
        super().__init__(figure, num_axes, options)

    def apply_1d(self):
        """
        Applies the logarithmic scaling filter to a 1D plot.

        """
        self.new_fig.data[0].y = np.log(self.y_axis)
        self._update_title("log")

    def apply_2d(self):
        """
        Applies the logarithmic scaling filter to a 2D plot.

        """
        self._hmap_update(np.log(self.z_axis), fil="log")


class PolyFit(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize polynomial fitting. Uses `numpy.polynomial.polynomial.Polynomial.fit()`."""
        super().__init__(figure, num_axes, options)
        self.deg = _safe_init(options, "deg", DEFAULT_POLYFIT_OPTS["deg"])
        self.window = _safe_init(options, "window", DEFAULT_POLYFIT_OPTS["window"])

    def apply_1d(self):
        """
        Applies the polynomial fitting filter to a 1D plot.

        """
        self.new_fig.update_layout(showlegend=False)

        # Fit the data to a polynomial
        poly = Polynomial.fit(
            self.x_axis,
            self.y_axis,
            deg=self.deg,
            window=self.window,
        )
        fit_line = poly(self.x_axis)
        current_meta = dict(self.new_fig.layout.meta or {})
        current_meta[POLYFIT_META_KEY] = {
            "coefficients": _physical_polynomial_coefficients(poly),
            "engineering": _pprint_poly(poly, "engineering"),
        }
        self.new_fig.update_layout(meta=current_meta)

        # Add the fit line to the plot
        self.new_fig.add_trace(
            go.Scatter(
                x=self.x_axis,
                y=fit_line,
                mode="lines",
                # TODOLATER: @s.anupam Standardize the color scheme & name etc.
                line=dict(color="rebeccapurple", width=2),
                # TODOLATER: Add to legend if needed. CUrrently hidden.
                showlegend=False,
                name=f"Fit (deg={self.deg})",
            )
        )

        # Add the fitted equation.
        self.new_fig.add_annotation(
            # Center
            x=0.95,
            y=0.95,
            xref="paper",
            yref="paper",
            name=POLYFIT_ANNOTATION_NAME,
            text=current_meta[POLYFIT_META_KEY]["engineering"],
            showarrow=False,
            font=dict(size=16, color="rebeccapurple"),
            bgcolor="white",
        )

    def apply_2d(self):
        """
        Not supported for 2D plots.

        """
        raise NotImplementedError("Polynomial Fitting not supported for 2D plots.")


class BackgroundCorrection(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize background correction from selected points."""
        super().__init__(figure, num_axes, options)
        self.mode = _safe_init(options, "mode", "constant")
        self.points = _safe_init(options, "points", [])

    def apply_1d(self):
        """
        Applies the background correction filter to a 1D plot.

        """
        if not self.points:
            logger.warning("Background Correction: No points provided.")
            return

        if self.mode == "constant":
            # Use the y-value of the first point as a baseline
            baseline = self.points[0]["y"]
            logger.debug(
                f"Applying constant background correction with value: {baseline}"
            )
            self.new_fig.data[0].y = self.y_axis - baseline
            self._update_title("BG(C)")

        elif self.mode == "linear":
            if len(self.points) < 2:
                logger.warning("Background Correction: Linear mode requires 2 points.")
                return

            p1, p2 = self.points[0], self.points[1]
            x1, y1 = p1["x"], p1["y"]
            x2, y2 = p2["x"], p2["y"]

            if x2 == x1:
                logger.warning(
                    "Background Correction: Linear mode points have same x value."
                )
                m = 0
            else:
                m = (y2 - y1) / (x2 - x1)
            c = y1 - m * x1

            logger.debug(f"Applying linear background correction: y = {m}x + {c}")
            baseline = m * self.x_axis + c
            self.new_fig.data[0].y = self.y_axis - baseline
            self._update_title("BG(L)")

        else:
            logger.error(f"Unknown background correction mode: {self.mode}")
            return

    def apply_2d(self):
        """Subtract a constant, row/column mean, or three-point plane."""
        if not self.points:
            logger.warning("Background Correction 2D: No points provided.")
            return

        z_data = self.z_axis.copy()

        if self.mode == "constant":
            baseline = self.points[0].get("z", 0)
            logger.debug(f"Applying 2D constant BG subtraction: {baseline}")
            z_data = z_data - baseline
            fil_name = "BG(C)"

        elif self.mode == "row_mean":
            # Assume points[0] has 'y' or 'row' index
            # In Plotly heatmaps, y usually maps to row index
            row_idx = self.points[0].get("row_idx")
            if row_idx is None:
                # Fallback: try to find index from y-value
                y_val = self.points[0].get("y")
                row_idx = np.abs(self.y_axis - y_val).argmin()
            logger.debug(f"Applying 2D row mean BG subtraction for row: {row_idx}")
            row_mean = np.nanmean(z_data[row_idx, :])
            z_data = z_data - row_mean
            fil_name = "BG(RM)"

        elif self.mode == "col_mean":
            # Assume points[0] has 'x' or 'col' index
            col_idx = self.points[0].get("col_idx")
            if col_idx is None:
                x_val = self.points[0].get("x")
                col_idx = np.abs(self.x_axis - x_val).argmin()
            logger.debug(
                f"Applying 2D column mean BG subtraction for column: {col_idx}"
            )
            col_mean = np.nanmean(z_data[:, col_idx])
            z_data = z_data - col_mean
            fil_name = "BG(CM)"

        elif self.mode == "plane":
            if len(self.points) < 3:
                logger.warning(
                    "Background Correction 2D: Plane mode requires 3 points."
                )
                return

            # Extract points
            p1, p2, p3 = self.points[:3]
            x_pts = np.array([p1["x"], p2["x"], p3["x"]])
            y_pts = np.array([p1["y"], p2["y"], p3["y"]])
            z_pts = np.array([p1["z"], p2["z"], p3["z"]])

            # Solve for plane z = Ax + By + C
            # Matrix M = [x y 1]
            M = np.column_stack((x_pts, y_pts, np.ones(3)))
            try:
                A, B, C = np.linalg.solve(M, z_pts)
                logger.debug(f"Applying 2D plane BG subtraction: z = {A}x + {B}y + {C}")

                # Create meshgrid for entire heatmap
                X, Y = np.meshgrid(self.x_axis, self.y_axis)
                plane = A * X + B * Y + C
                z_data = z_data - plane
                fil_name = "BG(P)"
            except np.linalg.LinAlgError:
                logger.error(
                    "Background Correction 2D: Points are collinear, cannot fit plane."
                )
                return
        else:
            logger.error(f"Unknown 2D background correction mode: {self.mode}")
            return

        self._hmap_update(z_data, fil_name)


def _tex_name(label: str) -> str:
    # Fall back to the TeX axis title when unit metadata is absent.
    if len(label) > 1 and label.startswith("$") and label.endswith("$"):
        return "{" + label[1:-1] + "}"
    escaped = latex_text(label).replace(" ", r"\ ")
    return rf"\mathrm{{{escaped}}}"


def _signed(value: float) -> str:
    return f"- {abs(value):.3g}" if value < 0 else f"+ {value:.3g}"


ROTATION_META_KEY = "qimchi_rotation"


def _axis_values(axis) -> np.ndarray:
    """Return numeric axis values, falling back to positional indices."""
    try:
        return np.asarray(axis, dtype=float).reshape(-1)
    except (TypeError, ValueError):
        return np.arange(np.size(axis), dtype=float)


def _centre_and_step(values: np.ndarray) -> tuple[float, float]:
    """Return an axis's midpoint value and average step."""
    n = values.size
    if n == 0:
        return 0.0, 1.0
    centre = float(np.interp((n - 1) / 2, np.arange(n), values))
    step = float(values[-1] - values[0]) / (n - 1) if n > 1 else 0.0
    return centre, step if np.isfinite(step) and step != 0 else 1.0


class RotateHeatMap(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize heat-map rotation."""
        super().__init__(figure, num_axes, options)
        self.angle = _safe_init(options, "angle", DEFAULT_ROTA_OPTS["angle"])

    def apply_1d(self):
        """
        Not supported for 1D plots.

        """
        raise NotImplementedError("Rotate HeatMap not supported for 1D plots.")

    def apply_2d(self):
        """
        Applies the rotate heatmap filter to a 2D plot.

        """
        logger.debug(f"Rotating HeatMap by {self.angle} degrees...")

        # Translate the data to the origin and then rotate
        z_data = self.z_axis

        # Rotation matrix
        angle_rad = np.deg2rad(self.angle)
        c, s = np.cos(angle_rad), np.sin(angle_rad)
        rota_mat = np.array([[c, s], [-s, c]])

        # New bounding box after rotation to prevent cropping
        # Thanks: rotate():https://github.com/scipy/scipy/blob/v1.14.1/scipy/ndimage/_interpolation.py#L865-L1001
        img_shape = np.asarray(z_data.shape)
        iy, ix = img_shape
        out_bounds = rota_mat @ [[0, 0, iy, iy], [0, ix, 0, ix]]

        # Shape of the transformed input plane
        out_plane_shape = (np.ptp(out_bounds, axis=1) + 0.5).astype(int)

        # Final output center after rotation
        out_center = rota_mat @ ((out_plane_shape - 1) / 2)
        in_center = (img_shape - 1) / 2
        final_offset = in_center - out_center

        # Use affine_transform to apply the rotation with the calculated offset and output shape
        z_rotated = affine_transform(
            z_data,
            rota_mat,
            offset=final_offset,
            output_shape=tuple(out_plane_shape),
            order=0,  # Nearest neighbor interpolation
            mode="constant",
            cval=np.nan,  # Empty space with np.nan (white)
            prefilter=False,
        )
        # Rotate about the input center while preserving axis spacing.
        x_values = _axis_values(self.x_axis)
        y_values = _axis_values(self.y_axis)
        x_centre, dx = _centre_and_step(x_values)
        y_centre, dy = _centre_and_step(y_values)
        n_rows, n_cols = (int(n) for n in out_plane_shape)
        columns = x_centre + dx * (np.arange(n_cols) - (n_cols - 1) / 2)
        rows = y_centre + dy * (np.arange(n_rows) - (n_rows - 1) / 2)
        self.new_fig.data[0].x = columns
        self.new_fig.data[0].y = rows

        # Build replacement titles from plain labels rather than existing TeX.
        x_name = _tex_name(self.x_definition["label"])
        y_name = _tex_name(self.y_definition["label"])
        unit = ""
        if self.x_definition["unit"] == self.y_definition["unit"]:
            latex_unit = render_unit(self.x_definition["unit"], latex=True)
            unit = rf"\;\left({latex_unit}\right)" if latex_unit else ""
        angle = rf"\;({self.angle}^{{\circ}})"
        self.new_fig["layout"]["xaxis"]["title"]["text"] = (
            rf"${c:.3g}\,{x_name} {_signed(s * dx / dy)}\,{y_name}{unit}{angle}$"
        )
        self.new_fig["layout"]["yaxis"]["title"]["text"] = (
            rf"${-s * dy / dx:.3g}\,{x_name} {_signed(c)}\,{y_name}{unit}{angle}$"
        )

        # Persist the titles so the page does not restore the unswapped values.
        meta = dict(self.new_fig.layout.meta or {})
        definitions = dict(meta.get(UNIT_META_KEY, {}))
        for axis in ("x", "y"):
            if isinstance(definitions.get(axis), dict):
                definitions[axis] = {
                    key: value
                    for key, value in definitions[axis].items()
                    if key not in ("engineering_titles", TITLE_TEMPLATE_KEY)
                }
        if definitions:
            meta[UNIT_META_KEY] = definitions
        # Store the inverse coordinate transform used by LineCut:
        # source index = matrix @ rotated index + offset.
        meta[ROTATION_META_KEY] = {
            "matrix": rota_mat.tolist(),
            "offset": [float(v) for v in final_offset],
            "columns": {"start": float(columns[0]), "step": dx},
            "rows": {"start": float(rows[0]), "step": dy},
            "x": x_values.tolist(),
            "y": y_values.tolist(),
        }
        self.new_fig.update_layout(meta=meta)

        # Update the figure
        self._hmap_update(z_rotated, fil=f"Rot({self.angle}°)")


class RInCorrection(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """
        Correct inline-resistor voltage drop and resample onto a shared grid.


        Uses ``V_S = V_b - I * R_in``, with the heat-map values as current. Each
        sweep is resampled to a shared V_S grid; out-of-range values remain empty.
        """

        super().__init__(figure, num_axes, options)
        defaults = DEFAULT_R_IN_CORRECTION_OPTS
        self.r_in = float(_safe_init(options, "r_in", defaults["r_in"]) or 0.0)
        self.r_in_unit = str(_safe_init(options, "r_in_unit", defaults["r_in_unit"]))
        self.bias_axis = str(_safe_init(options, "bias_axis", defaults["bias_axis"]))

    def apply_1d(self):
        raise NotImplementedError("R_in correction is only available for heat maps.")

    def apply_2d(self):
        along_x = self.bias_axis != "y"
        bias = _axis_values(self.x_axis if along_x else self.y_axis)
        definition = self.x_definition if along_x else self.y_definition

        # Normalize bias sweeps to rows for resampling.
        current = np.asarray(self.z_axis, dtype=float)
        lines = current if along_x else current.T

        bias_scale = parse_unit(definition["unit"]).scale or 1.0
        current_scale = parse_unit(self.z_definition["unit"]).scale or 1.0
        ohms = self.r_in * _RESISTANCE_UNITS.get(self.r_in_unit, 1.0)
        drop = lines * current_scale * ohms / bias_scale
        sample_bias = bias[np.newaxis, :] - drop

        finite = np.isfinite(sample_bias) & np.isfinite(lines)
        if not finite.any():
            raise ValueError("R_in correction needs measured points.")

        grid = np.linspace(
            np.min(sample_bias[finite]), np.max(sample_bias[finite]), bias.size
        )
        resampled = np.full((lines.shape[0], grid.size), np.nan)
        for index, (line_bias, line_values, keep) in enumerate(
            zip(sample_bias, lines, finite)
        ):
            if keep.sum() < 2:
                continue
            order = np.argsort(line_bias[keep])
            xs = line_bias[keep][order]
            resampled[index] = np.interp(
                grid, xs, line_values[keep][order], left=np.nan, right=np.nan
            )

        z_data = resampled if along_x else resampled.T
        if along_x:
            self.new_fig.data[0].x = grid
        else:
            self.new_fig.data[0].y = grid
        self._hmap_update(z_data, fil="R_in correction")
        set_figure_axis_definition(
            self.new_fig,
            "x" if along_x else "y",
            axis_definition("Sample bias", definition["unit"]),
        )


def _sorted_and_even(
    values: np.ndarray, data: np.ndarray, axis: int
) -> tuple[np.ndarray, np.ndarray, bool] | None:
    """
    Sort along ``axis`` and resample uneven steps onto a regular grid.

    Return ``None`` if the axis repeats a value and cannot form a one-dimensional grid.

    """
    order = np.argsort(values, kind="stable")
    values = values[order]
    data = np.take(data, order, axis=axis)
    steps = np.diff(values)
    step = float(np.median(steps))
    if step <= 0 or np.any(steps <= 0):
        return None
    if not np.any(np.abs(steps - step) > 0.01 * step):
        return values, data, False
    grid = np.linspace(values[0], values[-1], values.size)
    resampled = np.apply_along_axis(
        lambda line: np.interp(grid, values, line), axis, data
    )
    return grid, resampled, True


def _filled(z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Fill unmeasured points with the mean, returning the filled map and its gaps."""
    missing = ~np.isfinite(z)
    if missing.any():
        z = np.where(missing, np.nanmean(z), z)
    return z, missing


def _measured_block(z: np.ndarray) -> tuple[np.ndarray, tuple[slice, slice]] | None:
    """
    Return the measured block, filling internal gaps from the nearest point.

    Cropping prevents the unmeasured part of a live map from creating a false
    edge at the newest line.

    """
    finite = np.isfinite(z)
    rows = np.flatnonzero(finite.any(axis=1))
    cols = np.flatnonzero(finite.any(axis=0))
    if rows.size == 0:
        return None
    block = (slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1))
    values = z[block]
    gaps = ~np.isfinite(values)
    if gaps.any():
        from scipy.ndimage import distance_transform_edt

        _, (near_rows, near_cols) = distance_transform_edt(gaps, return_indices=True)
        values = values[near_rows, near_cols]
    return values, block


def _placed(
    values: np.ndarray, block: tuple[slice, slice], z: np.ndarray
) -> np.ndarray:
    """Place a filtered block in an array shaped like ``z``, leaving gaps unmeasured."""
    result = np.full(z.shape, np.nan)
    result[block] = values
    result[~np.isfinite(z)] = np.nan
    return result


def _window(kind: str, n: int) -> np.ndarray:
    return np.hanning(n) if kind == "hann" else np.ones(n)


def _amplitude_spectrum(
    data: np.ndarray, step: float, axis: int, window: str, remove_mean: bool
) -> tuple[np.ndarray, np.ndarray]:
    """Return a one-sided spectrum scaled to preserve a sine wave's amplitude."""
    data = np.moveaxis(data, axis, -1)
    n = data.shape[-1]
    if remove_mean:
        data = data - data.mean(axis=-1, keepdims=True)
    weights = _window(window, n)
    spectrum = np.abs(np.fft.rfft(data * weights, axis=-1)) * 2 / weights.sum()
    # The zero and Nyquist frequencies have no mirror image to fold in.
    spectrum[..., 0] /= 2
    if n % 2 == 0:
        spectrum[..., -1] /= 2
    return np.fft.rfftfreq(n, d=step), np.moveaxis(spectrum, -1, axis)


def _sobel_steps(z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return Sobel gradients along x and y as changes per grid step."""
    from scipy.ndimage import sobel

    # The kernel spans two steps and weights its rows 1, 2, 1, so it counts 8 per step.
    return sobel(z, axis=1, mode="nearest") / 8, sobel(z, axis=0, mode="nearest") / 8


def _line_direction(jxx, jxy, jyy):
    """Calculate line directions in radians from the structure-tensor terms."""
    across = 0.5 * np.arctan2(2 * jxy, jxx - jyy)
    # Lines run at right angles to the strongest change.
    return (across + np.pi) % np.pi - np.pi / 2


def _dominant_direction(
    angles: np.ndarray, weights: np.ndarray, bin_degrees: float = 1.0
) -> float | None:
    """Return the dominant direction, treating angles 180 deg apart as equivalent."""
    keep = np.isfinite(angles) & np.isfinite(weights) & (weights > 0)
    if not keep.any():
        return None
    angles, weights = angles[keep], weights[keep]
    bins = int(round(180 / bin_degrees))
    index = np.floor((angles + np.pi / 2) / np.pi * bins).astype(int) % bins
    histogram = np.bincount(index, weights=weights, minlength=bins)
    # Smooth around the circle, so a line split across two bins still wins.
    histogram = histogram + np.roll(histogram, 1) + np.roll(histogram, -1)
    if histogram.max() < DIRECTION_PROMINENCE * histogram.mean():
        return None
    peak = (np.argmax(histogram) + 0.5) / bins * np.pi - np.pi / 2
    # Refine with the weighted mean of the directions near the peak.
    offset = (angles - peak + np.pi / 2) % np.pi - np.pi / 2
    near = np.abs(offset) <= np.deg2rad(5 * bin_degrees)
    return float(peak + np.average(offset[near], weights=weights[near]))


def _centered_points(shape: tuple[int, int]) -> tuple[np.ndarray, np.ndarray, int]:
    """Return each point's column and row offsets from the image center and the largest offset."""
    ny, nx = shape
    rows, cols = np.indices(shape)
    half = int(np.ceil(np.hypot(nx, ny) / 2))
    return (cols - (nx - 1) / 2).ravel(), (rows - (ny - 1) / 2).ravel(), half


def _line_sums(
    i: np.ndarray, j: np.ndarray, weights: np.ndarray, angles: np.ndarray, half: int
) -> np.ndarray:
    """Sum the weights at ``(i, j)`` by line direction and offset."""
    sinogram = np.empty((2 * half + 1, angles.size))
    for k, angle in enumerate(angles):
        distance = -i * np.sin(angle) + j * np.cos(angle)
        bins = np.rint(distance).astype(int) + half
        sinogram[:, k] = np.bincount(bins, weights=weights, minlength=2 * half + 1)
    return sinogram


def _radon(image: np.ndarray, angles: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """
    Sum ``image`` along straight lines at each direction in ``angles``.

    Row ``r`` of the result holds the lines whose signed distance from the
    image center, in grid steps, is ``offsets[r]``.

    """
    i, j, half = _centered_points(image.shape)
    return np.arange(-half, half + 1), _line_sums(i, j, image.ravel(), angles, half)


def _line_means(sums: np.ndarray, counts: np.ndarray, shortest: np.ndarray):
    """Average along each line that crosses at least ``shortest`` measured points."""
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where((counts >= shortest) & (counts > 0), sums / counts, np.nan)


def _strongest_lines(
    image: np.ndarray, measured: np.ndarray, angles: np.ndarray, count: int
) -> list[tuple[float, float]]:
    """
    Return up to ``count`` lines as ``(direction, offset)`` pairs, strongest first.

    After selecting a line, remove its points before finding the next one so a
    broad band cannot be detected again at another angle.

    """
    i, j, half = _centered_points(image.shape)
    values, weights = image.ravel().copy(), measured.ravel().astype(float)
    sums = _line_sums(i, j, values, angles, half)
    counts = _line_sums(i, j, weights, angles, half)
    shortest = RADON_MIN_LENGTH * counts.max(axis=0, keepdims=True)
    found: list[tuple[float, float]] = []
    strongest = None
    for _ in range(count):
        score = np.nan_to_num(np.abs(_line_means(sums, counts, shortest)))
        row, col = np.unravel_index(np.argmax(score), score.shape)
        peak = score[row, col]
        if not peak > 0 or (strongest is not None and peak < RADON_WEAKEST * strongest):
            break
        strongest = strongest or peak
        angle, offset = float(angles[col]), float(row - half)
        found.append((angle, offset))
        # Remove the full detected band before searching for another line.
        column = score[:, col]
        low, high = row, row
        while low > 0 and column[low - 1] >= RADON_WEAKEST * peak:
            low -= 1
        while high < column.size - 1 and column[high + 1] >= RADON_WEAKEST * peak:
            high += 1
        width = max(row - low, high - row) + 1
        distance = -i * np.sin(angle) + j * np.cos(angle)
        strip = (np.abs(distance - offset) <= width) & (weights > 0)
        sums -= _line_sums(i[strip], j[strip], values[strip], angles, half)
        counts -= _line_sums(i[strip], j[strip], weights[strip], angles, half)
        values[strip] = weights[strip] = 0
    return found


def _clip_to_grid(
    point: np.ndarray, direction: np.ndarray, nx: int, ny: int
) -> tuple[np.ndarray, np.ndarray] | None:
    """Return where a line through ``point`` enters and leaves the grid bounds."""
    t_low, t_high = -np.inf, np.inf
    for p, d, upper in (
        (point[0], direction[0], nx - 1),
        (point[1], direction[1], ny - 1),
    ):
        if abs(d) < 1e-12:
            if p < 0 or p > upper:
                return None
            continue
        t0, t1 = sorted(((0 - p) / d, (upper - p) / d))
        t_low, t_high = max(t_low, t0), min(t_high, t1)
    if not t_low < t_high:
        return None
    return point + t_low * direction, point + t_high * direction


class _ImageFilter(Filter):
    """Shared helpers for filters that treat a heat map as an image."""

    detected_color = "#d6247c"

    def apply_1d(self):
        raise NotImplementedError(f"{self._name} is only available for heat maps.")

    def _grid_axes(self) -> tuple[np.ndarray, np.ndarray]:
        return np.asarray(self.x_axis, dtype=float), np.asarray(
            self.y_axis, dtype=float
        )

    def _axis_signs(self) -> tuple[float, float]:
        """Return -1 for each axis swept from high to low, otherwise 1."""
        x, y = self._grid_axes()

        def sign(values: np.ndarray) -> float:
            values = values[np.isfinite(values)]
            return -1.0 if values.size > 1 and values[-1] < values[0] else 1.0

        return sign(x), sign(y)

    def _to_data(self, i: float, j: float) -> tuple[float, float]:
        """Map grid indices to the heat map's x and y values."""
        x, y = self._grid_axes()
        return (
            float(np.interp(i, np.arange(x.size), x)),
            float(np.interp(j, np.arange(y.size), y)),
        )

    def _slope(self, start: np.ndarray, end: np.ndarray) -> str:
        """Format the data slope of the segment between two grid points."""
        x0, y0 = self._to_data(*start)
        x1, y1 = self._to_data(*end)
        if abs(x1 - x0) <= 1e-12 * max(abs(x0), abs(x1), 1.0):
            return "vertical"
        # Keep the units as the axes show them, e.g. 0.5 mV/V.
        number = f"{(y1 - y0) / (x1 - x0):.3g}"
        y_unit, x_unit = self.y_definition["unit"], self.x_definition["unit"]
        if y_unit and x_unit:
            return f"{number} {y_unit}/{x_unit}"
        if x_unit:
            return f"{number} {render_unit(inverse_unit(x_unit))}"
        return f"{number} {y_unit}".strip()

    def _report(self, lines: list[str]) -> None:
        self.new_fig.add_annotation(
            x=0.98,
            y=0.98,
            xref="paper",
            yref="paper",
            xanchor="right",
            yanchor="top",
            align="left",
            name=DETECTED_LINES_ANNOTATION_NAME,
            text="<br>".join(lines),
            showarrow=False,
            font=dict(size=13, color=self.detected_color),
            bgcolor="white",
        )

    def _mark_new_axes(self) -> None:
        """Record that x and y no longer map to the measurement's coordinates."""
        meta = dict(self.new_fig.layout.meta or {})
        meta[NEW_AXES_META_KEY] = True
        meta.pop(ROTATION_META_KEY, None)
        self.new_fig.update_layout(meta=meta)


class FourierTransform(_ImageFilter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize an amplitude spectrum along one or both axes."""
        super().__init__(figure, num_axes, options)
        self.axis = _safe_init(options, "axis", DEFAULT_FFT_OPTS["axis"])
        self.window = _safe_init(options, "window", DEFAULT_FFT_OPTS["window"])
        self.remove_mean = bool(
            _safe_init(options, "remove_mean", DEFAULT_FFT_OPTS["remove_mean"])
        )

    @staticmethod
    def _frequency(definition: dict[str, str]) -> dict[str, str]:
        return axis_definition(
            f"Frequency along {definition['label']}",
            render_unit(inverse_unit(definition["unit"])),
        )

    @staticmethod
    def _amplitude(definition: dict[str, str]) -> dict[str, str]:
        return axis_definition(f"{definition['label']} amplitude", definition["unit"])

    def _even(self, values, data, axis, definition) -> tuple | None:
        """Sort and evenly space one axis, warning when it cannot be used."""
        if values.size < 4:
            self.warnings.append(
                f"The FFT needs at least four points along {definition['label']}, "
                "so it is not applied yet."
            )
            return None
        result = _sorted_and_even(values, data, axis)
        if result is None:
            self.warnings.append(
                f"The FFT needs unique values along {definition['label']}, "
                "but some values repeat, so the filter was skipped."
            )
            return None
        if result[2]:
            self.warnings.append(
                f"The steps along {definition['label']} are uneven, so the data "
                "was resampled onto an even grid for the FFT."
            )
        return result

    def apply_1d(self):
        x, y = self._grid_axes()
        keep = np.isfinite(x) & np.isfinite(y)
        even = self._even(x[keep], y[keep], 0, self.x_definition)
        if even is None:
            return
        x, y, _ = even
        frequencies, amplitude = _amplitude_spectrum(
            y, x[1] - x[0], 0, self.window, self.remove_mean
        )
        self.new_fig.data[0].x = frequencies
        self.new_fig.data[0].y = amplitude
        set_figure_axis_definition(
            self.new_fig, "x", self._frequency(self.x_definition)
        )
        set_figure_axis_definition(
            self.new_fig, "y", self._amplitude(self.y_definition)
        )
        self._mark_new_axes()

    def apply_2d(self):
        along = {"x": ("x",), "y": ("y",)}.get(self.axis, ("x", "y"))
        for axis in along:
            if figure_axis_is_dependent(self.figure, axis):
                label = (self.x_definition if axis == "x" else self.y_definition)[
                    "label"
                ]
                self.warnings.append(
                    f"The FFT requires a swept axis; '{label}' is measured data, "
                    "so the filter was skipped."
                )
                return

        x, y = self._grid_axes()
        z = np.asarray(self.z_axis, dtype=float)
        # Leave out lines a live measurement has not reached yet.
        rows = np.isfinite(z).any(axis=1)
        cols = np.isfinite(z).any(axis=0)
        z, x, y = z[np.ix_(rows, cols)], x[cols], y[rows]
        z, missing = _filled(z)

        if "x" in along:
            even = self._even(x, z, 1, self.x_definition)
            if even is None:
                return
            x, z, _ = even
        if "y" in along:
            even = self._even(y, z, 0, self.y_definition)
            if even is None:
                return
            y, z, _ = even
        if missing.any():
            self.warnings.append(
                f"{int(missing.sum())} unmeasured points were filled with the mean "
                "for the FFT."
            )

        if along == ("x",):
            x, z = _amplitude_spectrum(z, x[1] - x[0], 1, self.window, self.remove_mean)
        elif along == ("y",):
            y, z = _amplitude_spectrum(z, y[1] - y[0], 0, self.window, self.remove_mean)
        else:
            if self.remove_mean:
                z = z - z.mean()
            weights = np.outer(
                _window(self.window, y.size), _window(self.window, x.size)
            )
            spectrum = np.abs(np.fft.fft2(z * weights)) * 2 / weights.sum()
            # Only points that are their own mirror image keep their whole height.
            for row in {0, z.shape[0] // 2 if z.shape[0] % 2 == 0 else 0}:
                for col in {0, z.shape[1] // 2 if z.shape[1] % 2 == 0 else 0}:
                    spectrum[row, col] /= 2
            z = np.fft.fftshift(spectrum)
            x = np.fft.fftshift(np.fft.fftfreq(x.size, d=x[1] - x[0]))
            y = np.fft.fftshift(np.fft.fftfreq(y.size, d=y[1] - y[0]))

        self.new_fig.data[0].x = x
        self.new_fig.data[0].y = y
        for axis in along:
            definition = self.x_definition if axis == "x" else self.y_definition
            set_figure_axis_definition(self.new_fig, axis, self._frequency(definition))
        self._hmap_update(z, fil="FFT", definition=self._amplitude(self.z_definition))
        self._mark_new_axes()


def _butterworth(
    data: np.ndarray, axis: int, kind: str, cutoff: float, order: int
) -> np.ndarray:
    """Filter forwards and backwards along ``axis``, so features do not shift."""
    from scipy.signal import butter, sosfiltfilt

    sos = butter(order, cutoff, btype=kind, output="sos")
    padlen = min(3 * (2 * len(sos) + 1), data.shape[axis] - 1)
    return sosfiltfilt(sos, data, axis=axis, padlen=padlen)


def _evenly_stepped(values: np.ndarray) -> bool:
    steps = np.diff(np.asarray(values, dtype=float))
    step = np.median(steps)
    return bool(step != 0 and np.all(np.abs(steps - step) <= 0.01 * abs(step)))


class Butterworth(Filter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize a Butterworth low- or high-pass filter."""
        super().__init__(figure, num_axes, options)
        opts = DEFAULT_BUTTERWORTH_OPTS
        self.kind = (
            "highpass"
            if _safe_init(options, "kind", opts["kind"]) == "highpass"
            else "lowpass"
        )
        self.cutoff = min(
            0.999, max(0.001, float(_safe_init(options, "cutoff", opts["cutoff"])))
        )
        self.order = min(10, max(1, int(_safe_init(options, "order", opts["order"]))))
        self.axis = _safe_init(options, "axis", opts["axis"])

    def _usable(self, values: np.ndarray, size: int, definition: dict) -> bool:
        if size < 4:
            self.warnings.append(
                f"The Butterworth filter needs at least four points along "
                f"{definition['label']}, so it is not applied yet."
            )
            return False
        if not _evenly_stepped(values):
            self.warnings.append(
                f"The steps along {definition['label']} are uneven, and the "
                "Butterworth filter treats them as even."
            )
        return True

    def apply_1d(self):
        y = np.asarray(self.y_axis, dtype=float)
        measured = np.isfinite(y)
        if not self._usable(self.x_axis, int(measured.sum()), self.x_definition):
            return
        points = np.arange(y.size)
        filled = np.interp(points, points[measured], y[measured])
        smoothed = _butterworth(filled, 0, self.kind, self.cutoff, self.order)
        smoothed[~measured] = np.nan
        self.new_fig.data[0].y = smoothed

    def apply_2d(self):
        along = {"x": ("x",), "y": ("y",)}.get(self.axis, ("x", "y"))
        for axis in along:
            if figure_axis_is_dependent(self.figure, axis):
                label = (self.x_definition if axis == "x" else self.y_definition)[
                    "label"
                ]
                self.warnings.append(
                    f"The Butterworth filter requires a swept axis; '{label}' is "
                    "measured data, so the filter was skipped."
                )
                return
        original = np.asarray(self.z_axis, dtype=float)
        measured = _measured_block(original)
        if measured is None:
            return
        z, block = measured
        for axis in along:
            values, definition = (
                (np.asarray(self.x_axis)[block[1]], self.x_definition)
                if axis == "x"
                else (np.asarray(self.y_axis)[block[0]], self.y_definition)
            )
            array_axis = 1 if axis == "x" else 0
            if not self._usable(values, z.shape[array_axis], definition):
                return
            z = _butterworth(z, array_axis, self.kind, self.cutoff, self.order)
        self._hmap_update(_placed(z, block, original), fil="Butterworth")


class SobelEdges(_ImageFilter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize Sobel edge detection."""
        super().__init__(figure, num_axes, options)
        self.direction = _safe_init(
            options, "direction", DEFAULT_SOBEL_OPTS["direction"]
        )

    def apply_2d(self):
        original = np.asarray(self.z_axis, dtype=float)
        measured = _measured_block(original)
        if measured is None:
            return
        z, block = measured
        along_x, along_y = _sobel_steps(z)
        x_sign, y_sign = self._axis_signs()
        along_x, along_y = along_x * x_sign, along_y * y_sign
        label = self.z_definition["label"]
        match self.direction:
            case "x":
                edges = along_x
                label = f"Change in {label} per step along {self.x_definition['label']}"
            case "y":
                edges = along_y
                label = f"Change in {label} per step along {self.y_definition['label']}"
            case _:
                edges = np.hypot(along_x, along_y)
                label = f"Edge strength of {label}"
        self._hmap_update(
            _placed(edges, block, original),
            fil="Sobel",
            definition=axis_definition(label, self.z_definition["unit"]),
        )


class StructureTensor(_ImageFilter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize local line-direction estimation."""
        super().__init__(figure, num_axes, options)
        self.show = _safe_init(options, "show", DEFAULT_STRUCTURE_TENSOR_OPTS["show"])
        self.sigma = float(
            _safe_init(options, "sigma", DEFAULT_STRUCTURE_TENSOR_OPTS["sigma"])
        )

    def _y_step_against_x_step(self) -> tuple[float, bool]:
        """
        Return the y-to-x grid-step ratio and whether it uses data coordinates.

        Compatible units, such as V and mV, allow angles to use data coordinates.
        Otherwise, normalize each axis by its span as on a square plot.

        """
        x, y = self._grid_axes()
        x, y = x[np.isfinite(x)], y[np.isfinite(y)]
        if x.size < 2 or y.size < 2 or x[-1] == x[0] or y[-1] == y[0]:
            return 1.0, False
        dx = (x[-1] - x[0]) / (x.size - 1)
        dy = (y[-1] - y[0]) / (y.size - 1)
        ratio = divide_units(self.y_definition["unit"], self.x_definition["unit"])
        if ratio.is_dimensionless:
            return dy * ratio.scale / dx, True
        return (dy / abs(y[-1] - y[0])) / (dx / abs(x[-1] - x[0])), False

    def apply_2d(self):
        from scipy.ndimage import gaussian_filter

        original = np.asarray(self.z_axis, dtype=float)
        measured = _measured_block(original)
        if measured is None:
            return
        z, block = measured
        missing = ~np.isfinite(original[block])
        along_x, along_y = _sobel_steps(z)
        sigma = max(0.5, self.sigma)
        products = (along_x * along_x, along_x * along_y, along_y * along_y)
        jxx, jxy, jyy = (gaussian_filter(p, sigma) for p in products)
        energy = jxx + jyy
        flat = (
            ~(energy > 1e-6 * np.max(energy))
            if np.max(energy) > 0
            else np.ones_like(z, bool)
        )
        with np.errstate(all="ignore"):
            coherence = np.sqrt((jxx - jyy) ** 2 + 4 * jxy**2) / energy
        coherence[flat] = np.nan

        direction = _line_direction(jxx, jxy, jyy)
        lined = ~missing & ~flat & (coherence >= MIN_COHERENCE)
        if self.show == "coherence":
            result = coherence
            definition = axis_definition(
                f"Line strength in {self.z_definition['label']}"
            )
        else:
            stretch, in_data_units = self._y_step_against_x_step()
            with np.errstate(all="ignore"):
                result = np.degrees(np.arctan(np.tan(direction) * stretch))
            result[~lined] = np.nan
            definition = axis_definition(
                "Line direction"
                if in_data_units
                else "Line direction on a square plot",
                "°",
            )
        self._hmap_update(
            _placed(result, block, original),
            fil="Structure tensor",
            definition=definition,
        )

        # With several lines, report the most common direction rather than an average.
        angle = _dominant_direction(direction[lined], (coherence * energy)[lined])
        if angle is None:
            self._report(["No clear line direction"])
            return
        centre = np.array(
            [
                block[1].start + (z.shape[1] - 1) / 2,
                block[0].start + (z.shape[0] - 1) / 2,
            ]
        )
        step = np.array([np.cos(angle), np.sin(angle)])
        self._report(
            [f"Main line direction: slope {self._slope(centre, centre + step)}"]
        )


class RadonLines(_ImageFilter):
    def __init__(self, figure: dict, num_axes: int, options: dict = None) -> None:
        """Initialize straight-line detection with the Radon transform."""
        super().__init__(figure, num_axes, options)
        self.show = _safe_init(options, "show", DEFAULT_RADON_OPTS["show"])
        self.lines = int(_safe_init(options, "lines", DEFAULT_RADON_OPTS["lines"]))

    def apply_2d(self):
        z = np.asarray(self.z_axis, dtype=float)
        measured = np.isfinite(z)
        if not measured.any() or min(z.shape) < 4:
            return
        from scipy.ndimage import binary_erosion

        inner = binary_erosion(measured, iterations=RADON_EDGE_STEPS, border_value=1)
        if inner.any():
            measured = inner
        # Subtracting the median leaves sparse features, such as lines, on a zero background.
        z = np.where(measured, z - np.median(z[measured]), 0.0)
        # Cost scales with pixels times angles, so average large maps in blocks.
        factor = max(1, math.ceil(max(z.shape) / RADON_MAX_SIDE))
        ny, nx = (n // factor for n in z.shape)

        def blocks(values: np.ndarray) -> np.ndarray:
            trimmed = values[: ny * factor, : nx * factor]
            return trimmed.reshape(ny, factor, nx, factor).mean(axis=(1, 3))

        image, weights = blocks(z), blocks(measured.astype(float))
        angles = np.deg2rad(np.arange(0, 180, RADON_ANGLE_STEP))

        if self.show == "sinogram":
            # Score each line by its average, so long lines through background and
            # short ones across a corner of the map do not win on length alone.
            offsets, sums = _radon(image, angles)
            _, counts = _radon(weights, angles)
            sinogram = _line_means(
                sums, counts, RADON_MIN_LENGTH * counts.max(axis=0, keepdims=True)
            )
            self.new_fig.data[0].x = np.degrees(angles)
            self.new_fig.data[0].y = offsets * factor
            set_figure_axis_definition(
                self.new_fig, "x", axis_definition("Line direction", "°")
            )
            set_figure_axis_definition(
                self.new_fig,
                "y",
                axis_definition("Offset from the center in grid steps"),
            )
            self._hmap_update(
                sinogram,
                fil="Radon",
                definition=axis_definition(
                    f"Mean of {self.z_definition['label']} along the line",
                    self.z_definition["unit"],
                ),
            )
            self._mark_new_axes()
            return

        centre = np.array([(nx - 1) / 2, (ny - 1) / 2])
        report = []
        shapes = list(self.new_fig.layout.shapes or [])
        found = []
        for angle, offset in _strongest_lines(
            image, weights, angles, max(1, min(self.lines, 5))
        ):
            direction = np.array([np.cos(angle), np.sin(angle)])
            normal = np.array([-np.sin(angle), np.cos(angle)])
            # Back from averaged blocks to the heat map's own grid.
            point = (centre + offset * normal) * factor + (factor - 1) / 2
            ends = _clip_to_grid(point, direction, z.shape[1], z.shape[0])
            if ends is not None:
                found.append(ends)

        for number, ends in enumerate(found, 1):
            (x0, y0), (x1, y1) = (self._to_data(*end) for end in ends)
            shapes.append(
                dict(
                    type="line",
                    xref="x",
                    yref="y",
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    name=f"{DETECTED_LINE_SHAPE_NAME}-{number}",
                    line=dict(color=self.detected_color, width=2, dash="dash"),
                )
            )
            label_x, label_y = self._to_data(*(ends[0] + 0.15 * (ends[1] - ends[0])))
            self.new_fig.add_annotation(
                x=label_x,
                y=label_y,
                xref="x",
                yref="y",
                name=f"{DETECTED_LINE_SHAPE_NAME}-{number}",
                text=str(number),
                showarrow=False,
                font=dict(size=12, color=self.detected_color),
                bgcolor="white",
            )
            report.append(f"Line {number}: slope {self._slope(*ends)}")
        self.new_fig.update_layout(shapes=shapes)
        if report:
            self._report(report)
        else:
            self.warnings.append("No straight lines were found in this heat map.")


# These filters require an ordered, evenly sampled x sweep.
_NEEDS_A_SWEPT_X = {
    "diff": "a derivative",
    "fft": "an FFT",
    "butterworth": "a Butterworth filter",
    "savgol": "smoothing",
    "sma": "a moving average",
    "polyfit": "a fit",
}


def _refused_on_a_measured_axis(fil: str, fig: dict, fig_num_axes: int) -> str | None:
    """Explain why a filter cannot use the figure's measured x axis."""
    if fig_num_axes != 1 or fil not in _NEEDS_A_SWEPT_X:
        return None
    if not figure_axis_is_dependent(fig, "x"):
        return None
    variable = (
        fig.get("layout", {})
        .get("meta", {})
        .get("qimchi_axes", {})
        .get("x", {})
        .get("variable", "the x axis")
    )
    return (
        f"{_NEEDS_A_SWEPT_X[fil][:1].upper()}{_NEEDS_A_SWEPT_X[fil][1:]} requires a swept x axis; "
        f"'{variable}' is measured data, so the filter was skipped"
    )


def apply_filters(
    filters_order: list,
    filters_opts: dict,
    fig: dict,
    fig_num_axes: int,
) -> dict:
    """
    Apply the requested filters to a figure in order.

    Args:
        filters_order (list): List of filters to apply, in order.
        filters_opts (dict): Dict of filters to apply, with corresponding options.
        fig (dict): Dict representation of a Figure object to apply filters to.
        fig_num_axes (int): Number of axes in the figure. Only to tell the LinePlot and HeatMap apart.

    Returns:
        dict: Filtered figure dict.

    """
    logger.debug("apply_filters called with filters_order: %s", filters_order)
    logger.debug("apply_filters filters_opts: %s", filters_opts)

    filt_fig = None
    if filt_fig is None and not filters_order:
        # If no filters were applied, return the original figure
        logger.debug("No filters were applied.")
        return fig

    fig_tmp = deepcopy(fig)
    all_warnings = []
    for fil in filters_order:
        refusal = _refused_on_a_measured_axis(fil, fig, fig_num_axes)
        if refusal:
            logger.info("apply_filters | %s", refusal)
            all_warnings.append(refusal)
            continue

        # `filter_opts` is a nested dict. Get the required dict and then pass it
        opts = filters_opts[fil]
        logger.debug(f"apply_filters | Filter: {fil} | Options: {opts}")
        match fil:
            case "flip":
                logger.debug("apply_filters | Applying `Flip` filter...")
                filt_obj = FlipHeatMap(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "diff":
                logger.debug("apply_filters | Applying `Differentiate` (1D) filter...")
                filt_obj = Differentiate(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)
            case "diff_x":
                logger.debug(
                    "apply_filters | Applying `Differentiate` (2D - x) filter..."
                )
                filt_obj = Differentiate(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply(twod_axis=0)
                all_warnings.extend(filter_warnings)
            case "diff_y":
                logger.debug(
                    "apply_filters | Applying `Differentiate` (2D - y) filter..."
                )
                filt_obj = Differentiate(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply(twod_axis=1)
                all_warnings.extend(filter_warnings)

            case "transform":
                logger.debug("apply_filters | Applying user scale...")
                filt_obj = Scale(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "savgol":
                logger.debug("apply_filters | Applying `Smooth` filter...")
                filt_obj = Smooth(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "sma":
                logger.debug(
                    "apply_filters | Applying `Simple Moving Average` filter..."
                )
                filt_obj = SimpleMovingAverage(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "normalize":
                logger.debug("apply_filters | Applying `Normalize` filter...")
                filt_obj = Normalize(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "gamma_corr":
                logger.debug("apply_filters | Applying `Gamma Correction` filter...")
                filt_obj = GammaCorrection(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "log_corr":
                logger.debug(
                    "apply_filters | Applying `Logarithmic Correction` filter..."
                )
                filt_obj = LogCorrection(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "sig_corr":
                logger.debug("apply_filters | Applying `Sigmoid Correction` filter...")
                filt_obj = SigmoidCorrection(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "rescale_intensity":
                logger.debug("apply_filters | Applying `Rescale Intensity` filter...")
                filt_obj = RescaleIntensity(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "log_scale":
                logger.debug("apply_filters | Applying `Logarithmic Scaling` filter...")
                filt_obj = LogScale(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "r_in_correction":
                logger.debug("apply_filters | Applying `R_in Correction` filter...")
                filt_obj = RInCorrection(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "fft":
                filt_obj = FourierTransform(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "butterworth":
                filt_obj = Butterworth(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "sobel":
                filt_obj = SobelEdges(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "radon":
                filt_obj = RadonLines(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "structure_tensor":
                filt_obj = StructureTensor(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "rotate":
                logger.debug("apply_filters | Applying `Rotate HeatMap` filter...")
                filt_obj = RotateHeatMap(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case "polyfit":
                logger.debug("apply_filters | Applying `Polynomial Fitting` filter...")
                filt_obj = PolyFit(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case (
                "bg_corr_constant"
                | "bg_corr_linear"
                | "bg_corr_row_mean"
                | "bg_corr_col_mean"
                | "bg_corr_plane"
            ):
                logger.debug(
                    f"apply_filters | Applying `Background Correction` filter ({fil})..."
                )
                opts["mode"] = fil.replace("bg_corr_", "")
                filt_obj = BackgroundCorrection(fig_tmp, fig_num_axes, opts)
                filt_fig, filter_warnings = filt_obj.apply()
                all_warnings.extend(filter_warnings)

            case _:
                err = f"No definition for Filter {fil} was found."
                logger.error(err)
                raise ValueError(err)

        logger.debug(f"apply_filters | {fil} applied.")
        fig_tmp = filt_fig

    # Return the original figure if every filter was refused.
    return (fig if filt_fig is None else filt_fig), list(set(all_warnings))


def _generate_plot_json_for_transform(
    *,
    fpath: str,
    indeps: list[str],
    deps: list[str],
    plot_type: str,
    slider: dict,
    filters_order: list[str],
    filters_opts: dict,
    swap_xy: bool,
    cut: dict | None = None,
    dataset: xr.Dataset | None = None,
) -> tuple[dict, list[str]]:
    """Generate a plot JSON from canonical plot context + transform settings."""
    from .data_loader import load_dataset_sync
    from .plots import create_heat_maps, create_line_plots

    if dataset is None:
        dataset = load_dataset_sync(fpath)
    logger.debug(f"Loaded dataset with dims: {list(dataset.dims)}")

    effective_indeps = list(indeps)

    effective_filters_order = list(filters_order)
    effective_filters_opts = deepcopy(filters_opts)

    if plot_type == "LinePlot":
        plots_data = create_line_plots(
            datasets=[dataset],
            fpaths=[fpath],
            indeps=effective_indeps,
            deps=deps,
            slider=slider,
            cut=cut,
        )
    elif plot_type == "HeatMap":
        plots_data = create_heat_maps(
            datasets=[dataset],
            fpaths=[fpath],
            indeps=effective_indeps,
            deps=deps,
            slider=slider,
            swap_xy=swap_xy,
        )
    else:
        raise HTTPException(
            status_code=400, detail=f"Unsupported plot type: {plot_type}"
        )

    if not plots_data:
        raise HTTPException(status_code=500, detail="Failed to generate plot data")

    plot_json = plots_data[0]["plotJson"]

    warnings = []
    if effective_filters_order:
        num_axes = 2 if plot_type == "HeatMap" else 1
        plot_json, warnings = apply_filters(
            filters_order=effective_filters_order,
            filters_opts=effective_filters_opts,
            fig=plot_json,
            fig_num_axes=num_axes,
        )

    return plot_json, warnings


def _transform_plot(options: dict) -> tuple[dict, list[str]]:
    plot_json, warnings = _generate_plot_json_for_transform(**options)
    return sanitize_for_json(plot_json), warnings


@router.post("/transform-plot", response_model=TransformPlotResponse)
async def transform_plot_endpoint(
    request: TransformPlotRequest,
) -> TransformPlotResponse:
    """Unified endpoint for plot transforms (filters + optional slider)."""
    from .data_loader import is_memory_reference, load_dataset_async
    from .plots import _user_first, get_plot_context, register_plot_context

    try:
        ctx = get_plot_context(request.plot_ref)
        if not ctx and request.context is not None:
            # Restore a released or evicted context from the client's copy.
            ctx = request.context.model_dump(exclude_none=True)
            register_plot_context(request.plot_ref, ctx)
        if not ctx:
            raise HTTPException(status_code=404, detail="Unknown plot_ref")

        fpath = ctx["fpath"]
        options = dict(
            fpath=fpath,
            indeps=list(ctx["indeps"]),
            deps=list(ctx["deps"]),
            plot_type=str(ctx["plotType"]),
            slider=request.slider or {},
            filters_order=request.filters_order or [],
            filters_opts=request.filters_opts or {},
            swap_xy=bool(request.swap_xy),
            cut=ctx.get("cut"),
        )
        if is_memory_reference(fpath):
            # As in /plot/, live refreshes let the user's own requests go first.
            await _user_first.wait_turn()
            # Shares one fetch between the plots polling this measurement.
            options["dataset"] = await load_dataset_async(fpath)
            plot_json, warnings = await asyncio.to_thread(_transform_plot, options)
        else:
            async with _user_first.user_request():
                plot_json, warnings = await asyncio.to_thread(_transform_plot, options)

        return TransformPlotResponse(
            plot_json=plot_json, plot_ref=request.plot_ref, warnings=warnings
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error transforming plot: {str(e)}")
        logger.error(f"{e}", exc_info=True)
        raise HTTPException(
            status_code=500, detail=f"Failed to transform plot: {str(e)}"
        )
