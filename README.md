# parseUV

[![PyPI - Version](https://img.shields.io/pypi/v/parseuv.svg)](https://pypi.org/project/parseuv/)
[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/parseuv.svg)](https://pypi.org/project/parseuv/)
[![Downloads](https://img.shields.io/pepy/dt/parseuv?label=downloads)](https://pepy.tech/project/parseuv)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![CodeFactor](https://www.codefactor.io/repository/github/RJFernandezTeran/ParseUV/badge)](https://www.codefactor.io/repository/github/RJFernandezTeran/ParseUV)
[![License](https://img.shields.io/badge/license-BSD--3--Clause-blue.svg)](https://github.com/RJFernandezTeran/ParseUV/blob/main/LICENSE)
[![GitHub Stars](https://img.shields.io/github/stars/RJFernandezTeran/ParseUV?style=flat)](https://github.com/RJFernandezTeran/ParseUV/stargazers)
[![GitHub Issues](https://img.shields.io/github/issues/RJFernandezTeran/ParseUV)](https://github.com/RJFernandezTeran/ParseUV/issues)

A Python package and PyQt6 GUI application for reading, processing, visualizing, and exporting proprietary and standard UV-Vis-NIR spectroscopy files from:
- **Varian / Agilent Cary** spectrophotometers (`.DSW`, `.BSW`, `.CSV`)
- **Shimadzu** UV-Vis-NIR spectrophotometers (`.SPC`) & **Galactic GRAMS** (`.SPC`)
- **JASCO** Spectra Manager (`.JWS`)
- **PerkinElmer** UV WinLab (`.SP` binary `PEPE` and ASCII)
- **JCAMP-DX** (`.JDX`, `.DX`)

---

## Features

- **Multi-Vendor Binary & Text Parsing**: Reads `.DSW`, `.BSW`, `.SPC`, `.JWS`, `.SP`, `.JDX`/`.DX`, and Cary `.CSV` files natively in Python without proprietary software.
- **Headless-Friendly Core + Optional GUI**: `import parseuv` loads zero Qt libraries until `launch_gui()` is called; install `parseuv[gui]` when you want the desktop application.
- **Interactive PyQt6 GUI**: Drag-and-drop multi-file overlay and folder loading, per-trace visibility checkboxes, manual Sample/Background role switching, live `(λ nm, Y)` cursor readout, CSV export, and direct PNG/PDF/SVG figure export.
- **Spectral Processing Helpers**: Built-in `crop()`, `zero_at()`, `subtract()` (`s1 - s2`), `interpolate()`, `normalize()`, `peaks()`, `to_absorbance()`, `to_transmittance()`, and `to_jcamp()` methods.
- **Smart Wavelength Alignment**: `to_dataframe(align="auto")` preserves exact grids, automatically aligns WinUV v3.00+ hardware encoder jitter onto a clean nominal grid without `NaN` gaps, or supports `exact`, `round`, and `interpolate` modes.
- **Batch Processing Tool**: CLI and programmatic batch processor with recursive directory scanning (`-r`), `--no-plot` CSV-only mode, and publication-ready `.png`, `.pdf`, `.svg` plot output.
- **Publication-Ready Styling**: Includes custom `.mplstyle` profile styled with **TeX Gyre Heros**, **Helvetica**, and **Arial** fonts plus `parseuv-install-fonts`.

---

## Supported Formats

| Manufacturer / Standard | Instrument / Software | Extensions | Description |
| :--- | :--- | :--- | :--- |
| **Varian / Agilent** | Cary 50 / WinUV | `.DSW`, `.BSW`, `.CSV` | Single (`.DSW`), batch (`.BSW`), and multi-column paired `.CSV` exports |
| **Shimadzu / Galactic** | UVProbe / GRAMS | `.SPC` | Shimadzu OLE2 compound containers and Galactic GRAMS (`0x4B`/`0x4C`/`0x4D`) |
| **JASCO** | Spectra Manager | `.JWS` | OLE2 compound files (`DataInfo`, `Y-Data`, optional `X-Data`) |
| **PerkinElmer** | UV WinLab / Lambda | `.SP` | Binary `PEPE` block files and `#DATA` ASCII exports |
| **IUPAC JCAMP-DX** | Vendor-neutral | `.JDX`, `.DX` | Import and export (`##XYPOINTS` and `##XYDATA` single/multi-block) |

---

## Installation

### Core Library (Headless / Scripts / Notebooks)

```bash
pip install parseuv
# or with uv
uv add parseuv
```

### With PyQt6 Desktop GUI

```bash
pip install "parseuv[gui]"
# or with uv
uv add "parseuv[gui]"
```

### Development Install (from source)

```bash
git clone https://github.com/RJFernandezTeran/ParseUV.git
cd ParseUV
uv pip install -e ".[dev]"
```

---

## Font & Style Configuration

### 1. Install TeX Gyre Heros Fonts (Optional, Recommended)

```bash
parseuv-install-fonts
```

### 2. Apply Custom Plotting Style

```python
from parseuv import apply_style, parse_uv

apply_style("regular")
data = parse_uv("path/to/file.DSW")
data.plot()
```

---

## Usage

### 1. PyQt6 Drag-and-Drop GUI

```bash
parseuv-gui
# or
parseuv --gui
```

Features:
- Drag and drop `.DSW`, `.BSW`, `.SPC`, `.JWS`, `.SP`, `.JDX`, `.CSV` files or an entire folder.
- Drop additional files onto an active plot (or click **Add / Overlay File(s)**) to compare spectra across files.
- Toggle individual trace visibility and switch traces between **Sample** and **Background** in the side panel.
- Live `(λ nm, Intensity)` cursor readout in the status bar.
- Export sample/background CSVs or save publication-ready `.png`, `.pdf`, or `.svg` plots directly.

---

### 2. Python API & Spectral Processing

```python
from parseuv import apply_style, parse_uv

apply_style("regular")

# Load any supported format
cary_bsw = parse_uv("path/to/file.BSW")
print(cary_bsw)  # <CaryFile 'file.BSW' (BSW) | 4 spectra>

# Aligned DataFrame (handles WinUV hardware encoder jitter automatically)
df = cary_bsw.to_dataframe(align="auto")

# Spectral processing pipeline
sample = cary_bsw[0]
blank = cary_bsw.background_spectra[0]

processed = (sample - blank).zero_at(750.0, 800.0).crop(250.0, 700.0).normalize(mode="max")

# Peak picking & JCAMP-DX export
print(processed.peaks(prominence=0.05))
processed.to_jcamp("processed.jdx")
```

---

### 3. Batch Processing & CLI

```bash
# Inspect a single file and export CSV + JCAMP-DX + plot
parseuv path/to/file.spc -o output.csv --jcamp output.jdx -p plot.png

# Batch convert a folder recursively to CSV + PDF plots
parseuv --batch path/to/folder -r -f pdf

# Fast CSV-only recursive batch conversion (no plots)
parseuv --batch path/to/folder -r --no-plot --align auto

# Show installed version
parseuv --version
```

---

## Code Quality & Development

```bash
uv run ruff format .
uv run ruff check .
uv run pytest
```

---

## Author & License

- **Author**: Dr. Ricardo J. Fernández-Terán
- **Contact**: ricardo.fernandezteran[at]unige.ch
- **License**: Distributed under the **BSD 3-Clause License**. See [`LICENSE`](LICENSE) for details.

---

## Acknowledgements

Special thanks and acknowledgement to **SpectraGryph** (optical spectroscopy software developed by Dr. Friedrich Menges, [effemm2.de/spectragryph/](https://www.effemm2.de/spectragryph/)) for serving as an explicit inspiration for format discovery, conversion workflows, and spectroscopy tooling design.

Copyright (c) 2026, Dr. Ricardo J. Fernández-Terán.
