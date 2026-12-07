"""Initial PySide6 workbench shell for one analysis session."""

from __future__ import annotations

from pathlib import Path
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256

from PySide6.QtCore import Property, QEasingCurve, QPropertyAnimation, QSettings, Qt
from PySide6.QtGui import QColor, QCloseEvent, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
	QAbstractItemView,
	QAbstractButton,
	QCheckBox,
	QComboBox,
	QDockWidget,
	QDialog,
	QFileDialog,
	QFormLayout,
	QGroupBox,
	QHBoxLayout,
	QHeaderView,
	QLabel,
	QListWidget,
	QListWidgetItem,
	QLineEdit,
	QMainWindow,
	QMessageBox,
	QProgressBar,
	QPushButton,
	QSizePolicy,
	QTabWidget,
	QTableWidget,
	QTableWidgetItem,
	QVBoxLayout,
	QWidget,
)
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg

from ..config import AnalysisConfig, BaselineConfig, DatasetConfig, ExportConfig, FilterConfig, PlotConfig, SweepVariableConfig, EXPORT_ASPECT_RATIOS
from ..exporting import export_analysis
from .discovery import DiscoveryResult, discover_dataset
from .pipeline import (
	AnalysisOutput,
	LoadedDataset,
	analyze_loaded_dataset,
	load_dataset,
	prepare_turn_zones,
)
from ..turn_zones import list_circuit_names
from ..plotting import render_plot_data
from .session import AnalysisSession, SessionState
from .settings import RESOURCE_DIRECTORY_KEY, circuit_workbook, create_settings
from .settings_dialog import SettingsDialog
from .worker import CancellationToken, Worker, start_worker


STYLE = """
QMainWindow, QWidget { background: #151a20; color: #d7e0e8; }
QGroupBox { border: 1px solid #303b45; margin-top: 12px; padding: 12px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 5px; color: #74d7e8; }
QPushButton { background: #24333b; border: 1px solid #42616b; padding: 7px 12px; }
QPushButton:checked { background: #187a8e; border-color: #74d7e8; font-weight: 700; }
QPushButton:hover { background: #2d4852; border-color: #74d7e8; }
QPushButton#applyButton { background: #187a8e; border-color: #74d7e8; font-weight: 700; }
QMenu { background: #151a20; border: 1px solid #303b45; padding: 4px; }
QMenu::item { padding: 6px 40px 6px 24px; }
QMenu::item:selected { background: #2d4852; }
QMenu::separator { height: 1px; background: #303b45; margin: 4px 8px; }
QComboBox, QListWidget, QTableWidget, QTextEdit { background: #10151a; border: 1px solid #303b45; padding: 5px; }
QLabel#title { color: #74d7e8; font-size: 20px; font-weight: 700; }
QLabel#muted { color: #8c9aa5; }
QProgressBar { border: 1px solid #303b45; text-align: center; }
QProgressBar::chunk { background: #20a8bd; }
"""


def _format_sweep_value(value: float | str) -> str:
	return f"{value:g}" if isinstance(value, (int, float)) else str(value)


class ConverterToggle(QAbstractButton):
	"""Compact animated selector for MATLAB and Python converters."""

	def __init__(self) -> None:
		super().__init__()
		self.setCheckable(True)
		self.setFixedSize(140, 32)
		self.setAccessibleName("Converter")
		self.setToolTip("Select MATLAB or Python converter")
		self._thumb_position = 2.0
		self._animation = QPropertyAnimation(self, b"thumbPosition", self)
		self._animation.setDuration(160)
		self._animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
		self.toggled.connect(self._animate_thumb)

	@Property(float)
	def thumbPosition(self) -> float:
		return self._thumb_position

	@thumbPosition.setter
	def thumbPosition(self, position: float) -> None:
		self._thumb_position = position
		self.update()

	def _animate_thumb(self, python_selected: bool) -> None:
		self._animation.stop()
		self._animation.setStartValue(self._thumb_position)
		self._animation.setEndValue(self.width() / 2 if python_selected else 2.0)
		self._animation.start()

	def paintEvent(self, event) -> None:
		painter = QPainter(self)
		painter.setRenderHint(QPainter.RenderHint.Antialiasing)
		painter.setPen(QPen(QColor("#42616b")))
		painter.setBrush(QColor("#10151a"))
		painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 8, 8)
		segment_width = self.width() / 2
		painter.setPen(QPen(QColor("#187a8e")))
		painter.setBrush(QColor("#187a8e"))
		painter.drawRoundedRect(
			int(self._thumb_position), 2, int(segment_width - 4), self.height() - 5, 6, 6
		)
		painter.setPen(QColor("#ffffff" if not self.isChecked() else "#8c9aa5"))
		painter.drawText(0, 0, int(segment_width), self.height(), Qt.AlignmentFlag.AlignCenter, "MATLAB")
		painter.setPen(QColor("#ffffff" if self.isChecked() else "#8c9aa5"))
		painter.drawText(
			int(segment_width), 0, int(segment_width), self.height(),
			Qt.AlignmentFlag.AlignCenter, "Python",
		)
		if self.hasFocus():
			painter.setPen(QPen(QColor("#74d7e8"), 1))
			painter.setBrush(Qt.BrushStyle.NoBrush)
			painter.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 8, 8)


class SweepVariableTable(QTableWidget):
	"""Keep user-adjusted column proportions when the viewport changes size."""

	def __init__(self) -> None:
		super().__init__(0, 4)
		self._column_weights = [0.55, 0.10, 0.25, 0.10]
		self._resizing_columns = False
		header = self.horizontalHeader()
		header.setMinimumSectionSize(55)
		header.setSectionResizeMode(QHeaderView.Interactive)
		header.sectionResized.connect(self._column_resized)

	def _column_resized(self, column: int, old_size: int, new_size: int) -> None:
		if self._resizing_columns:
			return
		count = self.columnCount()
		minimum = self.horizontalHeader().minimumSectionSize()
		available = max(self.viewport().width(), minimum * count)
		widths = [self.columnWidth(index) for index in range(count)]
		widths[column] = min(max(minimum, new_size), available - minimum * (count - 1))
		neighbors = list(range(column + 1, count)) + list(range(column - 1, -1, -1))
		excess = sum(widths) - available
		for neighbor in neighbors:
			reduction = min(widths[neighbor] - minimum, max(0, excess))
			widths[neighbor] -= reduction
			excess -= reduction
		if excess < 0 and neighbors:
			widths[neighbors[0]] -= excess
		self._resizing_columns = True
		try:
			for index, width in enumerate(widths):
				self.setColumnWidth(index, width)
		finally:
			self._resizing_columns = False
		extra = available - minimum * count
		if extra:
			self._column_weights = [(width - minimum) / extra for width in widths]

	def resizeEvent(self, event) -> None:
		super().resizeEvent(event)
		if not hasattr(self, "_column_weights"):
			return
		minimum = self.horizontalHeader().minimumSectionSize()
		width = self.viewport().width()
		extra = max(0, width - minimum * self.columnCount())
		self._resizing_columns = True
		try:
			remaining = width
			for column, weight in enumerate(self._column_weights):
				size = minimum + round(extra * weight)
				if column == self.columnCount() - 1:
					size = max(minimum, remaining)
				self.setColumnWidth(column, size)
				remaining -= size
		finally:
			self._resizing_columns = False


class MainWindow(QMainWindow):
	"""Plotting workbench shell; numerical workers will attach to its session."""

	def __init__(self, settings: QSettings | None = None) -> None:
		super().__init__()
		self.settings = settings if settings is not None else create_settings()
		self.session = AnalysisSession()
		self._thread = None
		self._worker: Worker | None = None
		self._source_loaded_dataset: LoadedDataset | None = None
		self._applied_config: AnalysisConfig | None = None
		self._analysis_config: AnalysisConfig | None = None
		self._document_path: Path | None = None
		self._restoring = False
		self._active_converter = "matlab"
		self._layout_fitted = False
		self._after_worker = None
		self.setWindowTitle("Canopy Exploration Processor")
		self.setMinimumSize(900, 600)
		self.resize(1100, 700)
		self.setStyleSheet(STYLE)
		self._build_ui()
		self.file_menu = self.menuBar().addMenu("File")
		file_menu = self.file_menu
		self.open_action = file_menu.addAction("Open Analysis...", self._open_analysis)
		self.open_action.setShortcut(QKeySequence.StandardKey.Open)
		self.save_action = file_menu.addAction("Save", self._save_analysis)
		self.save_action.setShortcut(QKeySequence.StandardKey.Save)
		self.save_as_action = file_menu.addAction("Save As...", lambda: self._save_analysis(save_as=True))
		self.save_as_action.setShortcut(QKeySequence.StandardKey.SaveAs)
		file_menu.addSeparator()
		file_menu.addAction("Settings...", self._open_settings)
		self._saved_snapshot = self._snapshot_config().to_dict()
		for widget in self.findChildren(QLineEdit):
			widget.textChanged.connect(self._document_changed)
		for widget in self.findChildren(QComboBox):
			widget.currentIndexChanged.connect(self._document_changed)
		for widget in self.findChildren(QCheckBox):
			widget.toggled.connect(self._document_changed)
		self.phase_list.itemChanged.connect(self._document_changed)
		self.zone_list.itemChanged.connect(self._document_changed)
		self.statistic_list.itemChanged.connect(self._plot_statistics_changed)

	def showEvent(self, event) -> None:
		super().showEvent(event)
		self._fit_window_to_layout()
		self._layout_fitted = True

	def _fit_window_to_layout(self) -> None:
		# The fixed 900x600 floor can be smaller than the layout needs (fonts, DPI), which squeezes rows into each other.
		needed = self.minimumSizeHint()
		screen = self.screen().availableGeometry() if self.screen() else None
		width, height = max(900, needed.width()), max(600, needed.height())
		if screen is not None:
			width, height = min(width, screen.width()), min(height, screen.height())
		self.setMinimumSize(width, height)
		if self.width() < width or self.height() < height:
			self.resize(max(self.width(), width), max(self.height(), height))

	def _open_settings(self) -> None:
		if self._thread is not None:
			return
		dialog = SettingsDialog(self.settings.value(RESOURCE_DIRECTORY_KEY, "", type=str), self)
		if dialog.exec() == QDialog.DialogCode.Accepted:
			self.settings.setValue(RESOURCE_DIRECTORY_KEY, dialog.resource_directory)
			self.settings.sync()
			self.status_label.setText("Settings saved; circuit folder changes apply to the next study load")

	def _selected_converter(self) -> str:
		return "python" if self.converter_toggle.isChecked() else "matlab"

	def _converter_changed(self, converter: str) -> None:
		if self._restoring or converter == self._active_converter:
			return
		if self._thread is not None:
			return
		has_source = self.session.discovery_result is not None or self.session.config.dataset is not None
		if has_source:
			if not self._confirm_discard():
				self._restoring = True
				try:
					self.converter_toggle.setChecked(self._active_converter == "python")
				finally:
					self._restoring = False
				return
			self.session = AnalysisSession()
			self._source_loaded_dataset = None
			self._applied_config = None
			self._analysis_config = None
			self._document_path = None
			self._clear_results()
			self.variable_list.setRowCount(0)
			self.metric_combo.clear()
			self.metric_combo.addItem("Select metric")
			self.phase_list.clear()
			self.zone_list.clear()
			self.baseline_run_combo.clear()
			self._set_track_controls_visible(False)
			self._set_path_label(self.root_label, None)
			self._set_path_label(self.raw_label, None)
			self._set_path_label(self.dxpx_label, None)
			self.choose_dxpx_button.setEnabled(False)
			self.confirm_button.setEnabled(False)
			self._saved_snapshot = self._snapshot_config().to_dict()
		self._active_converter = converter
		self._update_loader_controls(converter)
		if self._layout_fitted:
			self._fit_window_to_layout()
		self.status_label.setText("Converter changed; select a study folder to continue")
		self._document_changed()

	def _update_loader_controls(self, converter: str) -> None:
		matlab_selected = converter == "matlab"
		self.select_root_button.setText(
			"Select raw study folder" if matlab_selected else "Select study directory"
		)
		for field in (self.raw_label, self.dxpx_label, self.choose_dxpx_button):
			field.setVisible(matlab_selected)
			label = self.dataset_form.labelForField(field)
			if label is not None:
				label.setVisible(matlab_selected)

	@staticmethod
	def _workbook_digest(path: Path | None) -> str | None:
		return sha256(path.read_bytes()).hexdigest() if path and path.is_file() else None

	@staticmethod
	def _checked_names(widget: QListWidget) -> tuple[str, ...]:
		return tuple(
			widget.item(index).text() for index in range(widget.count())
			if widget.item(index).checkState() == Qt.CheckState.Checked
		)

	def _checked_statistics(self) -> tuple[str, ...]:
		return tuple(
			self.statistic_list.item(index).data(Qt.ItemDataRole.UserRole)
			for index in range(self.statistic_list.count())
			if self.statistic_list.item(index).checkState() == Qt.CheckState.Checked
		)

	def _restore_statistics(self, statistics: tuple[str, ...]) -> None:
		self.statistic_list.blockSignals(True)
		try:
			for index in range(self.statistic_list.count()):
				item = self.statistic_list.item(index)
				selected = item.data(Qt.ItemDataRole.UserRole) in statistics
				item.setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)
		finally:
			self.statistic_list.blockSignals(False)

	def _effective_plot_type(self) -> str:
		plot_type = self.plot_combo.currentData()
		if plot_type != "suggested":
			return plot_type
		roles = {
			widget.currentText()
			for row in range(self.variable_list.rowCount())
			if isinstance((widget := self.variable_list.cellWidget(row, 1)), QComboBox)
		}
		if "x" in roles and "y" in roles:
			return "faceted_heatmap" if "facet" in roles else "heatmap"
		return "line"

	def _normalize_plot_statistics(self) -> None:
		statistics = self._checked_statistics()
		if not statistics:
			statistics = ("mean",)
		if "range" in statistics and len(statistics) > 1:
			statistics = ("range",)
		if self._effective_plot_type() not in {"line", "bar"} and len(statistics) > 1:
			statistics = (statistics[0],)
		self._restore_statistics(statistics)

	def _plot_type_changed(self, *_args: object) -> None:
		self._normalize_plot_statistics()
		self._document_changed()

	def _plot_statistics_changed(self, item: QListWidgetItem) -> None:
		if self._restoring:
			return
		statistic = item.data(Qt.ItemDataRole.UserRole)
		statistics = self._checked_statistics()
		if item.checkState() == Qt.CheckState.Checked:
			if statistic == "range":
				statistics = ("range",)
			else:
				statistics = tuple(value for value in statistics if value != "range")
				if self._effective_plot_type() not in {"line", "bar"}:
					statistics = (statistic,)
		elif not statistics:
			statistics = ("mean",)
		self._restore_statistics(statistics)
		self._document_changed()

	def _snapshot_config(self) -> AnalysisConfig:
		config = deepcopy(self.session.config)
		config.name = self.analysis_name.text()
		config.metric = self.metric_combo.currentData()
		config.plot = PlotConfig(
			self.plot_combo.currentData(),
			self.annotate_checkbox.isChecked(),
			self._checked_statistics(),
		)
		config.baseline = self._baseline_config()
		config.filters = FilterConfig(
			self._checked_names(self.phase_list), self._checked_names(self.zone_list),
			self.phase_operator.currentText(), self.zone_operator.currentText(),
			self.category_operator.currentText(),
		)
		config.export = ExportConfig(
			Path(self.export_directory.text()).expanduser().resolve() if self.export_directory.text().strip() else None,
			tuple(name for name, widget in (("svg", self.export_svg), ("png", self.export_png)) if widget.isChecked()),
			aspect_ratio=self.export_aspect.currentData(),
		)
		result = self.session.discovery_result
		if config.dataset is None and isinstance(result, DiscoveryResult):
			config.dataset = DatasetConfig(
				result.dxpx_directory, result.raw_directory, result.circuit_workbook,
				converter=result.converter,
			)
		elif config.dataset is not None and isinstance(result, DiscoveryResult):
			config.dataset.converter = result.converter
		if config.dataset and not self.turn_zone_track_combo.isHidden():
			track = self.turn_zone_track_combo.currentData()
			if track != config.dataset.track_name:
				config.dataset.confirmed_header_track = None
				config.dataset.confirmed_workbook_digest = None
			config.dataset.track_name = track
		configured = {variable.path: variable for variable in config.sweep_variables}
		for row, discovered in enumerate(self.session.discovered_variables):
			variable = configured.get(discovered.path)
			if variable is None:
				continue
			role = self.variable_list.cellWidget(row, 1)
			label = self.variable_list.cellWidget(row, 2)
			units = self.variable_list.cellWidget(row, 3)
			if isinstance(role, QComboBox):
				variable.role = role.currentText()
			if isinstance(label, QLineEdit):
				variable.display_name = label.text() or None
			if isinstance(units, QLineEdit):
				variable.units = units.text() or None
		config.validate()
		return config

	def _document_changed(self, *_args: object) -> None:
		if self._restoring or not hasattr(self, "_saved_snapshot"):
			return
		try:
			dirty = self._snapshot_config().to_dict() != self._saved_snapshot
		except (ValueError, TypeError):
			dirty = True
		name = self._document_path.name if self._document_path else "Untitled analysis"
		self.setWindowTitle(f"Canopy Exploration Processor - {name}{' *' if dirty else ''}")

	def _confirm_discard(self) -> bool:
		try:
			if self._snapshot_config().to_dict() == self._saved_snapshot:
				return True
		except (ValueError, TypeError):
			pass
		choice = QMessageBox.question(
			self, "Unsaved analysis", "Save changes to this analysis?",
			QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
			QMessageBox.StandardButton.Save,
		)
		if choice == QMessageBox.StandardButton.Save:
			return self._save_analysis()
		return choice == QMessageBox.StandardButton.Discard

	def _save_analysis(self, checked: bool = False, *, save_as: bool = False) -> bool:
		if self._thread is not None:
			self.status_label.setText("Wait for the current operation before saving")
			return False
		path = self._document_path
		if path is None or save_as:
			selected, _ = QFileDialog.getSaveFileName(self, "Save analysis", str(path or "analysis.json"), "Analysis JSON (*.json)")
			if not selected:
				return False
			path = Path(selected)
		try:
			config = self._snapshot_config()
			config.save(path)
		except (OSError, ValueError, TypeError) as error:
			self.status_label.setText(f"Could not save analysis: {error}")
			return False
		self.session.config = config
		self._document_path = path.resolve()
		self._saved_snapshot = config.to_dict()
		self._document_changed()
		self.status_label.setText(f"Saved analysis: {path}")
		return True

	def _open_analysis(self) -> None:
		if self._thread is not None or not self._confirm_discard():
			return
		selected, _ = QFileDialog.getOpenFileName(self, "Open analysis", "", "Analysis JSON (*.json)")
		if not selected:
			return
		try:
			config = AnalysisConfig.load(selected)
			original = config.to_dict()
			dataset = config.dataset
			if dataset:
				for attribute in ("raw_directory", "dxpx_directory"):
					path = getattr(dataset, attribute)
					if path is not None and not path.is_dir():
						location = QFileDialog.getExistingDirectory(self, f"Locate missing {attribute}: {path}")
						if not location:
							return
						setattr(dataset, attribute, Path(location))
				workbook = circuit_workbook(self.settings.value(RESOURCE_DIRECTORY_KEY, "", type=str))
				if dataset.circuit_workbook != workbook:
					QMessageBox.information(self, "Circuit resources", "This analysis will use the current circuit folder from File > Settings.")
				dataset.circuit_workbook = workbook
			if config.baseline.mode == "external_study" and config.baseline.external_path and not config.baseline.external_path.is_file():
				location, _ = QFileDialog.getOpenFileName(self, "Locate missing baseline", "", "DXPX files (*.dXpx *.dxpx)")
				if not location:
					return
				config.baseline.external_path = Path(location)
		except (OSError, ValueError, TypeError, KeyError) as error:
			self.status_label.setText(f"Could not open analysis: {error}")
			return
		if (
			dataset is None or dataset.dxpx_directory is None
			or (dataset.converter == "matlab" and dataset.raw_directory is None)
		):
			self._commit_open(config, Path(selected), original, None, None, None)
			return

		def operation(token: CancellationToken, progress: object) -> tuple:
			if dataset.converter == "python":
				discovery = discover_dataset(
					dataset.dxpx_directory, dataset.circuit_workbook, converter="python"
				)
			else:
				discovery = discover_dataset(dataset.raw_directory, dataset.circuit_workbook)
				if discovery.raw_directory is None:
					raise ValueError("The saved raw directory is not a valid study")
				discovery = replace(discovery, dxpx_directory=dataset.dxpx_directory)
			loaded = load_dataset(discovery, lambda: token.cancelled, progress)
			if token.cancelled:
				return None
			if not loaded.runs:
				raise ValueError("No runs could be loaded; the current analysis has been preserved")
			source = loaded
			headers = {run.track_name for run in loaded.runs}
			if (
				dataset.confirmed_header_track and headers == {dataset.confirmed_header_track}
				and dataset.track_name
				and dataset.confirmed_workbook_digest == self._workbook_digest(dataset.circuit_workbook)
			):
				loaded = prepare_turn_zones(loaded, dataset.circuit_workbook, dataset.track_name)
			else:
				dataset.confirmed_header_track = None
				dataset.confirmed_workbook_digest = None
			return discovery, source, loaded

		def received(payload: tuple) -> None:
			self._after_worker = lambda: self._commit_open(config, Path(selected), original, *payload)

		self._thread, self._worker = start_worker(operation, start=False)
		self._worker.result_ready.connect(received)
		self._worker.failed.connect(lambda message: self.status_label.setText(f"Could not open analysis: {message}"))
		self._worker.cancelled.connect(lambda: self.status_label.setText("Open cancelled; current analysis preserved"))
		self._thread.finished.connect(self._worker_finished)
		self.workspace_tabs.setEnabled(False)
		self.progress.setVisible(True)
		self.cancel_button.setVisible(True)
		self.status_label.setText("Reopening analysis sources...")
		self._thread.start()

	def _commit_open(
		self, config: AnalysisConfig, path: Path, original: dict,
		discovery: DiscoveryResult | None, source: LoadedDataset | None, loaded: LoadedDataset | None,
	) -> None:
		self._restoring = True
		try:
			self.session = AnalysisSession(config=deepcopy(config))
			self._clear_results()
			self.variable_list.setRowCount(0)
			self.metric_combo.clear()
			self.metric_combo.addItem("Select metric")
			self.phase_list.clear()
			self.zone_list.clear()
			self.baseline_run_combo.clear()
			self._source_loaded_dataset = source
			self._set_track_controls_visible(False)
			root_path = (
				config.dataset.dxpx_directory if config.dataset and config.dataset.converter == "python"
				else config.dataset.raw_directory if config.dataset else None
			)
			self._set_path_label(self.root_label, root_path)
			self._set_path_label(self.raw_label, config.dataset.raw_directory if config.dataset else None)
			self._set_path_label(self.dxpx_label, config.dataset.dxpx_directory if config.dataset else None)
			converter = config.dataset.converter if config.dataset else "matlab"
			self._active_converter = converter
			self.converter_toggle.setChecked(converter == "python")
			self._update_loader_controls(converter)
			if discovery:
				self._discovery_succeeded(discovery)
			if loaded:
				self._loading_succeeded(loaded)
				self._source_loaded_dataset = source
			self.session.config = config
			self.analysis_name.setText(config.name)
			self._restore_combo(self.metric_combo, config.metric, "Select metric")
			self._restore_combo(self.plot_combo, config.plot.plot_type)
			self.annotate_checkbox.setChecked(config.plot.annotate)
			self._restore_statistics(config.plot.statistics)
			self._restore_combo(self.baseline_combo, config.baseline.mode)
			self._restore_combo(self.baseline_run_combo, config.baseline.run_index)
			self._restore_combo(self.baseline_delta_combo, config.baseline.delta_mode)
			self._external_baseline_path = config.baseline.external_path
			self._set_path_label(self.external_baseline_label, config.baseline.external_path)
			self.external_laps_edit.setText(", ".join(str(index) for index in config.baseline.lap_indices))
			self.phase_operator.setCurrentText(config.filters.phase_operator)
			self.zone_operator.setCurrentText(config.filters.turn_zone_operator)
			self.category_operator.setCurrentText(config.filters.category_operator)
			self._restore_checks(self.phase_list, config.filters.phases)
			self._restore_checks(self.zone_list, config.filters.turn_zones)
			self._normalize_plot_statistics()
			if config.dataset and config.dataset.track_name:
				self._restore_combo(self.turn_zone_track_combo, config.dataset.track_name)
			for row, variable in enumerate(self.session.discovered_variables):
				saved = next((item for item in config.sweep_variables if item.path == variable.path), None)
				if saved:
					self.variable_list.cellWidget(row, 1).setCurrentText(saved.role)
					self.variable_list.cellWidget(row, 2).setText(saved.display_name or "")
					self.variable_list.cellWidget(row, 3).setText(saved.units or "")
			available = {variable.path for variable in self.session.discovered_variables}
			missing = [variable.path for variable in config.sweep_variables if variable.path not in available]
			for identifier in missing:
				row = self.variable_list.rowCount()
				self.variable_list.insertRow(row)
				self.variable_list.setItem(row, 0, QTableWidgetItem(f"Unavailable: {identifier}"))
			self.export_directory.setText(str(config.export.output_directory or ""))
			self._restore_combo(self.export_aspect, config.export.aspect_ratio)
			self.export_svg.setChecked("svg" in config.export.formats)
			self.export_png.setChecked("png" in config.export.formats)
			self.workspace_tabs.setCurrentIndex(0)
			self._document_path = path.resolve()
			self._saved_snapshot = original
			self.status_label.setText(
				"Analysis restored; review unavailable selections before Apply" if missing
				else "Analysis restored; review settings and Apply when ready"
			)
		finally:
			self._restoring = False
		self._document_changed()

	@staticmethod
	def _restore_combo(widget: QComboBox, value: object, empty_label: str = "Not selected") -> None:
		index = widget.findData(value)
		if index < 0:
			widget.addItem(f"{value} (unavailable)" if value is not None else empty_label, value)
			index = widget.count() - 1
		widget.setCurrentIndex(index)

	def _restore_checks(self, widget: QListWidget, names: tuple[str, ...]) -> None:
		available = {widget.item(index).text() for index in range(widget.count())}
		for name in names:
			if name not in available:
				self._add_checkable_item(widget, name)
				widget.item(widget.count() - 1).setToolTip("Saved selection unavailable until compatible source masks are loaded")
		for index in range(widget.count()):
			item = widget.item(index)
			item.setCheckState(Qt.CheckState.Checked if item.text() in names else Qt.CheckState.Unchecked)

	def _clear_results(self) -> None:
		self.session.result = None
		self._applied_config = None
		self.export_button.setEnabled(False)
		self.results_table.setRowCount(0)
		self.comparison_table.setRowCount(0)
		self.figure_canvas.figure.clear()
		self.figure_canvas.draw()
		self.results_label.setText("No analysis results for this configuration")

	def _choose_export_directory(self) -> None:
		path = QFileDialog.getExistingDirectory(self, "Choose figure export folder")
		if path:
			self.export_directory.setText(path)

	def _export_figure(self) -> None:
		if self._applied_config is None:
			return
		try:
			config = deepcopy(self._applied_config)
			config.export = self._snapshot_config().export
			if not config.export.formats or config.export.output_directory is None:
				raise ValueError("Choose an export folder and at least one format")
			filename = self._document_path.stem if self._document_path else "canopy_analysis"
			if any((config.export.output_directory / f"{filename}.{extension}").exists() for extension in config.export.formats):
				if QMessageBox.question(self, "Overwrite figures?", "Replace existing exported figures?") != QMessageBox.StandardButton.Yes:
					return
			paths = export_analysis(self.figure_canvas.figure, config, filename=filename)
			self.status_label.setText("Exported: " + ", ".join(str(path) for path in paths))
		except (OSError, ValueError, TypeError) as error:
			self.status_label.setText(f"Could not export figure: {error}")

	def _build_ui(self) -> None:
		root = QWidget()
		layout = QVBoxLayout(root)
		layout.setContentsMargins(14, 14, 14, 14)
		self.workspace_tabs = QTabWidget()
		self.workspace_tabs.addTab(self._build_controls(), "Analysis")
		self.workspace_tabs.addTab(self._build_results(), "Results")
		self.workspace_tabs.addTab(self._build_comparison(), "Comparison")
		layout.addWidget(self.workspace_tabs)
		self.setCentralWidget(root)
		self._build_status_dock()

	def _build_controls(self) -> QWidget:
		panel = QWidget()
		layout = QVBoxLayout(panel)

		title = QLabel("EXPLORATION PROCESSOR")
		title.setObjectName("title")
		layout.addWidget(title)
		intro = QLabel("Configure a sweep, then apply it to the loaded source data.")
		intro.setObjectName("muted")
		intro.setWordWrap(True)
		layout.addWidget(intro)

		top_row = QHBoxLayout()
		dataset = QGroupBox("Dataset")
		dataset.setObjectName("datasetGroup")
		dataset.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
		dataset_form = QFormLayout(dataset)
		self.analysis_name = QLineEdit("Exploration Analysis")
		dataset_form.addRow("Analysis name:", self.analysis_name)
		self.dataset_form = dataset_form
		converter_row = QWidget()
		converter_layout = QHBoxLayout(converter_row)
		converter_layout.setContentsMargins(0, 0, 0, 0)
		converter_layout.setSpacing(8)
		self.converter_label = QLabel("Converter?")
		self.converter_toggle = ConverterToggle()
		self.converter_toggle.toggled.connect(
			lambda checked: self._converter_changed("python" if checked else "matlab")
		)
		converter_layout.addWidget(self.converter_label)
		converter_layout.addWidget(self.converter_toggle)
		converter_layout.addStretch(1)
		dataset_form.addRow(converter_row)
		self.root_label = QLabel("No root selected")
		self.root_label.setObjectName("muted")
		self.root_label.setWordWrap(True)
		self.root_label.setToolTip("No root selected")
		self.raw_label = QLabel("Not detected")
		self.raw_label.setObjectName("muted")
		self.raw_label.setWordWrap(True)
		self.dxpx_label = QLabel("Not detected")
		self.dxpx_label.setObjectName("muted")
		self.dxpx_label.setWordWrap(True)
		self.select_root_button = QPushButton("Select raw study folder")
		self.select_root_button.setMinimumHeight(34)
		self.select_root_button.clicked.connect(self._select_raw_study)
		dataset_form.addRow(self.select_root_button)
		dataset_form.addRow("Study:", self.root_label)
		dataset_form.addRow("Raw:", self.raw_label)
		dataset_form.addRow("DXPX:", self.dxpx_label)
		self.choose_dxpx_button = QPushButton("Choose DXPX folder")
		self.choose_dxpx_button.setMinimumHeight(34)
		self.choose_dxpx_button.setEnabled(False)
		self.choose_dxpx_button.clicked.connect(self._choose_dxpx)
		dataset_form.addRow(self.choose_dxpx_button)
		self._update_loader_controls("matlab")
		top_row.addWidget(dataset, 1)

		variables = QGroupBox("Sweep variables")
		variables.setObjectName("sweepVariablesGroup")
		variables.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
		variables_layout = QVBoxLayout(variables)
		self.variable_list = SweepVariableTable()
		self.variable_list.setHorizontalHeaderLabels(["Variable", "Role", "Display name", "Units"])
		self.variable_list.setSelectionBehavior(QAbstractItemView.SelectRows)
		self.variable_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
		self.variable_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
		self.variable_list.setMinimumHeight(100)
		self.variable_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
		variables_layout.addWidget(self.variable_list)
		self.confirm_button = QPushButton("Confirm variables")
		self.confirm_button.setMinimumHeight(34)
		self.confirm_button.setEnabled(False)
		self.confirm_button.clicked.connect(self._confirm_variables)
		variables_layout.addWidget(self.confirm_button)
		top_row.addWidget(variables, 1)
		layout.addLayout(top_row, 2)

		bottom_row = QHBoxLayout()
		phases = QGroupBox("Phases")
		phases.setObjectName("phaseFiltersGroup")
		phases.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
		phases_form = QFormLayout(phases)
		zones = QGroupBox("Turn zones")
		zones.setObjectName("turnZonesGroup")
		zones.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
		zones_form = QFormLayout(zones)
		self.turn_zone_form = zones_form
		analysis = QGroupBox("Analysis settings")
		analysis.setObjectName("analysisSettingsGroup")
		analysis.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
		analysis_layout = QVBoxLayout(analysis)
		analysis_form = QFormLayout()
		analysis_layout.addLayout(analysis_form)
		self.analysis_form = analysis_form
		self.metric_combo = QComboBox()
		self.metric_combo.addItem("Select metric")
		self.plot_combo = QComboBox()
		for label, value in (("Suggested plot", "suggested"), ("Line", "line"), ("Scatter", "scatter"), ("Heatmap", "heatmap"), ("Faceted heatmap", "faceted_heatmap"), ("Parallel coordinates", "parallel_coordinates"), ("Bar", "bar")):
			self.plot_combo.addItem(label, value)
		self.plot_combo.currentIndexChanged.connect(self._plot_type_changed)
		self.statistic_list = QListWidget()
		self.statistic_list.setSelectionMode(QAbstractItemView.NoSelection)
		self.statistic_list.setMinimumHeight(80)
		self.statistic_list.setMaximumHeight(110)
		for label, value in (("Mean", "mean"), ("Median", "median"), ("Maximum", "maximum"), ("Minimum", "minimum"), ("Range", "range")):
			item = QListWidgetItem(label)
			item.setData(Qt.ItemDataRole.UserRole, value)
			item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
			item.setCheckState(Qt.CheckState.Checked if value == "mean" else Qt.CheckState.Unchecked)
			self.statistic_list.addItem(item)
		self.baseline_combo = QComboBox()
		self.baseline_combo.addItem("No baseline", "none")
		self.baseline_combo.addItem("Loaded run", "loaded_run")
		self.baseline_combo.addItem("External study", "external_study")
		self.baseline_combo.currentIndexChanged.connect(self._baseline_mode_changed)
		self.baseline_run_combo = QComboBox()
		self.external_baseline_button = QPushButton("Choose baseline DXPX file")
		self.external_baseline_button.clicked.connect(self._choose_external_baseline)
		self.external_baseline_label = QLabel("No external baseline selected")
		self.external_baseline_label.setWordWrap(True)
		self.external_laps_edit = QLineEdit("0")
		self.external_laps_edit.setToolTip("Zero-based lap indices, comma-separated")
		self.baseline_delta_combo = QComboBox()
		for label, value in (("Absolute difference", "absolute"), ("Percent difference", "percent")):
			self.baseline_delta_combo.addItem(label, value)
		self.baseline_delta_combo.setCurrentIndex(1)
		self._external_baseline_path: Path | None = None
		self.annotate_checkbox = QCheckBox("Show heatmap values")
		self.annotate_checkbox.setChecked(True)
		self.phase_list = QListWidget()
		self.phase_list.setSelectionMode(QAbstractItemView.NoSelection)
		self.phase_list.setMinimumHeight(80)
		self.phase_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
		self.zone_list = QListWidget()
		self.zone_list.setSelectionMode(QAbstractItemView.NoSelection)
		self.zone_list.setMinimumHeight(100)
		self.zone_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
		self.phase_operator = QComboBox()
		self.phase_operator.addItems(["or", "and"])
		self.zone_operator = QComboBox()
		self.zone_operator.addItems(["or", "and"])
		self.category_operator = QComboBox()
		self.category_operator.addItems(["and", "or"])
		self.detected_track_label = QLabel("Track has not been inspected")
		self.detected_track_label.setWordWrap(True)
		self.turn_zone_track_combo = QComboBox()
		self.prepare_turn_zones_button = QPushButton("Confirm track and add zones")
		self.prepare_turn_zones_button.clicked.connect(self._prepare_turn_zones)
		analysis_form.addRow("Metric:", self.metric_combo)
		analysis_form.addRow("Plot:", self.plot_combo)
		analysis_form.addRow("Statistics:", self.statistic_list)
		analysis_form.addRow(self.annotate_checkbox)
		analysis_form.addRow("Baseline:", self.baseline_combo)
		analysis_form.addRow("Baseline run:", self.baseline_run_combo)
		analysis_form.addRow("External file:", self.external_baseline_button)
		analysis_form.addRow("Selected file:", self.external_baseline_label)
		analysis_form.addRow("Lap indices (0-based):", self.external_laps_edit)
		analysis_form.addRow("Comparison:", self.baseline_delta_combo)
		phases_form.addRow("Select phases:", self.phase_list)
		phases_form.addRow("Phase logic:", self.phase_operator)
		zones_form.addRow("Detected track:", self.detected_track_label)
		zones_form.addRow("Track for zones:", self.turn_zone_track_combo)
		zones_form.addRow(self.prepare_turn_zones_button)
		zones_form.addRow("Select zones:", self.zone_list)
		zones_form.addRow("Zone logic:", self.zone_operator)
		analysis_form.addRow("Category logic:", self.category_operator)

		self.apply_button = QPushButton("Apply / Analyze")
		self.apply_button.setObjectName("applyButton")
		self.apply_button.clicked.connect(self._begin_analysis)
		analysis_layout.addWidget(self.apply_button)
		bottom_row.addWidget(phases, 1)
		bottom_row.addWidget(zones, 1)
		bottom_row.addWidget(analysis, 1)
		layout.addLayout(bottom_row, 3)
		self._baseline_mode_changed()
		self._set_track_controls_visible(False)
		return panel

	def _build_results(self) -> QWidget:
		panel = QWidget()
		layout = QVBoxLayout(panel)
		self.results_label = QLabel("Results canvas is ready for the first analysis.")
		layout.addWidget(self.results_label)
		self.figure_canvas = FigureCanvasQTAgg()
		self.figure_canvas.setMinimumHeight(300)
		layout.addWidget(self.figure_canvas, 1)
		self.results_table = QTableWidget(0, 0)
		self.results_table.setMinimumHeight(180)
		layout.addWidget(self.results_table)
		export_layout = QHBoxLayout()
		self.export_directory = QLineEdit()
		self.export_directory.setPlaceholderText("Figure export folder")
		export_folder_button = QPushButton("Choose export folder")
		export_folder_button.clicked.connect(self._choose_export_directory)
		self.export_aspect = QComboBox()
		self.export_aspect.setAccessibleName("Export aspect ratio")
		self.export_aspect.setToolTip("Export aspect ratio; size follows the current plot area")
		for aspect in EXPORT_ASPECT_RATIOS:
			self.export_aspect.addItem("Window" if aspect == "window" else aspect, aspect)
		self.export_svg = QCheckBox("SVG")
		self.export_png = QCheckBox("PNG")
		self.export_svg.setChecked(True)
		self.export_png.setChecked(True)
		self.export_button = QPushButton("Export Figure")
		self.export_button.setEnabled(False)
		self.export_button.clicked.connect(self._export_figure)
		for widget in (self.export_directory, export_folder_button, self.export_aspect, self.export_svg, self.export_png, self.export_button):
			export_layout.addWidget(widget)
		layout.addLayout(export_layout)
		return panel

	def _build_comparison(self) -> QWidget:
		panel = QWidget()
		layout = QVBoxLayout(panel)
		self.comparison_table = QTableWidget(0, 0)
		layout.addWidget(self.comparison_table)
		return panel

	def _build_status_dock(self) -> None:
		dock = QDockWidget("Diagnostics", self)
		dock.setAllowedAreas(Qt.BottomDockWidgetArea)
		content = QWidget()
		layout = QHBoxLayout(content)
		self.status_label = QLabel("Ready for a dataset")
		self.progress = QProgressBar()
		self.progress.setRange(0, 0)
		self.progress.setVisible(False)
		self.cancel_button = QPushButton("Cancel")
		self.cancel_button.setVisible(False)
		self.cancel_button.clicked.connect(self._cancel_analysis)
		layout.addWidget(self.status_label, 1)
		layout.addWidget(self.progress)
		layout.addWidget(self.cancel_button)
		dock.setWidget(content)
		self.addDockWidget(Qt.BottomDockWidgetArea, dock)

	def _select_raw_study(self) -> None:
		if self._thread is not None or not self._confirm_discard():
			return
		converter = self._selected_converter()
		prompt = (
			"Select one raw StudyName folder" if converter == "matlab"
			else "Select Python study directory"
		)
		path = QFileDialog.getExistingDirectory(self, prompt)
		if path:
			self.root_label.setText(path)
			self.root_label.setToolTip(path)
			self.session.begin_discovery()
			self.session.config = AnalysisConfig()
			self._document_path = None
			self._clear_results()
			self._source_loaded_dataset = None
			self._set_track_controls_visible(False)
			self.variable_list.clear()
			self.variable_list.setRowCount(0)
			self.raw_label.setText("Not detected")
			self.dxpx_label.setText("Not detected")
			self.choose_dxpx_button.setEnabled(False)
			self.confirm_button.setEnabled(False)
			self.status_label.setText("Discovering source data...")
			self._start_discovery(path)

	def _start_discovery(self, path: str) -> None:
		workbook = circuit_workbook(self.settings.value(RESOURCE_DIRECTORY_KEY, "", type=str))
		converter = self._selected_converter()

		def operation(token: CancellationToken, progress: object) -> DiscoveryResult:
			progress("Scanning source folders", 1, 2)
			if token.cancelled:
				return None
			result = discover_dataset(path, workbook, converter=converter)
			progress("Reading sweep metadata", 2, 2)
			return result

		self._thread, self._worker = start_worker(operation, start=False)
		self._worker.progress.connect(self._show_progress)
		self._worker.result_ready.connect(self._discovery_succeeded)
		self._worker.failed.connect(self._operation_failed)
		self._worker.cancelled.connect(self._operation_cancelled)
		self._thread.finished.connect(self._worker_finished)
		self.progress.setRange(0, 2)
		self.progress.setValue(0)
		self.progress.setVisible(True)
		self.cancel_button.setVisible(True)
		self.workspace_tabs.setEnabled(False)
		self._thread.start()

	def _show_progress(self, stage: str, value: int, total: int) -> None:
		self.session.update_progress(stage, value, total)
		self.status_label.setText(stage)
		self.progress.setRange(0, total)
		self.progress.setValue(value)

	def _discovery_succeeded(self, result: DiscoveryResult) -> None:
		self._active_converter = result.converter
		self._restoring = True
		try:
			self.converter_toggle.setChecked(result.converter == "python")
		finally:
			self._restoring = False
		self.select_root_button.setText(
			"Select raw study folder" if result.converter == "matlab" else "Select study directory"
		)
		self._update_loader_controls(result.converter)
		self.session.finish_discovery(result.variables, list(result.diagnostics), result)
		self._set_path_label(self.raw_label, result.raw_directory)
		self._set_path_label(self.dxpx_label, result.dxpx_directory)
		self.choose_dxpx_button.setEnabled(result.converter == "matlab" and result.raw_directory is not None)
		self.variable_list.clear()
		self.variable_list.setColumnCount(4)
		self.variable_list.setHorizontalHeaderLabels(["Variable", "Role", "Display name", "Units"])
		self.variable_list.setRowCount(len(result.variables))
		for row, variable in enumerate(result.variables):
			units = f" [{variable.units}]" if variable.units else ""
			self.variable_list.setItem(row, 0, QTableWidgetItem(f"{variable.path}{units} ({len(variable.values)} values)"))
			role = QComboBox()
			role.addItems(["unused", "x", "y", "facet", "color"])
			role.currentTextChanged.connect(lambda value, row=row: self._update_config_role(row, value))
			self.variable_list.setCellWidget(row, 1, role)
			for column, text in ((2, ""), (3, variable.units or "")):
				editor = QLineEdit(text)
				editor.textChanged.connect(self._document_changed)
				self.variable_list.setCellWidget(row, column, editor)
			role.currentIndexChanged.connect(self._document_changed)
		if not result.variables:
			self.variable_list.setRowCount(1)
			self.variable_list.setItem(0, 0, QTableWidgetItem("No sweep variables found"))
		self.confirm_button.setEnabled(
			bool(result.variables) and result.dxpx_directory is not None
			and (result.converter == "python" or result.raw_directory is not None)
		)
		self.status_label.setText(self._discovery_status(result))
		self.status_label.setToolTip("\n".join(result.diagnostics))
		self._document_changed()

	def _update_config_role(self, row: int, role: str) -> None:
		"""Keep visible role edits synchronized after variable confirmation."""

		if row >= len(self.session.discovered_variables):
			return
		path = self.session.discovered_variables[row].path
		for variable in self.session.config.sweep_variables:
			if variable.path == path:
				variable.role = role
				self._normalize_plot_statistics()
				return
		if role != "unused" and self.session.config.sweep_variables and not self._restoring:
			self.session.config.sweep_variables.append(SweepVariableConfig(
				path=path,
				display_name=self.variable_list.cellWidget(row, 2).text() or None,
				units=self.variable_list.cellWidget(row, 3).text() or None,
				role=role,
			))
		self._normalize_plot_statistics()

	def _choose_dxpx(self) -> None:
		if self._thread is not None:
			return
		path = QFileDialog.getExistingDirectory(self, "Select DXPX study folder")
		if not path:
			return
		result = self.session.discovery_result
		if not isinstance(result, DiscoveryResult):
			return
		updated = DiscoveryResult(
			root=result.root,
			dxpx_directory=Path(path),
			raw_directory=result.raw_directory,
			circuit_workbook=result.circuit_workbook,
			variables=result.variables,
			exploration=result.exploration,
			diagnostics=result.diagnostics,
			dxpx_candidates=result.dxpx_candidates,
			converter=result.converter,
		)
		self.session.discovery_result = updated
		if self.session.config.dataset:
			self.session.config.dataset.dxpx_directory = Path(path)
		self.session.loaded_dataset = None
		self._source_loaded_dataset = None
		self.session.state = SessionState.REVIEW_REQUIRED
		self.confirm_button.setEnabled(bool(updated.variables))
		self.dxpx_label.setText(path)
		self.dxpx_label.setToolTip(path)
		self.status_label.setText("Manual DXPX path selected; review and confirm")
		self._document_changed()

	def _set_path_label(self, label: QLabel, path: Path | None) -> None:
		"""Show the complete path in the wrapping label and its tooltip."""

		text = str(path) if path else "Not detected"
		label.setText(text)
		label.setToolTip(text)

	def _discovery_status(self, result: DiscoveryResult) -> str:
		if result.diagnostics:
			return f"Discovery complete with {len(result.diagnostics)} diagnostic(s)"
		return f"Discovered {len(result.variables)} sweep variable(s); review and confirm"

	def _confirm_variables(self) -> None:
		if self._thread is not None:
			return
		result = self.session.discovery_result
		if (
			not isinstance(result, DiscoveryResult) or result.dxpx_directory is None
			or (result.converter == "matlab" and result.raw_directory is None)
		):
			return
		selected_rows = sorted({index.row() for index in self.variable_list.selectionModel().selectedRows()})
		assigned_rows = {
			row for row in range(len(result.variables))
			if self.variable_list.cellWidget(row, 1).currentText() != "unused"
		}
		selected_rows = sorted(set(selected_rows) | assigned_rows)
		selected_rows = [row for row in selected_rows if row < len(result.variables)]
		if not selected_rows:
			self.status_label.setText("Select at least one sweep variable")
			return
		dataset = self.session.config.dataset
		reuse_loaded = (
			isinstance(self.session.loaded_dataset, LoadedDataset) and dataset is not None
			and dataset.dxpx_directory == result.dxpx_directory
			and dataset.raw_directory == result.raw_directory
			and dataset.circuit_workbook == result.circuit_workbook
			and dataset.converter == result.converter
		)
		if not reuse_loaded:
			self.session.config.dataset = DatasetConfig(
				dxpx_directory=result.dxpx_directory,
				raw_directory=result.raw_directory,
				circuit_workbook=result.circuit_workbook,
				converter=result.converter,
			)
		self.session.config.sweep_variables = []
		for row in selected_rows:
			role_widget = self.variable_list.cellWidget(row, 1)
			role = role_widget.currentText() if isinstance(role_widget, QComboBox) else "unused"
			self.session.config.sweep_variables.append(
				SweepVariableConfig(
					path=result.variables[row].path,
					display_name=self.variable_list.cellWidget(row, 2).text() or None,
					units=self.variable_list.cellWidget(row, 3).text() or None, role=role,
				)
			)
		self.session.mark_ready()
		self.confirm_button.setEnabled(False)
		if reuse_loaded:
			self.status_label.setText("Variables confirmed; loaded data and filters preserved. Apply when ready")
		else:
			self.status_label.setText("Loading simulation runs...")
			self._start_loading(result)
		self._document_changed()

	def _start_loading(self, discovery: DiscoveryResult) -> None:
		self.session.begin_loading()

		def operation(token: CancellationToken, progress: object) -> LoadedDataset:
			return load_dataset(discovery, lambda: token.cancelled, progress)

		self._thread, self._worker = start_worker(operation, start=False)
		self._worker.progress.connect(self._show_progress)
		self._worker.result_ready.connect(self._loading_succeeded)
		self._worker.failed.connect(self._operation_failed)
		self._worker.cancelled.connect(self._operation_cancelled)
		self._thread.finished.connect(self._worker_finished)
		self.progress.setVisible(True)
		self.cancel_button.setVisible(True)
		self.workspace_tabs.setEnabled(False)
		self._thread.start()

	def _loading_succeeded(self, loaded: LoadedDataset) -> None:
		self._source_loaded_dataset = loaded
		self.session.publish_loaded_dataset(loaded)
		self.metric_combo.clear()
		self.metric_combo.addItem("Select metric")
		for name, metric in loaded.metrics.items():
			self.metric_combo.addItem(f"{metric.label} [{metric.units}]", name)
		self.phase_list.clear()
		self.zone_list.clear()
		self.status_label.setToolTip("\n".join(loaded.diagnostics))
		self.zone_list.setEnabled(False)
		if loaded.runs:
			phase_names = sorted(
				name for name in loaded.runs[0].data
				if name.startswith("is") and not name.startswith("isTurnZone")
			)
			self._set_checkable_items(self.phase_list, phase_names)
			self._populate_zone_list(loaded)
			missing_zones = any(not run.turn_zone_names for run in loaded.runs)
			workbook = self.session.config.dataset.circuit_workbook if self.session.config.dataset else None
			if missing_zones and workbook is not None:
				try:
					tracks = list_circuit_names(workbook)
				except Exception as error:
					tracks = ()
					self.status_label.setToolTip(f"{self.status_label.toolTip()}\n{error}".strip())
				self.turn_zone_track_combo.clear()
				self.turn_zone_track_combo.addItem("Select track", None)
				for track in tracks:
					self.turn_zone_track_combo.addItem(track, track)
				detected_tracks = sorted({run.track_name for run in loaded.runs if run.track_name})
				if len(detected_tracks) == 1:
					detected = detected_tracks[0]
					self.detected_track_label.setText(f"DXPX Header.TrackName: {detected}")
					index = self.turn_zone_track_combo.findData(detected)
					if index >= 0:
						self.turn_zone_track_combo.setCurrentIndex(index)
				elif detected_tracks:
					self.detected_track_label.setText(
						"Multiple DXPX tracks: " + ", ".join(detected_tracks)
					)
				else:
					self.detected_track_label.setText("DXPX headers do not specify a track")
				self.prepare_turn_zones_button.setEnabled(bool(tracks))
				self.prepare_turn_zones_button.setText("Confirm track and add zones")
				self._set_track_controls_visible(True)
			else:
				self._set_track_controls_visible(False)
		self.zone_list.setEnabled(self.zone_list.count() > 0)
		if not self.zone_list.count():
			if self.session.config.dataset is None or self.session.config.dataset.circuit_workbook is None:
				self.zone_list.setToolTip("Configure the circuit folder in File > Settings, then reload the study")
			else:
				self.zone_list.setToolTip("Confirm a circuit above to generate turn-zone masks")
		self.baseline_run_combo.clear()
		for run in loaded.runs:
			self.baseline_run_combo.addItem(f"Run {run.path.parent.name}", run.run_index)
		self._baseline_mode_changed()
		if loaded.diagnostics:
			self.status_label.setText(f"Loaded {len(loaded.runs)} run(s) with {len(loaded.diagnostics)} diagnostic(s)")
		else:
			self.status_label.setText(f"Loaded {len(loaded.runs)} run(s); choose a metric and apply")

	def _populate_zone_list(self, loaded: LoadedDataset) -> None:
		self.zone_list.clear()
		if not loaded.runs:
			return
		available_zones = set(loaded.runs[0].turn_zone_names)
		for run in loaded.runs[1:]:
			available_zones.intersection_update(run.turn_zone_names)
		for name in loaded.runs[0].turn_zone_names:
			if name in available_zones:
				self._add_checkable_item(self.zone_list, name)
		self.zone_list.setEnabled(self.zone_list.count() > 0)
		self.zone_list.setToolTip(
			"" if self.zone_list.count() else "No turn-zone mask is available on every loaded run"
		)

	def _set_checkable_items(self, widget: QListWidget, names: list[str]) -> None:
		widget.clear()
		for name in names:
			self._add_checkable_item(widget, name)

	def _add_checkable_item(self, widget: QListWidget, name: str) -> None:
		item = QListWidgetItem(name)
		item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
		item.setCheckState(Qt.CheckState.Unchecked)
		widget.addItem(item)

	def _set_track_controls_visible(self, visible: bool) -> None:
		for widget in (
			self.detected_track_label,
			self.turn_zone_track_combo,
			self.prepare_turn_zones_button,
		):
			widget.setVisible(visible)
			label = self.turn_zone_form.labelForField(widget)
			if label is not None:
				label.setVisible(visible)

	def _prepare_turn_zones(self) -> None:
		if self._thread is not None:
			return
		loaded = self._source_loaded_dataset
		track_name = self.turn_zone_track_combo.currentData()
		dataset = self.session.config.dataset
		if loaded is None or dataset is None or dataset.circuit_workbook is None:
			self.status_label.setText("The central circuit workbook is unavailable")
			return
		if not track_name:
			self.status_label.setText("Select and confirm a circuit before adding turn zones")
			return
		self.session.config.dataset.track_name = str(track_name)
		self.session.config.dataset.confirmed_header_track = None
		self.session.config.dataset.confirmed_workbook_digest = None
		self._pending_zone_checks = self._checked_names(self.zone_list)
		self.prepare_turn_zones_button.setEnabled(False)
		self.status_label.setText(f"Adding turn zones for {track_name}...")

		def operation(token: CancellationToken, progress: object) -> LoadedDataset:
			if token.cancelled:
				return None
			return prepare_turn_zones(loaded, dataset.circuit_workbook, str(track_name))

		self._thread, self._worker = start_worker(operation, start=False)
		self._worker.result_ready.connect(self._turn_zones_succeeded)
		self._worker.failed.connect(self._operation_failed)
		self._worker.cancelled.connect(self._operation_cancelled)
		self._thread.finished.connect(self._worker_finished)
		self.progress.setVisible(True)
		self.cancel_button.setVisible(True)
		self.workspace_tabs.setEnabled(False)
		self._thread.start()

	def _turn_zones_succeeded(self, loaded: LoadedDataset) -> None:
		self.session.publish_loaded_dataset(loaded)
		self._populate_zone_list(loaded)
		self._restore_checks(self.zone_list, getattr(self, "_pending_zone_checks", ()))
		self.prepare_turn_zones_button.setEnabled(True)
		self.prepare_turn_zones_button.setText("Regenerate zones with selected track")
		track_name = self.session.config.dataset.track_name if self.session.config.dataset else ""
		detected_tracks = sorted(
			{run.track_name for run in self._source_loaded_dataset.runs if run.track_name}
		) if self._source_loaded_dataset else []
		detected_label = ", ".join(detected_tracks) if detected_tracks else "not specified"
		self.detected_track_label.setText(
			f"DXPX Header.TrackName: {detected_label}; zones use: {track_name}"
		)
		self.status_label.setText(
			f"Turn zones prepared for {track_name}: {self.zone_list.count()} shared zone(s)"
		)
		dataset = self.session.config.dataset
		if dataset and loaded.runs and all(run.turn_zone_names for run in loaded.runs) and len(detected_tracks) == 1:
			dataset.confirmed_header_track = detected_tracks[0]
			dataset.confirmed_workbook_digest = self._workbook_digest(dataset.circuit_workbook)
		self._document_changed()

	def _operation_failed(self, message: str) -> None:
		self.session.fail(message)
		self.prepare_turn_zones_button.setEnabled(self._source_loaded_dataset is not None)
		self.status_label.setText(f"Operation failed: {message}")

	def _operation_cancelled(self) -> None:
		self.session.complete_cancellation()
		self.prepare_turn_zones_button.setEnabled(self._source_loaded_dataset is not None)
		self.status_label.setText("Operation cancelled; previous results are preserved")

	def _worker_finished(self) -> None:
		self.progress.setVisible(False)
		self.cancel_button.setVisible(False)
		self._worker = None
		self._thread = None
		self.workspace_tabs.setEnabled(True)
		callback, self._after_worker = self._after_worker, None
		if callback is not None:
			callback()

	def closeEvent(self, event: QCloseEvent) -> None:
		"""Stop an active operation before the window and its Qt objects close."""

		if self._thread is not None:
			self.status_label.setText("Wait for the current operation or cancel it before closing")
			event.ignore()
			return
		if not self._confirm_discard():
			event.ignore()
			return
		event.accept()

	def _begin_analysis(self) -> None:
		if self._thread is not None:
			return
		if self.session.state not in {SessionState.READY, SessionState.RESULTS_AVAILABLE}:
			self.status_label.setText("Review the discovered variables before applying analysis")
			return
		loaded = self.session.loaded_dataset
		if not isinstance(loaded, LoadedDataset):
			self.status_label.setText("Load the dataset before applying analysis")
			return
		metric_name = self.metric_combo.currentData()
		if not metric_name:
			self.status_label.setText("Select a metric before applying analysis")
			return
		try:
			config = self._snapshot_config()
			config.validate_ready()
			available_paths = {variable.path for variable in self.session.discovered_variables}
			missing = {variable.path for variable in config.sweep_variables} - available_paths
			if missing:
				raise ValueError(f"Saved variables are unavailable; reconfirm selections: {', '.join(sorted(missing))}")
			if config.metric not in loaded.metrics:
				raise ValueError("The saved metric is unavailable; choose a compatible metric")
			if config.filters.turn_zones and self._source_loaded_dataset and any(
				not run.turn_zone_names for run in self._source_loaded_dataset.runs
			):
				if not config.dataset.confirmed_header_track:
					raise ValueError("Confirm the selected circuit before applying generated turn-zone filters")
			for run in loaded.runs:
				missing_masks = set(config.filters.phases + config.filters.turn_zones) - set(run.data)
				if missing_masks:
					raise ValueError(f"Unavailable filters: {', '.join(sorted(missing_masks))}")
			self.session.config = config
		except (ValueError, TypeError) as error:
			self.status_label.setText(str(error))
			return
		self.session.begin_analysis()
		self.status_label.setText("Analyzing selected metric...")
		self._start_analysis(loaded)

	def _start_analysis(self, loaded: LoadedDataset) -> None:
		config = deepcopy(self.session.config)
		self._analysis_config = config
		discovered_variables = self.session.discovered_variables

		def operation(token: CancellationToken, progress: object) -> AnalysisOutput:
			if token.cancelled:
				return None
			return analyze_loaded_dataset(loaded, config, discovered_variables, progress)

		self._thread, self._worker = start_worker(operation, start=False)
		self._worker.progress.connect(self._show_progress)
		self._worker.result_ready.connect(self._analysis_succeeded)
		self._worker.failed.connect(self._operation_failed)
		self._worker.cancelled.connect(self._operation_cancelled)
		self._thread.finished.connect(self._worker_finished)
		self.progress.setRange(0, 3)
		self.progress.setValue(0)
		self.progress.setVisible(True)
		self.cancel_button.setVisible(True)
		self.workspace_tabs.setEnabled(False)
		self._thread.start()

	def _analysis_succeeded(self, output: AnalysisOutput) -> None:
		self.session.publish_result(output)
		self._applied_config = deepcopy(self._analysis_config or self.session.config)
		config = self._applied_config
		labels = {
			variable.path: variable.label + (f" [{variable.units}]" if variable.units else "")
			for variable in config.sweep_variables
		}
		figure = render_plot_data(
			output.plot_data, scatter=config.plot.plot_type == "scatter",
			annotate=config.plot.annotate, labels=labels, filters=config.filters,
		)
		previous_canvas = self.figure_canvas
		self.figure_canvas = FigureCanvasQTAgg(figure)
		self.figure_canvas.setMinimumHeight(previous_canvas.minimumHeight())
		self.figure_canvas.setSizePolicy(previous_canvas.sizePolicy())
		previous_canvas.parentWidget().layout().replaceWidget(previous_canvas, self.figure_canvas)
		previous_canvas.hide()
		previous_canvas.deleteLater()
		self.figure_canvas.show()
		self.figure_canvas.draw_idle()
		self.results_label.setText(f"{output.metric_name}: {len(output.rows)} analyzed run(s)")
		self._populate_results_table(output)
		self._populate_comparison_table(output)
		self.export_button.setEnabled(True)

	def _baseline_mode_changed(self, *_args: object) -> None:
		mode = self.baseline_combo.currentData()
		for widget, visible in (
			(self.baseline_run_combo, mode == "loaded_run"),
			(self.external_baseline_button, mode == "external_study"),
			(self.external_baseline_label, mode == "external_study"),
			(self.external_laps_edit, mode == "external_study"),
			(self.baseline_delta_combo, mode != "none"),
		):
			widget.setVisible(visible)
			label = self.analysis_form.labelForField(widget)
			if label is not None:
				label.setVisible(visible)

	def _choose_external_baseline(self) -> None:
		path, _ = QFileDialog.getOpenFileName(
			self,
			"Select external baseline DXPX file",
			"",
			"DXPX files (*.dXpx *.DXPX)",
		)
		if not path:
			return
		self._external_baseline_path = Path(path)
		self._set_path_label(self.external_baseline_label, self._external_baseline_path)

	def _baseline_config(self) -> BaselineConfig:
		mode = self.baseline_combo.currentData()
		delta_mode = self.baseline_delta_combo.currentData()
		try:
			lap_indices = tuple(int(value.strip()) for value in self.external_laps_edit.text().split(",") if value.strip())
		except ValueError as error:
			raise ValueError("Lap indices must be comma-separated zero-based integers") from error
		return BaselineConfig(
			mode=mode,
			run_index=self.baseline_run_combo.currentData(),
			external_path=self._external_baseline_path,
			lap_indices=lap_indices,
			delta_mode=delta_mode,
		)

	def _populate_comparison_table(self, output: AnalysisOutput) -> None:
		if not output.compared_rows:
			self.comparison_table.clear()
			self.comparison_table.setRowCount(0)
			self.comparison_table.setColumnCount(0)
			return
		config = self._applied_config or self.session.config
		paths = [variable.path for variable in config.sweep_variables]
		statistics = config.plot.statistics
		default_mean = statistics == ("mean",)
		metric_headers = ["Metric"] if default_mean else [f"Metric ({name.title()})" for name in statistics]
		baseline_headers = ["Baseline"] if default_mean else [f"Baseline ({name.title()})" for name in statistics]
		delta_suffix = " (%)" if config.baseline.delta_mode == "percent" else ""
		delta_headers = ["Delta (%)" if config.baseline.delta_mode == "percent" else "Delta"] if default_mean else [
			f"Delta ({name.title()}){delta_suffix}" for name in statistics
		]
		headers = paths + ["Run"] + metric_headers + baseline_headers + delta_headers
		self.comparison_table.setColumnCount(len(headers))
		self.comparison_table.setHorizontalHeaderLabels(headers)
		self.comparison_table.setRowCount(len(output.compared_rows))
		metric_start = len(paths) + 1
		baseline_start = metric_start + len(statistics)
		delta_start = baseline_start + len(statistics)
		for row_index, compared in enumerate(output.compared_rows):
			row = compared.row
			for column, path in enumerate(paths):
				self.comparison_table.setItem(
					row_index, column, QTableWidgetItem(_format_sweep_value(row.sweep_values[path]))
				)
			self.comparison_table.setItem(row_index, len(paths), QTableWidgetItem(str(row.run_index)))
			for index, statistic in enumerate(statistics):
				metric_value = row.metric_result.statistics.get(
					statistic,
					row.metric_result.value if row.metric_result.method == statistic else float("nan"),
				)
				baseline_value = compared.baseline.statistics.get(
					statistic,
					compared.baseline.value if compared.baseline.method == statistic else float("nan"),
				)
				self.comparison_table.setItem(
					row_index, metric_start + index, QTableWidgetItem(f"{metric_value:.6g}")
				)
				self.comparison_table.setItem(
					row_index, baseline_start + index, QTableWidgetItem(f"{baseline_value:.6g}")
				)
				delta_value, valid = compared.deltas.get(statistic, (compared.delta, compared.baseline_valid))
				delta = f"{delta_value:.6g}" if valid else "Invalid"
				self.comparison_table.setItem(row_index, delta_start + index, QTableWidgetItem(delta))

	def _populate_results_table(self, output: AnalysisOutput) -> None:
		config = self._applied_config or self.session.config
		paths = [variable.path for variable in config.sweep_variables]
		statistics = config.plot.statistics
		statistic_headers = ["Value"] if statistics == ("mean",) else [name.title() for name in statistics]
		self.results_table.setColumnCount(len(paths) + 2 + len(statistics))
		self.results_table.setHorizontalHeaderLabels(paths + ["Run"] + statistic_headers + ["Samples"])
		self.results_table.setRowCount(len(output.rows))
		for row_index, row in enumerate(output.rows):
			for column, path in enumerate(paths):
				self.results_table.setItem(row_index, column, QTableWidgetItem(_format_sweep_value(row.sweep_values[path])))
			self.results_table.setItem(row_index, len(paths), QTableWidgetItem(str(row.run_index)))
			for index, statistic in enumerate(statistics):
				value = row.metric_result.statistics.get(
					statistic,
					row.metric_result.value if row.metric_result.method == statistic else float("nan"),
				)
				self.results_table.setItem(
					row_index, len(paths) + 1 + index, QTableWidgetItem(f"{value:.6g}")
				)
			self.results_table.setItem(
				row_index, len(paths) + 1 + len(statistics),
				QTableWidgetItem(str(row.metric_result.selected_samples)),
			)

	def _cancel_analysis(self) -> None:
		if self._worker is not None:
			self._worker.request_cancel()
		self.session.request_cancel()
		self.status_label.setText("Cancellation requested; finishing current operation")