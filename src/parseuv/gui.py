"""
PyQt6 Drag-and-Drop GUI application for parseUV spectrometer file reader.
"""

from __future__ import annotations

import html
import os
import sys
from dataclasses import dataclass

import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QIcon,
    QKeySequence,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .__about__ import __author__, __email__, __version__
from .parser import SUPPORTED_EXTENSIONS, CaryFile, parse_uv
from .spectrum import Spectrum, is_background_spectrum, spectra_to_dataframe
from .style import get_style_path

_SAMPLE_COLORS = [
    "#1f77b4",
    "#ff7f0e",
    "#d62728",
    "#9467bd",
    "#8c564b",
    "#e377c2",
    "#17becf",
]
_BG_COLORS = ["#2ca02c", "#7f7f7f", "#bcbd22", "#4b5563"]

_FILE_DIALOG_FILTER = (
    "All Supported Files (*.DSW *.BSW *.SPC *.JWS *.SP *.JDX *.DX *.CSV "
    "*.dsw *.bsw *.spc *.jws *.sp *.jdx *.dx *.csv);;"
    "Varian/Agilent Cary (*.DSW *.BSW *.CSV *.dsw *.bsw *.csv);;"
    "Shimadzu / Galactic (*.SPC *.spc);;"
    "JASCO (*.JWS *.jws);;"
    "PerkinElmer (*.SP *.sp);;"
    "JCAMP-DX (*.JDX *.DX *.jdx *.dx);;"
    "All Files (*)"
)


@dataclass
class _TraceEntry:
    spectrum: Spectrum
    source_name: str
    is_bg: bool
    visible: bool = True
    color: str = "#1f77b4"


def _expand_dropped_paths(urls) -> list[str]:
    """Extracts supported file paths from dropped URLs, skipping CSVs inside directory drops."""
    dir_exts = tuple(ext for ext in SUPPORTED_EXTENSIONS if ext != ".csv")
    skip_dirs = {"csv", "png", "pdf", "svg"}
    paths: list[str] = []
    for url in urls:
        local = url.toLocalFile()
        if not local:
            continue
        if os.path.isdir(local):
            for fname in sorted(os.listdir(local)):
                if fname.lower() in skip_dirs:
                    continue
                full = os.path.join(local, fname)
                if os.path.isfile(full) and fname.lower().endswith(dir_exts):
                    paths.append(full)
        elif os.path.isfile(local) and local.lower().endswith(SUPPORTED_EXTENSIONS):
            paths.append(local)
    return paths


class DropZoneWidget(QFrame):
    """
    Drag-and-Drop zone widget accepting supported spectrometer files and folders.
    """

    file_dropped = pyqtSignal(str)
    files_dropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setFrameStyle(QFrame.Shape.StyledPanel | QFrame.Shadow.Sunken)
        self.setLineWidth(2)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setContentsMargins(30, 30, 30, 30)

        self.label_icon = QLabel("📁", self)
        self.label_icon.setFont(QFont("Segoe UI", 36))
        self.label_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.label_text = QLabel(
            "Drag & Drop Spectrometer File(s) or a Folder Here\n"
            "(.DSW, .BSW, .SPC, .JWS, .SP, .JDX, .CSV)",
            self,
        )
        self.label_text.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.label_text.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.btn_browse = QPushButton("Browse File(s)...", self)
        self.btn_browse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_browse.clicked.connect(self._on_browse_clicked)

        layout.addWidget(self.label_icon)
        layout.addWidget(self.label_text)
        layout.addSpacing(10)
        layout.addWidget(self.btn_browse, alignment=Qt.AlignmentFlag.AlignCenter)

        self._set_idle_style()

    def _set_idle_style(self):
        self.setStyleSheet("""
            QFrame {
                border: 2px dashed #007acc;
                border-radius: 12px;
                background-color: #f8fafc;
            }
            QLabel {
                color: #334155;
            }
            QPushButton {
                background-color: #007acc;
                color: white;
                font-weight: bold;
                border-radius: 6px;
                padding: 8px 18px;
            }
            QPushButton:hover {
                background-color: #005999;
            }
        """)

    def _set_hover_style(self):
        self.setStyleSheet("""
            QFrame {
                border: 2px dashed #16a34a;
                border-radius: 12px;
                background-color: #f0fdf4;
            }
            QLabel {
                color: #15803d;
            }
        """)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls() and _expand_dropped_paths(event.mimeData().urls()):
            event.acceptProposedAction()
            self._set_hover_style()
            return
        event.ignore()

    def dragLeaveEvent(self, event):
        self._set_idle_style()

    def dropEvent(self, event: QDropEvent):
        self._set_idle_style()
        if event.mimeData().hasUrls():
            paths = _expand_dropped_paths(event.mimeData().urls())
            if paths:
                self.file_dropped.emit(paths[0])
                self.files_dropped.emit(paths)
                event.acceptProposedAction()
                return

    def _on_browse_clicked(self):
        filepaths, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Spectrometer Data File(s)",
            "",
            _FILE_DIALOG_FILTER,
        )
        if filepaths:
            self.file_dropped.emit(filepaths[0])
            self.files_dropped.emit(filepaths)


class MplPlotWidget(QWidget):
    """
    Encapsulates Matplotlib Canvas, PyQt Navigation Toolbar, live cursor readout,
    and acquisition metadata display.
    """

    cursor_moved = pyqtSignal(float, float, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        style_path = get_style_path("regular")
        if style_path.exists():
            with plt.style.context(str(style_path)):
                self.fig = plt.figure(figsize=(8, 5))
        else:
            self.fig = plt.figure(figsize=(8, 5))

        self.canvas = FigureCanvasQTAgg(self.fig)
        self.toolbar = NavigationToolbar2QT(self.canvas, self)
        self._ax_labels: dict[object, str] = {}
        self.canvas.mpl_connect("motion_notify_event", self._on_mouse_move)

        # Metadata display text block below plot
        self.metadata_group = QFrame(self)
        self.metadata_group.setObjectName("MetadataPanel")
        self.metadata_group.setStyleSheet("""
            QFrame#MetadataPanel {
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                background-color: #f8fafc;
            }
        """)

        meta_layout = QVBoxLayout(self.metadata_group)
        meta_layout.setContentsMargins(10, 8, 10, 8)
        meta_layout.setSpacing(6)

        self.lbl_metadata_title = QLabel("File & Acquisition Metadata", self.metadata_group)
        self.lbl_metadata_title.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        self.lbl_metadata_title.setStyleSheet("color: #334155; font-weight: bold;")

        self.txt_metadata = QTextEdit(self.metadata_group)
        self.txt_metadata.setReadOnly(True)
        self.txt_metadata.setMinimumHeight(80)
        self.txt_metadata.setMaximumHeight(160)
        self.txt_metadata.setFont(QFont("Segoe UI", 9))
        self.txt_metadata.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.txt_metadata.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.txt_metadata.setStyleSheet("""
            QTextEdit {
                background-color: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: 6px;
                padding: 6px 8px;
                color: #1e293b;
            }
        """)
        meta_layout.addWidget(self.lbl_metadata_title)
        meta_layout.addWidget(self.txt_metadata)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.toolbar)
        layout.addWidget(self.canvas, stretch=1)
        layout.addWidget(self.metadata_group)

        self.clear_plot()

    def _on_mouse_move(self, event) -> None:
        if event.inaxes is not None and event.xdata is not None and event.ydata is not None:
            y_lbl = self._ax_labels.get(event.inaxes, "Absorbance")
            self.cursor_moved.emit(float(event.xdata), float(event.ydata), y_lbl)

    def clear_plot(self):
        style_path = get_style_path("regular")
        ctx = plt.style.context(str(style_path)) if style_path.exists() else None

        def _render():
            self.fig.clear()
            self._ax_labels.clear()
            ax = self.fig.add_subplot(111)
            ax.axhline(0, color="0.75", linewidth=0.75, linestyle="-")
            ax.set_xlabel("Wavelength (nm)", fontweight="bold")
            ax.set_ylabel("Absorbance", fontweight="bold")
            ax.set_title("No Data Loaded", color="#64748b")
            self._ax_labels[ax] = "Absorbance"
            self.fig.subplots_adjust(top=0.93, bottom=0.150, left=0.1, right=0.96)
            self.canvas.draw()

        if ctx is not None:
            with ctx:
                _render()
        else:
            _render()

        self.txt_metadata.setHtml(
            "<span style='color: #64748b; font-style: italic;'>No additional metadata available</span>"
        )

    def update_metadata_display(self, cary_file: CaryFile | None):
        if cary_file is None:
            self.txt_metadata.setHtml(
                "<span style='color: #64748b; font-style: italic;'>No additional metadata available</span>"
            )
            return

        header = cary_file.header
        fields = []

        label_map = [
            ("software", "Software"),
            ("instrument", "Instrument"),
            ("instrument_type", "Instrument Model"),
            ("date_time", "Acquisition Date/Time"),
            ("scan_rate", "Scan Rate"),
            ("scan_speed", "Scan Speed"),
            ("ave_time", "Ave. Time"),
            ("slit_width", "Slit Width / SBW"),
            ("path_length", "Path Length"),
            ("scan_mode", "Scan Mode"),
            ("measuring_mode", "Measuring Mode"),
            ("default_start_wavelength", "Start Wavelength"),
            ("default_end_wavelength", "End Wavelength"),
            ("default_num_points", "Data Points"),
            ("default_step_size", "Step Size"),
            ("history", "History"),
        ]

        seen_keys = set()
        for key, label in label_map:
            if key in header and header[key] is not None:
                val = header[key]
                if isinstance(val, float):
                    val_str = (
                        f"{val:.2f} nm" if "wavelength" in key or "step" in key else f"{val:.2f}"
                    )
                elif isinstance(val, list):
                    val_str = ", ".join(str(v) for v in val[:5])
                else:
                    val_str = str(val)
                fields.append(f"<b>{html.escape(label)}:</b> {html.escape(val_str)}")
                seen_keys.add(key)

        if cary_file.spectra:
            s0 = cary_file.spectra[0]
            s_meta = s0.metadata
            for k in ["scan_rate", "ave_time", "slit_width", "date_time", "instrument", "software"]:
                if k not in seen_keys and k in s_meta and s_meta[k]:
                    label = k.replace("_", " ").title()
                    fields.append(f"<b>{html.escape(label)}:</b> {html.escape(str(s_meta[k]))}")
                    seen_keys.add(k)

        if not fields:
            self.txt_metadata.setHtml(
                "<span style='color: #64748b; font-style: italic;'>No additional metadata available</span>"
            )
        else:
            chunk_size = 3
            lines = []
            for i in range(0, len(fields), chunk_size):
                lines.append(" &bull; ".join(fields[i : i + chunk_size]))
            self.txt_metadata.setHtml("<br>".join(lines))

    def plot_traces(
        self,
        cary_file: CaryFile | None,
        sample_traces: list[_TraceEntry],
        bg_traces: list[_TraceEntry],
        title_override: str | None = None,
        multi_file: bool = False,
    ) -> None:
        style_path = get_style_path("regular")
        ctx = plt.style.context(str(style_path)) if style_path.exists() else None

        visible_samples = [t for t in sample_traces if t.visible]
        visible_bgs = [t for t in bg_traces if t.visible]

        def _label(t: _TraceEntry) -> str:
            return f"[{t.source_name}] {t.spectrum.title}" if multi_file else t.spectrum.title

        def _render() -> None:
            self.fig.clear()
            self._ax_labels.clear()

            sample_units = {t.spectrum.y_label for t in visible_samples}
            sample_ylabel = next(iter(sample_units)) if len(sample_units) == 1 else "Absorbance"
            plot_title = title_override or (
                f"{cary_file.file_type} Spectra - {cary_file.header['filename']}"
                if cary_file is not None
                else "Spectra Overlay"
            )

            if visible_bgs:
                gs = self.fig.add_gridspec(2, 1, height_ratios=[3, 1], hspace=0.08)
                ax1 = self.fig.add_subplot(gs[0])
                ax2 = self.fig.add_subplot(gs[1], sharex=ax1)

                for t in visible_samples:
                    ax1.plot(
                        t.spectrum.wavelengths,
                        t.spectrum.absorbances,
                        label=_label(t),
                        color=t.color,
                        linewidth=1.8,
                    )

                ax1.axhline(0, color="0.75", linewidth=0.75, linestyle="-")
                ax1.set_ylabel(sample_ylabel, fontweight="bold")
                ax1.set_title(plot_title, fontweight="bold")
                if visible_samples:
                    ax1.legend(loc="best")
                plt.setp(ax1.get_xticklabels(), visible=False)
                self._ax_labels[ax1] = sample_ylabel

                for t in visible_bgs:
                    ax2.plot(
                        t.spectrum.wavelengths,
                        t.spectrum.absorbances,
                        label=_label(t),
                        color=t.color,
                        linestyle="--",
                        linewidth=1.4,
                    )

                ax2.axhline(0, color="0.75", linewidth=0.75, linestyle="-")
                ax2.set_xlabel("Wavelength (nm)", fontweight="bold")
                ax2.set_ylabel("Baseline Abs.", fontweight="bold")
                ax2.legend(loc="best")
                self._ax_labels[ax2] = "Baseline"

                self.fig.subplots_adjust(top=0.93, bottom=0.150, left=0.1, right=0.96, hspace=0.08)
                self.fig.align_ylabels([ax1, ax2])
            else:
                ax1 = self.fig.add_subplot(111)
                for t in visible_samples:
                    ax1.plot(
                        t.spectrum.wavelengths,
                        t.spectrum.absorbances,
                        label=_label(t),
                        color=t.color,
                        linewidth=1.8,
                    )

                ax1.axhline(0, color="0.75", linewidth=0.75, linestyle="-")
                ax1.set_xlabel("Wavelength (nm)", fontweight="bold")
                ax1.set_ylabel(sample_ylabel, fontweight="bold")
                ax1.set_title(plot_title, fontweight="bold")
                if visible_samples:
                    ax1.legend(loc="best")
                else:
                    ax1.text(
                        0.5,
                        0.5,
                        "All traces hidden",
                        transform=ax1.transAxes,
                        ha="center",
                        va="center",
                        color="#64748b",
                    )
                self._ax_labels[ax1] = sample_ylabel
                self.fig.subplots_adjust(top=0.93, bottom=0.150, left=0.1, right=0.96)

            self.canvas.draw()

        if ctx is not None:
            with ctx:
                _render()
        else:
            _render()

        self.update_metadata_display(cary_file)

    def plot_cary_file(
        self,
        cary_file: CaryFile,
        sample_spectra: list[Spectrum],
        bg_spectra: list[Spectrum],
    ):
        """Backwards-compatible wrapper to plot sample and background spectra lists."""
        fname = cary_file.header.get("filename", "")
        s_entries = [
            _TraceEntry(
                spectrum=s,
                source_name=fname,
                is_bg=False,
                visible=True,
                color=_SAMPLE_COLORS[i % len(_SAMPLE_COLORS)],
            )
            for i, s in enumerate(sample_spectra)
        ]
        b_entries = [
            _TraceEntry(
                spectrum=s,
                source_name=fname,
                is_bg=True,
                visible=True,
                color=_BG_COLORS[i % len(_BG_COLORS)],
            )
            for i, s in enumerate(bg_spectra)
        ]
        self.plot_traces(cary_file, s_entries, b_entries)


def get_app_icon() -> QIcon:
    """Helper to locate and return the application QIcon."""
    res_dir = os.path.join(os.path.dirname(__file__), "resources")
    order = ["icon.ico", "icon.png"] if sys.platform == "win32" else ["icon.png", "icon.ico"]
    for fname in order:
        ipath = os.path.join(res_dir, fname)
        if os.path.isfile(ipath):
            return QIcon(ipath)
    return QIcon()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("parseUV Spectrometer File Reader")
        self.setWindowIcon(get_app_icon())
        self.setAcceptDrops(True)
        self.resize(1180, 860)

        self.current_file: CaryFile | None = None
        self.loaded_files: list[CaryFile] = []
        self._traces: list[_TraceEntry] = []
        self.sample_spectra: list[Spectrum] = []
        self.bg_spectra: list[Spectrum] = []

        self._init_ui()

    def _init_ui(self):
        self._create_menu_bar()
        central_widget = QWidget(self)
        self.setCentralWidget(central_widget)

        main_layout = QVBoxLayout(central_widget)

        self.lbl_file_info = QLabel(
            "No file loaded. Drag & drop spectrometer file(s) (.DSW, .BSW, .SPC, .JWS, .SP, .JDX, .CSV) or a folder below.",
            self,
        )
        self.lbl_file_info.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        self.lbl_file_info.setStyleSheet(
            "padding: 8px; background-color: #e2e8f0; border-radius: 6px; color: #1e293b;"
        )

        self.drop_zone = DropZoneWidget(self)
        self.drop_zone.files_dropped.connect(lambda paths: self.load_files(paths, append=False))

        self.plot_widget = MplPlotWidget(self)
        self.plot_widget.cursor_moved.connect(self._on_cursor_moved)

        # Trace management side panel
        self.trace_panel = QFrame(self)
        self.trace_panel.setObjectName("TracePanel")
        self.trace_panel.setMinimumWidth(260)
        self.trace_panel.setMaximumWidth(380)
        self.trace_panel.setStyleSheet("""
            QFrame#TracePanel {
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                background-color: #f8fafc;
            }
        """)
        trace_layout = QVBoxLayout(self.trace_panel)
        trace_layout.setContentsMargins(8, 8, 8, 8)
        trace_layout.setSpacing(6)

        lbl_traces = QLabel("Loaded Traces", self.trace_panel)
        lbl_traces.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        lbl_traces.setStyleSheet("color: #334155;")
        trace_layout.addWidget(lbl_traces)

        self.trace_table = QTableWidget(0, 2, self.trace_panel)
        self.trace_table.setHorizontalHeaderLabels(["Trace", "Role"])
        self.trace_table.verticalHeader().setVisible(False)
        self.trace_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.trace_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.trace_table.itemChanged.connect(self._on_trace_item_changed)
        trace_layout.addWidget(self.trace_table, stretch=1)

        self.plot_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.plot_splitter.addWidget(self.plot_widget)
        self.plot_splitter.addWidget(self.trace_panel)
        self.plot_splitter.setStretchFactor(0, 4)
        self.plot_splitter.setStretchFactor(1, 1)

        btn_layout = QHBoxLayout()

        self.btn_add_files = QPushButton("➕ Add / Overlay File(s)", self)
        self.btn_add_files.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        self.btn_add_files.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_files.setStyleSheet("""
            QPushButton {
                background-color: #0284c7; color: white; border-radius: 6px; padding: 10px 16px;
            }
            QPushButton:hover { background-color: #0369a1; }
            QPushButton:disabled { background-color: #94a3b8; }
        """)
        self.btn_add_files.setEnabled(False)
        self.btn_add_files.clicked.connect(self.add_files_dialog)

        self.btn_export_spectra = QPushButton("📊 Export Spectra as CSV", self)
        self.btn_export_spectra.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        self.btn_export_spectra.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_spectra.setStyleSheet("""
            QPushButton {
                background-color: #2563eb; color: white; border-radius: 6px; padding: 10px 16px;
            }
            QPushButton:hover { background-color: #1d4ed8; }
            QPushButton:disabled { background-color: #94a3b8; }
        """)
        self.btn_export_spectra.setEnabled(False)
        self.btn_export_spectra.clicked.connect(self.export_spectra_csv)

        self.btn_export_bg = QPushButton("🧪 Export Background as CSV", self)
        self.btn_export_bg.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        self.btn_export_bg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_bg.setStyleSheet("""
            QPushButton {
                background-color: #059669; color: white; border-radius: 6px; padding: 10px 16px;
            }
            QPushButton:hover { background-color: #047857; }
            QPushButton:disabled { background-color: #94a3b8; }
        """)
        self.btn_export_bg.setEnabled(False)
        self.btn_export_bg.clicked.connect(self.export_bg_csv)

        self.btn_export_plot = QPushButton("🖼️ Export Plot...", self)
        self.btn_export_plot.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        self.btn_export_plot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_plot.setStyleSheet("""
            QPushButton {
                background-color: #7c3aed; color: white; border-radius: 6px; padding: 10px 16px;
            }
            QPushButton:hover { background-color: #6d28d9; }
            QPushButton:disabled { background-color: #94a3b8; }
        """)
        self.btn_export_plot.setEnabled(False)
        self.btn_export_plot.clicked.connect(self.export_plot_image)

        self.btn_reset = QPushButton("🔄 Reset", self)
        self.btn_reset.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        self.btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset.setStyleSheet("""
            QPushButton {
                background-color: #dc2626; color: white; border-radius: 6px; padding: 10px 16px;
            }
            QPushButton:hover { background-color: #b91c1c; }
        """)
        self.btn_reset.clicked.connect(self.reset_all)

        btn_layout.addWidget(self.btn_add_files)
        btn_layout.addWidget(self.btn_export_spectra)
        btn_layout.addWidget(self.btn_export_bg)
        btn_layout.addWidget(self.btn_export_plot)
        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_reset)

        self.content_stack = QWidget(self)
        stack_layout = QVBoxLayout(self.content_stack)
        stack_layout.setContentsMargins(0, 0, 0, 0)

        stack_layout.addWidget(self.drop_zone)
        stack_layout.addWidget(self.plot_splitter)
        self.plot_splitter.hide()

        main_layout.addWidget(self.lbl_file_info)
        main_layout.addWidget(self.content_stack, stretch=1)
        main_layout.addLayout(btn_layout)

        self.statusBar = QStatusBar(self)
        self.setStatusBar(self.statusBar)
        self.statusBar.showMessage("Ready. Drop spectrometer file(s) or a folder to begin.")

    def _create_menu_bar(self):
        menu_bar = self.menuBar()

        file_menu = menu_bar.addMenu("&File")

        self.action_open = QAction("&Open File(s)...", self)
        self.action_open.setShortcut(QKeySequence.StandardKey.Open)
        self.action_open.setStatusTip("Open spectrometer file(s)")
        self.action_open.triggered.connect(self.open_file_dialog)
        file_menu.addAction(self.action_open)

        self.action_add = QAction("&Add / Overlay File(s)...", self)
        self.action_add.setShortcut("Ctrl+Shift+O")
        self.action_add.setStatusTip("Overlay additional spectrometer files onto the current plot")
        self.action_add.triggered.connect(self.add_files_dialog)
        file_menu.addAction(self.action_add)

        file_menu.addSeparator()

        self.action_export_spectra = QAction("Export &Sample Spectra as CSV...", self)
        self.action_export_spectra.setStatusTip("Export sample spectra to a CSV file")
        self.action_export_spectra.setEnabled(False)
        self.action_export_spectra.triggered.connect(self.export_spectra_csv)
        file_menu.addAction(self.action_export_spectra)

        self.action_export_bg = QAction("Export &Background Spectra as CSV...", self)
        self.action_export_bg.setStatusTip("Export background/baseline spectra to a CSV file")
        self.action_export_bg.setEnabled(False)
        self.action_export_bg.triggered.connect(self.export_bg_csv)
        file_menu.addAction(self.action_export_bg)

        self.action_export_plot = QAction("Export &Plot Image...", self)
        self.action_export_plot.setShortcut("Ctrl+S")
        self.action_export_plot.setStatusTip("Save current plot figure as PNG, PDF, or SVG")
        self.action_export_plot.setEnabled(False)
        self.action_export_plot.triggered.connect(self.export_plot_image)
        file_menu.addAction(self.action_export_plot)

        file_menu.addSeparator()

        self.action_reset = QAction("&Reset Data", self)
        self.action_reset.setShortcut("Ctrl+R")
        self.action_reset.setStatusTip("Clear loaded spectra and reset interface")
        self.action_reset.triggered.connect(self.reset_all)
        file_menu.addAction(self.action_reset)

        file_menu.addSeparator()

        self.action_quit = QAction("&Quit", self)
        self.action_quit.setShortcut(QKeySequence.StandardKey.Quit)
        self.action_quit.setStatusTip("Exit the application")
        self.action_quit.triggered.connect(self.close)
        file_menu.addAction(self.action_quit)

        help_menu = menu_bar.addMenu("&Help")

        self.action_about = QAction("&About parseUV...", self)
        self.action_about.setStatusTip("Show information about parseUV")
        self.action_about.triggered.connect(self.show_about_dialog)
        help_menu.addAction(self.action_about)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls() and _expand_dropped_paths(event.mimeData().urls()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent):
        if event.mimeData().hasUrls():
            paths = _expand_dropped_paths(event.mimeData().urls())
            if paths:
                self.load_files(paths, append=bool(self.loaded_files))
                event.acceptProposedAction()

    def _on_cursor_moved(self, wl: float, val: float, y_label: str) -> None:
        self.statusBar.showMessage(f"Cursor: λ = {wl:.2f} nm, {y_label} = {val:.4f}")

    def _reassign_colors_and_lists(self) -> None:
        s_idx = 0
        b_idx = 0
        self.sample_spectra = []
        self.bg_spectra = []
        for t in self._traces:
            if t.is_bg:
                t.color = _BG_COLORS[b_idx % len(_BG_COLORS)]
                b_idx += 1
                self.bg_spectra.append(t.spectrum)
            else:
                t.color = _SAMPLE_COLORS[s_idx % len(_SAMPLE_COLORS)]
                s_idx += 1
                self.sample_spectra.append(t.spectrum)

    def _populate_trace_table(self) -> None:
        multi = len(self.loaded_files) > 1
        self.trace_table.blockSignals(True)
        self.trace_table.setRowCount(len(self._traces))
        for row, entry in enumerate(self._traces):
            label = (
                f"[{entry.source_name}] {entry.spectrum.title}" if multi else entry.spectrum.title
            )
            item = QTableWidgetItem(label)
            item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            item.setCheckState(Qt.CheckState.Checked if entry.visible else Qt.CheckState.Unchecked)
            pix = QPixmap(12, 12)
            pix.fill(QColor(entry.color))
            item.setIcon(QIcon(pix))
            self.trace_table.setItem(row, 0, item)

            combo = QComboBox(self.trace_table)
            combo.addItems(["Sample", "Background"])
            combo.setCurrentIndex(1 if entry.is_bg else 0)
            combo.currentIndexChanged.connect(
                lambda idx, r=row: self._on_trace_role_changed(r, idx)
            )
            self.trace_table.setCellWidget(row, 1, combo)
        self.trace_table.blockSignals(False)

    def _on_trace_item_changed(self, item: QTableWidgetItem) -> None:
        row = item.row()
        if 0 <= row < len(self._traces):
            self._traces[row].visible = item.checkState() == Qt.CheckState.Checked
            self._refresh_plot_and_controls()

    def _on_trace_role_changed(self, row: int, role_idx: int) -> None:
        if 0 <= row < len(self._traces):
            self._traces[row].is_bg = role_idx == 1
            self._reassign_colors_and_lists()
            self.trace_table.blockSignals(True)
            try:
                for r, entry in enumerate(self._traces):
                    item = self.trace_table.item(r, 0)
                    if item is not None:
                        pix = QPixmap(12, 12)
                        pix.fill(QColor(entry.color))
                        item.setIcon(QIcon(pix))
            finally:
                self.trace_table.blockSignals(False)
            self._refresh_plot_and_controls()

    def _refresh_plot_and_controls(self) -> None:
        n_files = len(self.loaded_files)
        n_total = len(self._traces)
        n_sample = len(self.sample_spectra)
        n_bg = len(self.bg_spectra)
        has_vis_sample = any(not t.is_bg and t.visible for t in self._traces)
        has_vis_bg = any(t.is_bg and t.visible for t in self._traces)

        if n_files == 1 and self.current_file is not None:
            fname = self.current_file.header["filename"]
            self.lbl_file_info.setText(
                f"File: {fname} ({self.current_file.file_type}) | "
                f"Total Spectra: {n_total} | Samples: {n_sample} | Backgrounds: {n_bg}"
            )
            title_override = None
        else:
            names = ", ".join(cf.header["filename"] for cf in self.loaded_files)
            self.lbl_file_info.setText(
                f"Overlay: {n_files} files ({names}) | "
                f"Total Spectra: {n_total} | Samples: {n_sample} | Backgrounds: {n_bg}"
            )
            title_override = f"Spectra Overlay ({n_files} files)"

        self.btn_add_files.setEnabled(n_files > 0)
        self.btn_export_spectra.setEnabled(has_vis_sample)
        self.btn_export_bg.setEnabled(has_vis_bg)
        self.btn_export_plot.setEnabled(n_total > 0)
        self.action_export_spectra.setEnabled(has_vis_sample)
        self.action_export_bg.setEnabled(has_vis_bg)
        self.action_export_plot.setEnabled(n_total > 0)

        sample_entries = [t for t in self._traces if not t.is_bg]
        bg_entries = [t for t in self._traces if t.is_bg]
        self.plot_widget.plot_traces(
            self.current_file,
            sample_entries,
            bg_entries,
            title_override=title_override,
            multi_file=n_files > 1,
        )

    def load_file(self, filepath: str):
        self.load_files([filepath], append=False)

    def load_files(self, filepaths: list[str], append: bool = False):
        if not filepaths:
            return
        new_files: list[CaryFile] = []
        new_traces: list[_TraceEntry] = []
        errors: list[str] = []

        for fp in filepaths:
            try:
                cf = parse_uv(fp)
            except Exception as exc:
                errors.append(f"{os.path.basename(fp)}: {exc}")
                continue
            new_files.append(cf)
            fname = cf.header["filename"]
            for s in cf.spectra:
                new_traces.append(
                    _TraceEntry(
                        spectrum=s,
                        source_name=fname,
                        is_bg=is_background_spectrum(s),
                    )
                )

        if not new_files:
            QMessageBox.critical(
                self,
                "Error Reading File",
                "Failed to parse file(s):\n" + "\n".join(errors),
            )
            self.statusBar.showMessage("Error loading file.")
            return

        if not append:
            self.loaded_files = new_files
            self._traces = new_traces
        else:
            self.loaded_files.extend(new_files)
            self._traces.extend(new_traces)

        self.current_file = self.loaded_files[-1]
        self._reassign_colors_and_lists()
        self._populate_trace_table()

        self.drop_zone.hide()
        self.plot_splitter.show()
        self._refresh_plot_and_controls()

        if errors:
            QMessageBox.warning(
                self,
                "Partial Load Warning",
                "Some files could not be parsed and were skipped:\n" + "\n".join(errors),
            )

        self.statusBar.showMessage(
            f"Loaded {len(new_files)} file(s) ({len(self._traces)} total spectra)."
        )

    def open_file_dialog(self):
        filepaths, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Spectrometer Data File(s)",
            "",
            _FILE_DIALOG_FILTER,
        )
        if filepaths:
            self.load_files(filepaths, append=False)

    def add_files_dialog(self):
        filepaths, _ = QFileDialog.getOpenFileNames(
            self,
            "Add / Overlay Spectrometer File(s)",
            "",
            _FILE_DIALOG_FILTER,
        )
        if filepaths:
            self.load_files(filepaths, append=bool(self.loaded_files))

    def show_about_dialog(self):
        about_html = (
            f"<h3>parseUV Spectrometer File Reader</h3>"
            f"<p><b>Version:</b> {__version__}</p>"
            f"<p><b>Author:</b> {__author__} (&lt;{__email__}&gt;)</p>"
            f"<p><b>License:</b> BSD 3-Clause License</p>"
            f"<hr>"
            f"<p><b>Description:</b><br>"
            f"A Python library and PyQt6 desktop application for reading, visualizing, "
            f"and exporting spectrometer files from:</p>"
            f"<ul>"
            f"<li><b>Varian / Agilent Cary</b> (<code>.DSW</code>, <code>.BSW</code>, <code>.CSV</code>)</li>"
            f"<li><b>Shimadzu / Galactic GRAMS</b> (<code>.SPC</code>)</li>"
            f"<li><b>JASCO Spectra Manager</b> (<code>.JWS</code>)</li>"
            f"<li><b>PerkinElmer UV WinLab</b> (<code>.SP</code>)</li>"
            f"<li><b>JCAMP-DX</b> (<code>.JDX</code>, <code>.DX</code>)</li>"
            f"</ul>"
        )
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("About parseUV")
        msg_box.setTextFormat(Qt.TextFormat.RichText)
        msg_box.setText(about_html)
        icon = get_app_icon()
        if not icon.isNull():
            msg_box.setIconPixmap(icon.pixmap(64, 64))
        msg_box.exec()

    def _spectra_to_df(self, spectra: list[Spectrum]) -> pd.DataFrame:
        return spectra_to_dataframe(spectra, align="auto")

    def _traces_for_export(self, is_bg: bool) -> list[Spectrum]:
        multi = len(self.loaded_files) > 1
        spectra: list[Spectrum] = []
        for t in self._traces:
            if t.is_bg == is_bg and t.visible:
                if multi:
                    spectra.append(
                        Spectrum(
                            title=f"[{t.source_name}] {t.spectrum.title}",
                            wavelengths=t.spectrum.wavelengths,
                            absorbances=t.spectrum.absorbances,
                            metadata=t.spectrum.metadata,
                            y_unit=t.spectrum.y_unit,
                        )
                    )
                else:
                    spectra.append(t.spectrum)
        return spectra

    def export_spectra_csv(self):
        visible_samples = self._traces_for_export(is_bg=False)
        if not visible_samples or not self.current_file:
            return

        default_name = (
            f"{os.path.splitext(self.current_file.header['filename'])[0]}_sample_spectra.csv"
        )
        filepath, _ = QFileDialog.getSaveFileName(
            self,
            "Save Sample Spectra as CSV",
            default_name,
            "CSV Files (*.csv);;All Files (*)",
        )
        if filepath:
            df = self._spectra_to_df(visible_samples)
            df.to_csv(filepath, index=False)
            QMessageBox.information(
                self, "Export Successful", f"Saved sample spectra to:\n{filepath}"
            )
            self.statusBar.showMessage(f"Exported sample spectra to {os.path.basename(filepath)}")

    def export_bg_csv(self):
        visible_bgs = self._traces_for_export(is_bg=True)
        if not visible_bgs or not self.current_file:
            return

        default_name = f"{os.path.splitext(self.current_file.header['filename'])[0]}_background.csv"
        filepath, _ = QFileDialog.getSaveFileName(
            self,
            "Save Background Spectra as CSV",
            default_name,
            "CSV Files (*.csv);;All Files (*)",
        )
        if filepath:
            df = self._spectra_to_df(visible_bgs)
            df.to_csv(filepath, index=False)
            QMessageBox.information(
                self, "Export Successful", f"Saved background spectra to:\n{filepath}"
            )
            self.statusBar.showMessage(
                f"Exported background spectra to {os.path.basename(filepath)}"
            )

    def export_plot_image(self):
        if not self._traces or not self.current_file:
            return

        default_name = f"{os.path.splitext(self.current_file.header['filename'])[0]}.png"
        filepath, _ = QFileDialog.getSaveFileName(
            self,
            "Export Plot Image",
            default_name,
            "PNG Image (*.png);;PDF Document (*.pdf);;SVG Vector (*.svg)",
        )
        if filepath:
            self.plot_widget.fig.savefig(filepath, dpi=300, bbox_inches="tight")
            QMessageBox.information(self, "Export Successful", f"Saved plot image to:\n{filepath}")
            self.statusBar.showMessage(f"Exported plot to {os.path.basename(filepath)}")

    def reset_all(self):
        self.current_file = None
        self.loaded_files = []
        self._traces = []
        self.sample_spectra = []
        self.bg_spectra = []
        self.trace_table.setRowCount(0)

        self.lbl_file_info.setText(
            "No file loaded. Drag & drop spectrometer file(s) (.DSW, .BSW, .SPC, .JWS, .SP, .JDX, .CSV) or a folder below."
        )
        self.btn_add_files.setEnabled(False)
        self.btn_export_spectra.setEnabled(False)
        self.btn_export_bg.setEnabled(False)
        self.btn_export_plot.setEnabled(False)
        self.action_export_spectra.setEnabled(False)
        self.action_export_bg.setEnabled(False)
        self.action_export_plot.setEnabled(False)

        self.plot_widget.clear_plot()
        self.plot_splitter.hide()
        self.drop_zone.show()

        self.statusBar.showMessage("Reset. Drop spectrometer file(s) or a folder to begin.")


def launch_gui():
    """Main GUI launcher entry point."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "parseuv.spectrometer.gui.2.0"
            )
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setFont(QFont("Segoe UI", 10))
    app.setWindowIcon(get_app_icon())
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    launch_gui()
