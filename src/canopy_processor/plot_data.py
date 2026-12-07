"""Prepare plotting data from deduplicated sweep results.

The functions here produce NumPy arrays and labels only. Rendering, colors,
annotations, and GUI concerns belong to a later plotting layer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import numpy as np

from .config import PlotConfig, SweepVariableConfig
from .results import GridPoint, GridResult


@dataclass(frozen=True)
class LinePlotData:
	"""Ordered x/y values for a one-dimensional sweep plot."""

	x_variable: str
	y_label: str
	x_values: np.ndarray
	y_values: np.ndarray
	series: dict[str, np.ndarray] = field(default_factory=dict)


@dataclass(frozen=True)
class HeatmapPlotData:
	"""A two-dimensional sweep matrix with sorted axis values."""

	x_variable: str
	y_variable: str
	metric_name: str
	x_values: np.ndarray
	y_values: np.ndarray
	values: np.ndarray
	statistic: str = "mean"


@dataclass(frozen=True)
class FacetedHeatmapData:
	"""Heatmap data grouped by one or more remaining sweep dimensions."""

	base: HeatmapPlotData
	facet_variables: tuple[str, ...]
	facets: dict[tuple[float | str, ...], HeatmapPlotData]


@dataclass(frozen=True)
class ParallelCoordinatesData:
	"""Rows of sweep variables and metric values for parallel coordinates."""

	variables: tuple[str, ...]
	metric_name: str
	values: np.ndarray
	metric_values: np.ndarray
	run_indices: np.ndarray
	statistic: str = "mean"


@dataclass(frozen=True)
class BarPanelData:
	"""Categorical bar values for one facet combination."""

	categories: np.ndarray
	values: np.ndarray


@dataclass(frozen=True)
class BarPlotData:
	"""Grouped statistic bars split into optional sweep-variable facets."""

	x_variable: str
	metric_name: str
	statistics: tuple[str, ...]
	facet_variables: tuple[str, ...]
	facets: dict[tuple[float | str, ...], BarPanelData]


@dataclass(frozen=True)
class ResolvedPlot:
	"""Runtime axes derived from roles, never stored in a recipe."""

	plot_type: str
	x_variable: str | None
	y_variable: str | None
	facet_variables: tuple[str, ...]
	color_variable: str | None
	statistics: tuple[str, ...] = ("mean",)


def resolve_plot(plot: PlotConfig, variables: Iterable[SweepVariableConfig]) -> ResolvedPlot:
	selected = tuple(variables)
	for role in ("x", "y", "color"):
		if sum(variable.role == role for variable in selected) > 1:
			raise ValueError(f"Assign at most one variable to the {role} role")
	roles = {variable.role: variable.path for variable in selected}
	plot_type = plot.plot_type
	if plot_type == "suggested":
		plot_type = "heatmap" if "x" in roles and "y" in roles else "line"
		if plot_type == "heatmap" and "facet" in roles:
			plot_type = "faceted_heatmap"
	return ResolvedPlot(
		plot_type, roles.get("x"), roles.get("y"),
		tuple(variable.path for variable in selected if variable.role == "facet"), roles.get("color"),
		plot.statistics,
	)


def build_plot_data(grid: GridResult, plot: ResolvedPlot):
	"""Build the data object required by the configured plot type."""

	if plot.plot_type in {"line", "scatter"}:
		return build_line_data(grid.points, plot.x_variable, plot.statistics)
	if plot.plot_type == "heatmap":
		return build_heatmap_data(grid.points, plot.x_variable, plot.y_variable, plot.statistics[0])
	if plot.plot_type == "faceted_heatmap":
		return build_faceted_heatmap_data(
			grid.points,
			plot.x_variable,
			plot.y_variable,
			plot.facet_variables,
			plot.statistics[0],
		)
	if plot.plot_type == "parallel_coordinates":
		return build_parallel_coordinates_data(grid.points, plot.color_variable, plot.statistics[0])
	if plot.plot_type == "bar":
		return build_bar_data(grid.points, plot.x_variable, plot.statistics, plot.facet_variables)
	raise ValueError(f"Unsupported plot type: {plot.plot_type}")


def build_line_data(
	points: Iterable[GridPoint],
	x_variable: str | None,
	statistics: tuple[str, ...] = ("mean",),
) -> LinePlotData:
	"""Build sorted x/y arrays for a line or scatter plot."""

	point_list = list(points)
	variable = _required_variable(x_variable, "x_variable")
	if not point_list:
		raise ValueError("Cannot build line data from an empty grid")
	metric_name = _metric_name(point_list)
	values = [point.sweep_values[variable] for point in point_list]
	ordered = sorted(point_list, key=lambda point: point.sweep_values[variable]) if _is_numeric_values(values) else point_list
	x_values = [point.sweep_values[variable] for point in ordered]
	series = {
		statistic: np.asarray([_statistic_value(point, statistic) for point in ordered], dtype=float)
		for statistic in statistics
	}
	return LinePlotData(
		x_variable=variable,
		y_label=metric_name,
		x_values=np.asarray(x_values, dtype=float if _is_numeric_values(x_values) else object),
		y_values=series[statistics[0]],
		series=series,
	)


def build_heatmap_data(
	points: Iterable[GridPoint],
	x_variable: str | None,
	y_variable: str | None,
	statistic: str = "mean",
) -> HeatmapPlotData:
	"""Build a y-by-x matrix, leaving absent coordinate pairs as NaN."""

	point_list = list(points)
	x_name = _required_variable(x_variable, "x_variable")
	y_name = _required_variable(y_variable, "y_variable")
	if x_name == y_name:
		raise ValueError("Heatmap x_variable and y_variable must be different")
	if not point_list:
		raise ValueError("Cannot build heatmap data from an empty grid")

	x_values = _ordered_axis_values([point.sweep_values[x_name] for point in point_list])
	y_values = _ordered_axis_values([point.sweep_values[y_name] for point in point_list])
	value_matrix = np.full((len(y_values), len(x_values)), np.nan)
	x_indices = {value: index for index, value in enumerate(x_values)}
	y_indices = {value: index for index, value in enumerate(y_values)}
	for point in point_list:
		x_index = x_indices[point.sweep_values[x_name]]
		y_index = y_indices[point.sweep_values[y_name]]
		value_matrix[y_index, x_index] = _statistic_value(point, statistic)

	return HeatmapPlotData(
		x_variable=x_name,
		y_variable=y_name,
		metric_name=_metric_name(point_list),
		x_values=x_values,
		y_values=y_values,
		values=value_matrix,
		statistic=statistic,
	)


def build_faceted_heatmap_data(
	points: Iterable[GridPoint],
	x_variable: str | None,
	y_variable: str | None,
	facet_variables: Iterable[str],
	statistic: str = "mean",
) -> FacetedHeatmapData:
	"""Build one heatmap per unique combination of facet variables."""

	point_list = list(points)
	facets = tuple(facet_variables)
	if not facets:
		raise ValueError("Faceted heatmaps require at least one facet variable")
	for facet in facets:
		if facet in {x_variable, y_variable}:
			raise ValueError("Facet variables must differ from heatmap axes")

	groups: dict[tuple[float | str, ...], list[GridPoint]] = {}
	for point in point_list:
		key = tuple(point.sweep_values[facet] for facet in facets)
		groups.setdefault(key, []).append(point)

	base = build_heatmap_data(point_list, x_variable, y_variable, statistic)
	facet_data = {
		key: build_heatmap_data(group, x_variable, y_variable, statistic)
		for key, group in groups.items()
	}
	return FacetedHeatmapData(base=base, facet_variables=facets, facets=facet_data)


def build_parallel_coordinates_data(
	points: Iterable[GridPoint],
	color_variable: str | None = None,
	statistic: str = "mean",
) -> ParallelCoordinatesData:
	"""Build a rectangular matrix for a parallel-coordinates plot."""

	point_list = list(points)
	if not point_list:
		raise ValueError("Cannot build parallel-coordinate data from an empty grid")
	variables = tuple(sorted(point_list[0].sweep_values))
	if color_variable and color_variable not in variables:
		raise ValueError(f"Unknown parallel-coordinate color variable: {color_variable}")
	return ParallelCoordinatesData(
		variables=variables,
		metric_name=_metric_name(point_list),
		values=np.asarray(
			[[point.sweep_values[variable] for variable in variables] for point in point_list],
			dtype=float,
		),
		metric_values=np.asarray([_statistic_value(point, statistic) for point in point_list], dtype=float),
		run_indices=np.asarray([point.run_indices[0] for point in point_list], dtype=int),
		statistic=statistic,
	)


def build_bar_data(
	points: Iterable[GridPoint],
	x_variable: str | None,
	statistics: tuple[str, ...],
	facet_variables: Iterable[str] = (),
) -> BarPlotData:
	"""Build grouped statistic bars for each x category and facet."""

	point_list = list(points)
	x_name = _required_variable(x_variable, "x_variable")
	if not point_list:
		raise ValueError("Cannot build bar data from an empty grid")
	if not statistics:
		raise ValueError("At least one bar statistic is required")
	facets = tuple(facet_variables)
	if x_name in facets:
		raise ValueError("Bar facet variables must differ from x")
	groups: dict[tuple[float | str, ...], list[GridPoint]] = {}
	for point in point_list:
		key = tuple(point.sweep_values[name] for name in facets)
		groups.setdefault(key, []).append(point)

	facet_data: dict[tuple[float | str, ...], BarPanelData] = {}
	for key, group in groups.items():
		categories = _ordered_axis_values([point.sweep_values[x_name] for point in group])
		category_indices = {value: index for index, value in enumerate(categories)}
		values = np.full((len(statistics), len(categories)), np.nan)
		for point in group:
			category_index = category_indices[point.sweep_values[x_name]]
			for statistic_index, statistic in enumerate(statistics):
				values[statistic_index, category_index] = _statistic_value(point, statistic)
		facet_data[key] = BarPanelData(categories=categories, values=values)
	return BarPlotData(
		x_variable=x_name,
		metric_name=_metric_name(point_list),
		statistics=statistics,
		facet_variables=facets,
		facets=facet_data,
	)


def _required_variable(variable: str | None, field_name: str) -> str:
	if not variable:
		raise ValueError(f"{field_name} is required for this plot")
	return variable


def _metric_name(points: list[GridPoint]) -> str:
	names = {point.metric_result.metric_name for point in points}
	if len(names) != 1:
		raise ValueError(f"Plot data contains multiple metrics: {names}")
	return next(iter(names))


def _statistic_value(point: GridPoint, statistic: str) -> float:
	statistics = point.metric_result.statistics
	if statistic in statistics:
		return statistics[statistic]
	if not statistics or statistic == point.metric_result.method:
		return point.metric_result.value
	return float("nan")


def _is_numeric_values(values: list[float | str]) -> bool:
	return all(isinstance(value, (int, float, np.number)) for value in values)


def _ordered_axis_values(values: list[float | str]) -> np.ndarray:
	unique = list(dict.fromkeys(values))
	if _is_numeric_values(unique):
		unique.sort()
	return np.asarray(unique, dtype=float if _is_numeric_values(unique) else object)