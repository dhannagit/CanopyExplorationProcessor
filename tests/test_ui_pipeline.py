from pathlib import Path

import pytest
import numpy as np
from scipy.io import savemat

from canopy_processor import (
	AnalysisConfig,
	BaselineConfig,
	DatasetConfig,
	FilterConfig,
	PlotConfig,
	SweepVariableConfig,
	SweepVariable,
)
from canopy_processor.dxpx import DXPXRun
from canopy_processor.metric import source_metric
from canopy_processor.ui import discover_dataset, load_dataset
from canopy_processor.ui.pipeline import LoadedDataset, analyze_loaded_dataset, prepare_turn_zones


def test_python_converter_header_changes_load_and_join(tmp_path: Path) -> None:
	study = tmp_path / "PythonStudy"
	for run_number, (front, rear) in enumerate(((1.8, 2.0), (1.9, 2.1)), start=1):
		run_directory = study / f"CTMP_Run{run_number:02d}"
		run_directory.mkdir(parents=True)
		changes = np.empty((1, 2), dtype=object)
		changes[0, 0] = {"path": "setup.front.pressure", "value": front}
		changes[0, 1] = {"path": "setup.rear.pressure", "value": rear}
		savemat(run_directory / "run.dXpx", {
			"D": {
				"Header": {"TrackName": "CTMP", "changes": changes},
				"Data": {
					"sLap": np.array([0.0, 1.0, 2.0]),
					"gCarPotential": np.array([1.0, 2.0 + run_number, 3.0]),
				},
			},
		})

	discovery = discover_dataset(study, converter="python")
	loaded = load_dataset(discovery)
	config = AnalysisConfig(
		dataset=DatasetConfig(dxpx_directory=study, converter="python"),
		sweep_variables=[
			SweepVariableConfig("setup.front.pressure", role="x"),
			SweepVariableConfig("setup.rear.pressure", role="y"),
		],
		metric="gCarPotential",
		plot=PlotConfig(plot_type="heatmap"),
	)
	config.validate_ready()
	assert AnalysisConfig.from_dict(config.to_dict()).dataset.converter == "python"
	output = analyze_loaded_dataset(loaded, config, discovery.variables)

	assert len(loaded.runs) == 2
	assert [run.run_index for run in loaded.runs] == [0, 1]
	assert [row.sweep_values for row in output.rows] == [
		{"setup.front.pressure": 1.8, "setup.rear.pressure": 2.0},
		{"setup.front.pressure": 1.9, "setup.rear.pressure": 2.1},
	]


@pytest.mark.local_data
def test_python_converter_local_study_loads_without_raw_data(python_converter_study: Path) -> None:
	discovery = discover_dataset(python_converter_study, converter="python")
	assert discovery.raw_directory is None
	assert discovery.circuit_workbook is None
	assert discovery.variables, "Python-converted samples must contain numeric Header.changes"
	assert len({variable.path for variable in discovery.variables}) == len(discovery.variables)
	loaded = load_dataset(discovery)
	assert loaded.runs
	assert loaded.metrics, "Python-converted samples must contain a supported metric"
	indices = [run.run_index for run in loaded.runs]
	assert indices == sorted(indices)
	assert len(set(indices)) == len(indices)
	assert all(len(variable.values) > max(indices) for variable in discovery.variables)
	variable = discovery.variables[0]
	config = AnalysisConfig(
		dataset=DatasetConfig(dxpx_directory=python_converter_study, converter="python"),
		sweep_variables=[SweepVariableConfig(variable.path, role="x")],
		metric=next(iter(loaded.metrics)),
		plot=PlotConfig(plot_type="line"),
	)
	output = analyze_loaded_dataset(loaded, config, discovery.variables)
	assert len(output.rows) == len(loaded.runs)
	for row, run in zip(output.rows, loaded.runs):
		assert row.run_index == run.run_index
		assert row.sweep_values[variable.path] == pytest.approx(variable.values[run.run_index], nan_ok=True)


@pytest.mark.local_data
def test_analyze_loaded_exploration_builds_heatmap_data(sample_exploration) -> None:
	discovery = discover_dataset(sample_exploration.raw_directory, sample_exploration.workbook)
	loaded = load_dataset(discovery)
	config = AnalysisConfig(
		dataset=DatasetConfig(
			loaded.runs[0].path.parents[1], sample_exploration.raw_directory, discovery.circuit_workbook
		),
		sweep_variables=[
			SweepVariableConfig(discovery.variables[0].path, units=discovery.variables[0].units, role="x"),
			SweepVariableConfig(discovery.variables[1].path, units=discovery.variables[1].units, role="y"),
		],
		metric="gCarPotential",
		plot=PlotConfig(plot_type="heatmap"),
		filters=FilterConfig(),
	)

	output = analyze_loaded_dataset(loaded, config, discovery.variables)

	assert len(output.rows) == len(loaded.runs)
	assert output.plot_data.values.size > 0


@pytest.mark.local_data
def test_analyze_loaded_dataset_compares_against_loaded_run(sample_exploration) -> None:
	discovery = discover_dataset(sample_exploration.raw_directory, sample_exploration.workbook)
	loaded = load_dataset(discovery)
	baseline_index = int(loaded.runs[0].path.parent.name)
	config = AnalysisConfig(
		dataset=DatasetConfig(
			loaded.runs[0].path.parents[1], sample_exploration.raw_directory, discovery.circuit_workbook
		),
		sweep_variables=[
			SweepVariableConfig(discovery.variables[0].path, role="x"),
			SweepVariableConfig(discovery.variables[1].path, role="y"),
		],
		metric="gCarPotential",
		plot=PlotConfig(plot_type="heatmap"),
		baseline=BaselineConfig(mode="loaded_run", run_index=baseline_index, delta_mode="absolute"),
	)

	output = analyze_loaded_dataset(loaded, config, discovery.variables)

	assert len(output.compared_rows) == len(output.rows) == len(loaded.runs)
	assert output.compared_rows[0].baseline.value == output.rows[0].metric_result.value


@pytest.mark.local_data
def test_analyze_loaded_dataset_compares_against_external_laps(sample_exploration, sample_baseline_dxpx) -> None:
	discovery = discover_dataset(sample_exploration.raw_directory, sample_exploration.workbook)
	loaded = load_dataset(discovery)
	config = AnalysisConfig(
		dataset=DatasetConfig(
			loaded.runs[0].path.parents[1], sample_exploration.raw_directory, discovery.circuit_workbook
		),
		sweep_variables=[
			SweepVariableConfig(discovery.variables[0].path, role="x"),
			SweepVariableConfig(discovery.variables[1].path, role="y"),
		],
		metric="gCarPotential",
		plot=PlotConfig(plot_type="heatmap"),
		baseline=BaselineConfig(
			mode="external_study",
			external_path=sample_baseline_dxpx,
			lap_indices=(0,),
			delta_mode="percent",
		),
	)

	output = analyze_loaded_dataset(loaded, config, discovery.variables)

	assert len(output.compared_rows) == len(loaded.runs)
	assert output.compared_rows[0].baseline.lap_count == 1
	assert output.compared_rows[0].delta_mode == "percent"


@pytest.mark.local_data
def test_external_baseline_turn_zones_require_confirmed_track(sample_exploration, sample_baseline_dxpx) -> None:
	discovery = discover_dataset(sample_exploration.raw_directory, sample_exploration.workbook)
	loaded = prepare_turn_zones(
		load_dataset(discovery), discovery.circuit_workbook, sample_exploration.track_name
	)
	config = AnalysisConfig(
		dataset=DatasetConfig(
			loaded.runs[0].path.parents[1],
			sample_exploration.raw_directory,
			discovery.circuit_workbook,
		),
		sweep_variables=[
			SweepVariableConfig(discovery.variables[0].path, role="x"),
			SweepVariableConfig(discovery.variables[1].path, role="y"),
		],
		metric="gCarPotential",
		filters=FilterConfig(turn_zones=("isTurnZone1",)),
		baseline=BaselineConfig(
			mode="external_study",
			external_path=sample_baseline_dxpx,
			lap_indices=(0,),
			delta_mode="absolute",
		),
		plot=PlotConfig(plot_type="heatmap"),
	)

	with pytest.raises(ValueError, match="Confirm a circuit"):
		analyze_loaded_dataset(loaded, config, discovery.variables)


def test_synthetic_recipe_analyzes_roles_and_filters_without_mutating_intent(tmp_path: Path) -> None:
	runs = tuple(DXPXRun(tmp_path / str(index) / "run.dxpx", {"TrackName": "CTMP"}, {
		"sLap": np.array([0., 1., 2.]), "grip": np.array([1., 2. + index, 3.]),
		"isApex": np.array([0, 1, 0]),
	}) for index in range(2))
	loaded = LoadedDataset(runs, {"grip": source_metric("grip", "Grip", "grip", "g")}, ())
	config = AnalysisConfig(
		dataset=DatasetConfig(tmp_path, tmp_path), metric="grip",
		sweep_variables=[SweepVariableConfig("pressure", "Pressure", "bar", "x")],
		filters=FilterConfig(phases=("isApex",)),
	)
	output = analyze_loaded_dataset(loaded, config, (SweepVariable("pressure", "bar", (1., 2.)),))
	assert config.plot.plot_type == "suggested"
	assert [row.metric_result.value for row in output.rows] == [2., 3.]
	assert [row.metric_result.selected_samples for row in output.rows] == [1, 1]
	assert output.plot_data.x_variable == "pressure"


def test_synthetic_recipe_passes_selected_statistics_to_plot_data(tmp_path: Path) -> None:
	runs = tuple(DXPXRun(tmp_path / str(index) / "run.dxpx", {}, {
		"sLap": np.array([0., 1.]),
		"grip": np.array(values),
	}) for index, values in enumerate(([1., 3.], [3., 7.])))
	loaded = LoadedDataset(runs, {"grip": source_metric("grip", "Grip", "grip", "g")}, ())
	config = AnalysisConfig(
		dataset=DatasetConfig(tmp_path, tmp_path),
		metric="grip",
		sweep_variables=[SweepVariableConfig("pressure", "Pressure", "bar", "x")],
		plot=PlotConfig("line", statistics=("mean", "maximum")),
	)

	output = analyze_loaded_dataset(
		loaded,
		config,
		(SweepVariable("pressure", "bar", (1., 2.)),),
	)

	assert output.rows[0].metric_result.statistics == {"mean": 2.0, "maximum": 3.0}
	assert output.plot_data.series.keys() == {"mean", "maximum"}
	assert output.plot_data.series["maximum"].tolist() == [3.0, 7.0]


def test_baseline_with_different_header_cannot_reuse_sweep_confirmation(monkeypatch, tmp_path: Path) -> None:
	run = DXPXRun(tmp_path / "0" / "run.dxpx", {"TrackName": "CTMP"}, {
		"sLap": np.array([0., 1.]), "grip": np.array([1., 2.]), "isTurnZone1": np.array([1, 0]),
	})
	baseline = DXPXRun(tmp_path / "baseline.dxpx", {"TrackName": "Watkins-Glen"}, {
		"sLap": np.array([0., 1.]), "grip": np.array([1., 2.]),
	})
	loaded = LoadedDataset((run,), {"grip": source_metric("grip", "Grip", "grip", "g")}, ())
	config = AnalysisConfig(
		dataset=DatasetConfig(tmp_path, tmp_path, tmp_path / "circuits.xlsx", "CTMP", "CTMP"),
		metric="grip", sweep_variables=[SweepVariableConfig("pressure", role="x")],
		filters=FilterConfig(turn_zones=("isTurnZone1",)),
		baseline=BaselineConfig(mode="external_study", external_path=baseline.path),
	)
	monkeypatch.setattr("canopy_processor.ui.pipeline.resolve_baseline_laps", lambda *args, **kwargs: [baseline])
	with pytest.raises(ValueError, match="Baseline track does not match"):
		analyze_loaded_dataset(loaded, config, (SweepVariable("pressure", "bar", (1.,)),))