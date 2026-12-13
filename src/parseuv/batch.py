"""
Batch processing module to process and plot spectrometer files in a folder.
"""

from __future__ import annotations

import argparse
import os
from typing import Any

import matplotlib.pyplot as plt
import pandas as pd

from .parser import parse_uv
from .spectrum import Spectrum, is_background_spectrum, spectra_to_dataframe
from .style import get_style_path

BATCH_EXTENSIONS = (".bsw", ".dsw", ".spc", ".jws", ".sp", ".jdx", ".dx")
_SKIP_DIRS = {"csv", "png", "pdf", "svg"}


def spectra_to_df(spectra: list[Spectrum], align: str = "auto") -> pd.DataFrame:
    """Helper to convert a list of Spectrum objects into a single DataFrame aligned by wavelength."""
    return spectra_to_dataframe(spectra, align=align)


def process_file(
    filepath: str | os.PathLike[str],
    output_dir: str | os.PathLike[str] | None = None,
    plot_format: str = "png",
    save_plots: bool = True,
    align: str = "auto",
) -> dict[str, Any]:
    """
    Processes a single spectrometer file:
    - Exports CSV files to a 'CSV/' subfolder.
    - Optionally exports plot figures to an extension-named subfolder (e.g. 'PNG/', 'PDF/', 'SVG/').
    """
    fp_str = os.fspath(filepath)
    cary_file = parse_uv(fp_str)
    filename = os.path.basename(fp_str)
    basename = os.path.splitext(filename)[0]

    base_out_dir = (
        os.fspath(output_dir) if output_dir is not None else (os.path.dirname(fp_str) or ".")
    )

    csv_dir = os.path.join(base_out_dir, "CSV")
    os.makedirs(csv_dir, exist_ok=True)

    sample_spectra: list[Spectrum] = []
    bg_spectra: list[Spectrum] = []
    for s in cary_file.spectra:
        if is_background_spectrum(s):
            bg_spectra.append(s)
        else:
            sample_spectra.append(s)

    # 1. Save CSV exports in CSV/ subfolder
    sample_csv_path = os.path.join(csv_dir, f"{basename}_spectra.csv")
    if sample_spectra:
        df_sample = spectra_to_dataframe(sample_spectra, align=align)
        df_sample.to_csv(sample_csv_path, index=False)
    else:
        cary_file.to_csv(sample_csv_path, align=align)

    bg_csv_path: str | None = None
    if bg_spectra:
        bg_csv_path = os.path.join(csv_dir, f"{basename}_background.csv")
        df_bg = spectra_to_dataframe(bg_spectra, align=align)
        df_bg.to_csv(bg_csv_path, index=False)

    # 2. Save plot image in <FORMAT>/ subfolder
    plot_path: str | None = None
    if save_plots:
        plot_ext_upper = plot_format.lstrip(".").upper()
        plot_ext_lower = plot_format.lstrip(".").lower()
        plot_dir = os.path.join(base_out_dir, plot_ext_upper)
        os.makedirs(plot_dir, exist_ok=True)
        plot_path = os.path.join(plot_dir, f"{basename}.{plot_ext_lower}")

        sample_colors = [
            "#1f77b4",
            "#ff7f0e",
            "#d62728",
            "#9467bd",
            "#8c564b",
            "#e377c2",
            "#17becf",
        ]
        bg_colors = ["#2ca02c", "#7f7f7f", "#bcbd22", "#4b5563"]

        style_path = get_style_path("regular")
        ctx = plt.style.context(str(style_path)) if style_path.exists() else None

        def _render_plot() -> None:
            sample_units = {s.y_label for s in sample_spectra}
            sample_ylabel = next(iter(sample_units)) if len(sample_units) == 1 else "Absorbance"

            if bg_spectra:
                fig = plt.figure(figsize=(9, 7))
                gs = fig.add_gridspec(2, 1, height_ratios=[3, 1], hspace=0.08)
                ax1 = fig.add_subplot(gs[0])
                ax2 = fig.add_subplot(gs[1], sharex=ax1)

                for idx, s in enumerate(sample_spectra):
                    c = sample_colors[idx % len(sample_colors)]
                    ax1.plot(s.wavelengths, s.absorbances, label=s.title, color=c, linewidth=1.8)

                ax1.axhline(0, color="0.75", linewidth=0.75, linestyle="-")
                ax1.set_ylabel(sample_ylabel, fontweight="bold")
                ax1.set_title(f"{cary_file.file_type} Spectra - {filename}", fontweight="bold")
                if sample_spectra:
                    ax1.legend(loc="best")
                plt.setp(ax1.get_xticklabels(), visible=False)

                for idx, s in enumerate(bg_spectra):
                    c = bg_colors[idx % len(bg_colors)]
                    ax2.plot(
                        s.wavelengths,
                        s.absorbances,
                        label=s.title,
                        color=c,
                        linestyle="--",
                        linewidth=1.4,
                    )

                ax2.axhline(0, color="0.75", linewidth=0.75, linestyle="-")
                ax2.set_xlabel("Wavelength (nm)", fontweight="bold")
                ax2.set_ylabel("Baseline", fontweight="bold")
                ax2.legend(loc="best")

                fig.subplots_adjust(top=0.93, bottom=0.150, left=0.1, right=0.96, hspace=0.08)
                fig.align_ylabels([ax1, ax2])
                fig.savefig(plot_path, dpi=300, bbox_inches="tight")
                plt.close(fig)
            else:
                fig, ax1 = plt.subplots(figsize=(9, 6))
                for idx, s in enumerate(sample_spectra):
                    c = sample_colors[idx % len(sample_colors)]
                    ax1.plot(s.wavelengths, s.absorbances, label=s.title, color=c, linewidth=1.8)

                ax1.axhline(0, color="0.75", linewidth=0.75, linestyle="-")
                ax1.set_xlabel("Wavelength (nm)", fontweight="bold")
                ax1.set_ylabel(sample_ylabel, fontweight="bold")
                ax1.set_title(f"{cary_file.file_type} Spectra - {filename}", fontweight="bold")
                if sample_spectra:
                    ax1.legend(loc="best")

                fig.subplots_adjust(top=0.93, bottom=0.150, left=0.1, right=0.96)
                fig.savefig(plot_path, dpi=300, bbox_inches="tight")
                plt.close(fig)

        if ctx is not None:
            with ctx:
                _render_plot()
        else:
            _render_plot()

    return {
        "file": filename,
        "type": cary_file.file_type,
        "total_spectra": len(cary_file.spectra),
        "samples_count": len(sample_spectra),
        "background_count": len(bg_spectra),
        "sample_csv": sample_csv_path,
        "bg_csv": bg_csv_path,
        "plot": plot_path,
    }


def _discover_files(folder_path: str, recursive: bool) -> list[str]:
    """Discovers supported spectrometer files in ``folder_path``."""
    files: list[str] = []
    if recursive:
        for root, dirs, filenames in os.walk(folder_path):
            dirs[:] = sorted(d for d in dirs if d.lower() not in _SKIP_DIRS)
            for fname in sorted(filenames):
                if fname.lower().endswith(BATCH_EXTENSIONS):
                    files.append(os.path.join(root, fname))
    else:
        for fname in sorted(os.listdir(folder_path)):
            full = os.path.join(folder_path, fname)
            if os.path.isfile(full) and fname.lower().endswith(BATCH_EXTENSIONS):
                files.append(full)
    return files


def batch_process_folder(
    folder_path: str | os.PathLike[str],
    output_dir: str | os.PathLike[str] | None = None,
    plot_format: str = "png",
    recursive: bool = False,
    save_plots: bool = True,
    align: str = "auto",
) -> list[dict[str, Any]]:
    """
    Processes all supported spectrometer files found in ``folder_path``.
    Exports CSVs to 'CSV/' subfolder and optionally plots to '<FORMAT>/' subfolder.
    """
    folder_str = os.path.abspath(os.fspath(folder_path))
    if not os.path.isdir(folder_str):
        raise NotADirectoryError(f"Directory not found: {folder_str}")

    files = _discover_files(folder_str, recursive=recursive)

    if not files:
        print(f"No supported spectrometer files found in '{folder_str}'.")
        return []

    print("=" * 80)
    print(f"BATCH PROCESSING {len(files)} SPECTROMETER FILES")
    print(f"Target Directory: {folder_str}")
    print(
        f"Plot Format:      {'.' + plot_format.lstrip('.').lower() if save_plots else 'disabled'}"
    )
    print("=" * 80)

    results: list[dict[str, Any]] = []
    for idx, fp in enumerate(files, 1):
        try:
            rel_dir = os.path.relpath(os.path.dirname(fp), folder_str)
            if output_dir is not None:
                out_str = os.fspath(output_dir)
                target_out = os.path.join(out_str, rel_dir) if rel_dir != "." else out_str
            else:
                target_out = os.path.dirname(fp)
            res = process_file(
                fp,
                output_dir=target_out,
                plot_format=plot_format,
                save_plots=save_plots,
                align=align,
            )
            results.append(res)
            print(f"[{idx}/{len(files)}] Processed '{res['file']}' ({res['type']}):")
            print(f"    - CSV:  CSV/{os.path.basename(res['sample_csv'])}")
            if res["bg_csv"]:
                print(f"    - CSV:  CSV/{os.path.basename(res['bg_csv'])}")
            if res["plot"]:
                plot_ext_upper = plot_format.lstrip(".").upper()
                print(f"    - Plot: {plot_ext_upper}/{os.path.basename(res['plot'])}")
        except Exception as e:
            print(f"[{idx}/{len(files)}] Error processing '{os.path.basename(fp)}': {e}")

    print("=" * 80)
    print(f"BATCH PROCESSING COMPLETED: {len(results)}/{len(files)} files processed successfully.")
    print("=" * 80)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Batch process all spectrometer files in a folder."
    )
    parser.add_argument(
        "folder",
        nargs="?",
        default=None,
        help="Folder containing spectrometer files (default: prompt user or ./Spectra)",
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=["png", "pdf", "svg", "PNG", "PDF", "SVG"],
        default=None,
        help="Plot image format (default: prompt user, fallback PNG)",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        default=None,
        help="Directory to save generated CSVs and plots (default: same as input files)",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Recursively search subdirectories for spectrometer files",
    )
    parser.add_argument(
        "--no-plot",
        action="store_true",
        help="Skip generating plot images (CSV export only)",
    )
    parser.add_argument(
        "--align",
        choices=["auto", "exact", "round", "interpolate"],
        default="auto",
        help="Wavelength alignment strategy for multi-spectrum CSV export",
    )

    args = parser.parse_args()

    folder = args.folder
    if not folder:
        default_dir = os.path.abspath("Spectra") if os.path.exists("Spectra") else os.getcwd()
        inp_dir = input(f"Enter folder path containing files [default: {default_dir}]: ").strip()
        folder = inp_dir if inp_dir else default_dir

    plot_format = args.format
    if not plot_format and not args.no_plot:
        print("\nSelect plot export format:")
        print("  [1] PNG (.png)  [DEFAULT]")
        print("  [2] PDF (.pdf)")
        print("  [3] SVG (.svg)")
        choice = input("Enter choice (1-3) [default: 1]: ").strip()
        if choice == "2":
            plot_format = "pdf"
        elif choice == "3":
            plot_format = "svg"
        else:
            plot_format = "png"

    batch_process_folder(
        folder,
        output_dir=args.output_dir,
        plot_format=plot_format or "png",
        recursive=args.recursive,
        save_plots=not args.no_plot,
        align=args.align,
    )


if __name__ == "__main__":
    main()
