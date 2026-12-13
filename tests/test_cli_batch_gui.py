"""
Tests for batch processing, CLI entry points, lazy PyQt6 loading, and offscreen GUI.
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from parseuv.batch import batch_process_folder, process_file
from parseuv.cli import main as cli_main


def _make_cary_binary(n: int = 601, start: float = 800.0, end: float = 200.0) -> bytes:
    """Build a minimal valid Cary DSW binary blob for batch/CLI tests."""
    magic = b"Varian UV-VIS DSW"
    header = bytearray(0x200)
    header[0] = len(magic)
    header[1 : 1 + len(magic)] = magic
    struct.pack_into("<f", header, 0x5D, end)
    struct.pack_into("<f", header, 0x61, start)
    struct.pack_into("<i", header, 0x6D, n)

    pad = bytes(256)
    step = (end - start) / (n - 1)
    pts = b"".join(struct.pack("<ff", start + step * i, 0.5 + 0.05 * (i % 20)) for i in range(n))
    return bytes(header) + pad + pts


# ---------------------------------------------------------------------------
# Lazy GUI import verification
# ---------------------------------------------------------------------------


def test_lazy_import_does_not_load_pyqt6():
    code = "import sys, parseuv; assert 'PyQt6' not in sys.modules; print('OK')"
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "OK" in res.stdout


# ---------------------------------------------------------------------------
# Batch processing tests
# ---------------------------------------------------------------------------


class TestBatchProcessing:
    def test_batch_recursive_and_no_plot(self, tmp_path):
        root = tmp_path / "exp"
        sub = root / "nested"
        sub.mkdir(parents=True)

        blob = _make_cary_binary(n=100, start=800.0, end=200.0)
        (root / "top.DSW").write_bytes(blob)
        (sub / "deep.DSW").write_bytes(blob)

        results = batch_process_folder(root, recursive=True, save_plots=False)
        assert len(results) == 2
        assert (root / "CSV" / "top_spectra.csv").exists()
        assert (sub / "CSV" / "deep_spectra.csv").exists()
        assert not (root / "PNG").exists()

    def test_process_file_with_plot(self, tmp_path):
        dsw = tmp_path / "sample.DSW"
        dsw.write_bytes(_make_cary_binary(n=80, start=700.0, end=300.0))
        res = process_file(dsw, output_dir=tmp_path, plot_format="png", save_plots=True)
        assert Path(res["sample_csv"]).exists()
        assert res["plot"] is not None and Path(res["plot"]).exists()


# ---------------------------------------------------------------------------
# CLI tests
# ---------------------------------------------------------------------------


class TestCLI:
    def test_cli_version(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["parseuv", "--version"])
        with pytest.raises(SystemExit) as exc:
            cli_main()
        assert exc.value.code == 0
        captured = capsys.readouterr()
        assert "parseuv" in captured.out

    def test_cli_single_file_csv_and_jcamp(self, tmp_path, monkeypatch):
        dsw = tmp_path / "run.DSW"
        dsw.write_bytes(_make_cary_binary(n=60, start=800.0, end=200.0))
        out_csv = tmp_path / "out.csv"
        out_jdx = tmp_path / "out.jdx"

        monkeypatch.setattr(
            sys,
            "argv",
            ["parseuv", str(dsw), "-o", str(out_csv), "--jcamp", str(out_jdx), "--align", "auto"],
        )
        cli_main()

        assert out_csv.exists()
        assert out_jdx.exists()
        df = pd.read_csv(out_csv)
        assert "Wavelength (nm)" in df.columns

    def test_cli_batch_recursive_no_plot(self, tmp_path, monkeypatch):
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "a.DSW").write_bytes(_make_cary_binary(n=60, start=800.0, end=200.0))

        monkeypatch.setattr(
            sys,
            "argv",
            ["parseuv", "--batch", str(tmp_path), "-r", "--no-plot"],
        )
        cli_main()
        assert (sub / "CSV" / "a_spectra.csv").exists()
        assert not (sub / "PNG").exists()

    def test_cli_batch_nonexistent_dir_exits_1(self, tmp_path, monkeypatch):
        missing = tmp_path / "does_not_exist"
        monkeypatch.setattr(sys, "argv", ["parseuv", "--batch", str(missing)])
        with pytest.raises(SystemExit) as exc:
            cli_main()
        assert exc.value.code == 1

    def test_batch_recursive_preserves_output_dir_hierarchy(self, tmp_path):
        in_dir = tmp_path / "in"
        sub_a = in_dir / "expA"
        sub_b = in_dir / "expB"
        out_dir = tmp_path / "out"
        sub_a.mkdir(parents=True)
        sub_b.mkdir(parents=True)

        blob = _make_cary_binary(n=50, start=800.0, end=200.0)
        (sub_a / "sample.DSW").write_bytes(blob)
        (sub_b / "sample.DSW").write_bytes(blob)

        results = batch_process_folder(in_dir, output_dir=out_dir, recursive=True, save_plots=False)
        assert len(results) == 2
        assert (out_dir / "expA" / "CSV" / "sample_spectra.csv").exists()
        assert (out_dir / "expB" / "CSV" / "sample_spectra.csv").exists()


# ---------------------------------------------------------------------------
# Offscreen PyQt6 GUI tests
# ---------------------------------------------------------------------------


class TestGUI:
    def test_gui_overlay_visibility_role_and_export(self, tmp_path):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        PyQt6_QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
        from PyQt6.QtCore import Qt

        from parseuv.gui import MainWindow

        app = PyQt6_QtWidgets.QApplication.instance() or PyQt6_QtWidgets.QApplication([])

        f1 = tmp_path / "s1.csv"
        f1.write_text(
            "Shared,,Blank One,,\n"
            "Wavelength (nm),Abs,Wavelength (nm),Abs,\n"
            "400,0.4,400,0.02\n"
            "500,0.8,500,0.02\n",
            encoding="utf-8",
        )
        f2 = tmp_path / "s2.csv"
        f2.write_text(
            "Shared,\nWavelength (nm),Abs\n400,0.3\n500,0.6\n",
            encoding="utf-8",
        )

        win = MainWindow()
        win.load_files([str(f1)], append=False)
        assert len(win.sample_spectra) == 1
        assert len(win.bg_spectra) == 1
        assert win.trace_table.rowCount() == 2

        # Append second file (multi-file overlay)
        win.load_files([str(f2)], append=True)
        assert len(win.loaded_files) == 2
        assert len(win.sample_spectra) == 2
        assert win.trace_table.rowCount() == 3

        # Disambiguated export names when multiple files share trace titles
        vis_all = win._traces_for_export(is_bg=False)
        assert [s.title for s in vis_all] == ["[s1.csv] Shared", "[s2.csv] Shared"]

        # Toggle trace visibility checkbox hides it from export and updates button state
        item0 = win.trace_table.item(0, 0)
        item0.setCheckState(Qt.CheckState.Unchecked)
        assert win._traces[0].visible is False
        assert [s.title for s in win._traces_for_export(is_bg=False)] == ["[s2.csv] Shared"]

        # Reclassify trace 2 (s2.csv Shared) as Background without destroying combo widgets
        combo2 = win.trace_table.cellWidget(2, 1)
        combo2.setCurrentIndex(1)
        assert len(win.bg_spectra) == 2
        assert len(win.sample_spectra) == 1
        assert win.btn_export_spectra.isEnabled() is False

        # Metadata HTML escapes '<' and '>'
        win.current_file.header["instrument"] = "<Cary & 50>"
        win.plot_widget.update_metadata_display(win.current_file)
        assert "&lt;Cary &amp; 50&gt;" in win.plot_widget.txt_metadata.toHtml()

        # Reset clears state
        win.reset_all()
        assert win.current_file is None
        assert len(win.loaded_files) == 0
        assert win.trace_table.rowCount() == 0
        win.close()
        app.processEvents()
