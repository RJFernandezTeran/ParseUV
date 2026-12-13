"""
parseuv - A Python library for reading Varian/Agilent Cary (.DSW, .BSW, .CSV),
Shimadzu (.SPC), JASCO (.JWS), PerkinElmer (.SP), and JCAMP-DX (.JDX/.DX) spectrometer files.
"""

from __future__ import annotations

from .__about__ import __author__, __email__, __version__
from .batch import batch_process_folder, process_file
from .fonts import install_fonts
from .parser import SUPPORTED_EXTENSIONS, CaryFile, parse_uv, read_cary, read_uv
from .spectrum import Spectrum, is_background_spectrum, spectra_to_dataframe
from .style import apply_style


def launch_gui() -> None:
    """Launch the parseUV PyQt6 GUI (imports PyQt6 lazily on demand)."""
    try:
        from .gui import launch_gui as _launch_gui
    except ImportError as exc:
        raise ImportError(
            'PyQt6 is required to launch the parseUV GUI. Install it with: pip install "parseuv[gui]"'
        ) from exc
    _launch_gui()


__all__ = [
    "__version__",
    "__author__",
    "__email__",
    "SUPPORTED_EXTENSIONS",
    "parse_uv",
    "read_uv",
    "read_cary",
    "CaryFile",
    "Spectrum",
    "is_background_spectrum",
    "spectra_to_dataframe",
    "batch_process_folder",
    "process_file",
    "launch_gui",
    "apply_style",
    "install_fonts",
]
