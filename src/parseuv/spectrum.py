"""
Spectrum class representation and spectral processing utilities.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

_BG_PATTERN = re.compile(
    r"(?:(?<![a-zA-Z])(?:baseline|background|dark|blank|zero|solvent|buffer|reference|ref|air)(?![a-zA-Z])"
    r"|100\s*%\s*t|0\s*%\s*t)",
    re.IGNORECASE,
)


def _normalize_y_unit(raw_unit: str | None) -> str:
    """Normalizes a Y-axis mode/unit string to a canonical display label."""
    if not raw_unit:
        return "Absorbance"
    cleaned = str(raw_unit).strip()
    low = cleaned.lower()
    if not low:
        return "Absorbance"
    if "%t" in low or "transmittance" in low or low in {"t", "% t"}:
        return "Transmittance (%T)"
    if "%r" in low or "reflectance" in low or low in {"r", "% r"}:
        return "Reflectance (%R)"
    if "log a" in low or "loga" in low or "log(1/r)" in low:
        return "Log Absorbance"
    if low in {"abs", "absorbance", "a", "au"}:
        return "Absorbance"
    return cleaned


def _infer_y_unit(metadata: dict[str, Any], y_unit: str | None) -> str:
    """Infers the Y-axis unit from explicit argument or metadata keys."""
    if y_unit is not None:
        return _normalize_y_unit(y_unit)
    for key in ("y_unit", "measuring_mode", "y_mode"):
        val = metadata.get(key)
        if val:
            return _normalize_y_unit(str(val))
    return "Absorbance"


def is_background_spectrum(spectrum_or_title: Spectrum | str) -> bool:
    """
    Returns True if a spectrum or title corresponds to a baseline, blank,
    background, dark, solvent, buffer, or reference recording.
    """
    title = (
        spectrum_or_title.title
        if isinstance(spectrum_or_title, Spectrum)
        else str(spectrum_or_title)
    )
    return bool(_BG_PATTERN.search(title))


class Spectrum:
    """
    Represents a single spectrometer recording with wavelength and intensity data.

    Attributes:
        title (str): Title or sample identifier for the spectrum.
        wavelengths (np.ndarray): 1D array of wavelength values (nm).
        absorbances (np.ndarray): 1D array of intensity/absorbance values.
        metadata (dict): Extracted header parameters (e.g. scan speed, resolution).
        y_unit (str): Canonical Y-axis unit label (e.g. 'Absorbance', 'Transmittance (%T)').
    """

    def __init__(
        self,
        title: str,
        wavelengths: list[float] | np.ndarray,
        absorbances: list[float] | np.ndarray,
        metadata: dict[str, Any] | None = None,
        y_unit: str | None = None,
    ):
        self.title = title.strip() if title else "Spectrum"
        self.wavelengths = np.asarray(wavelengths, dtype=np.float64)
        self.absorbances = np.asarray(absorbances, dtype=np.float64)
        self.metadata = dict(metadata) if metadata else {}
        self.y_unit = _infer_y_unit(self.metadata, y_unit)

        if self.wavelengths.ndim != 1 or self.absorbances.ndim != 1:
            raise ValueError("Wavelengths and absorbances must be 1D arrays.")

        if len(self.wavelengths) != len(self.absorbances):
            raise ValueError(
                f"Wavelengths length ({len(self.wavelengths)}) does not match "
                f"absorbances length ({len(self.absorbances)}) for '{self.title}'"
            )

    @property
    def num_points(self) -> int:
        """Returns total number of data points."""
        return len(self.wavelengths)

    @property
    def start_wavelength(self) -> float:
        """Returns the first recorded wavelength value (nm)."""
        return float(self.wavelengths[0]) if self.num_points > 0 else 0.0

    @property
    def end_wavelength(self) -> float:
        """Returns the last recorded wavelength value (nm)."""
        return float(self.wavelengths[-1]) if self.num_points > 0 else 0.0

    @property
    def step_size(self) -> float:
        """Returns calculated wavelength step size (nm)."""
        if self.num_points < 2:
            return 0.0
        return float((self.end_wavelength - self.start_wavelength) / (self.num_points - 1))

    @property
    def y_label(self) -> str:
        """Returns the display label for the Y axis."""
        return self.y_unit

    @property
    def intensities(self) -> np.ndarray:
        """Alias for ``absorbances`` regardless of measurement mode."""
        return self.absorbances

    def copy(self) -> Spectrum:
        """Returns a deep copy of this Spectrum."""
        return Spectrum(
            title=self.title,
            wavelengths=self.wavelengths.copy(),
            absorbances=self.absorbances.copy(),
            metadata=dict(self.metadata),
            y_unit=self.y_unit,
        )

    def crop(self, min_nm: float | None = None, max_nm: float | None = None) -> Spectrum:
        """Returns a new Spectrum sliced to wavelengths within ``[min_nm, max_nm]``."""
        if min_nm is not None and max_nm is not None and min_nm > max_nm:
            min_nm, max_nm = max_nm, min_nm

        mask = np.ones(self.num_points, dtype=bool)
        if min_nm is not None:
            mask &= self.wavelengths >= min_nm
        if max_nm is not None:
            mask &= self.wavelengths <= max_nm

        if not np.any(mask):
            raise ValueError(
                f"No data points fall within [{min_nm}, {max_nm}] nm for '{self.title}'"
            )

        return Spectrum(
            title=self.title,
            wavelengths=self.wavelengths[mask].copy(),
            absorbances=self.absorbances[mask].copy(),
            metadata=dict(self.metadata),
            y_unit=self.y_unit,
        )

    def interpolate(self, wavelengths: list[float] | np.ndarray) -> Spectrum:
        """Resamples this Spectrum onto a target wavelength array via linear interpolation."""
        if self.num_points == 0:
            raise ValueError(f"Cannot interpolate empty spectrum '{self.title}'")
        target_wl = np.asarray(wavelengths, dtype=np.float64)
        order = np.argsort(self.wavelengths)
        sorted_wl = self.wavelengths[order]
        sorted_y = self.absorbances[order]
        new_y = np.interp(target_wl, sorted_wl, sorted_y)
        return Spectrum(
            title=self.title,
            wavelengths=target_wl.copy(),
            absorbances=new_y,
            metadata=dict(self.metadata),
            y_unit=self.y_unit,
        )

    def zero_at(self, min_nm: float, max_nm: float | None = None) -> Spectrum:
        """
        Subtracts a constant baseline offset evaluated at ``min_nm`` (interpolated)
        or averaged across ``[min_nm, max_nm]``.
        """
        if self.num_points == 0:
            raise ValueError(f"Cannot zero empty spectrum '{self.title}'")

        if max_nm is None:
            wl_min = float(np.min(self.wavelengths))
            wl_max = float(np.max(self.wavelengths))
            if not (wl_min <= min_nm <= wl_max):
                raise ValueError(
                    f"Zeroing wavelength {min_nm} nm is outside [{wl_min}, {wl_max}] nm for '{self.title}'"
                )
            order = np.argsort(self.wavelengths)
            offset = float(np.interp(min_nm, self.wavelengths[order], self.absorbances[order]))
        else:
            lo, hi = min(min_nm, max_nm), max(min_nm, max_nm)
            mask = (self.wavelengths >= lo) & (self.wavelengths <= hi)
            if not np.any(mask):
                raise ValueError(
                    f"No data points in zeroing range [{lo}, {hi}] nm for '{self.title}'"
                )
            offset = float(np.mean(self.absorbances[mask]))

        return Spectrum(
            title=self.title,
            wavelengths=self.wavelengths.copy(),
            absorbances=self.absorbances - offset,
            metadata=dict(self.metadata),
            y_unit=self.y_unit,
        )

    def subtract(
        self,
        blank: Spectrum | float | np.ndarray,
        title: str | None = None,
    ) -> Spectrum:
        """
        Subtracts a blank Spectrum (interpolating if wavelength grids differ),
        scalar, or array from this Spectrum.
        """
        if isinstance(blank, Spectrum):
            if self.y_unit != blank.y_unit:
                raise ValueError(
                    f"Cannot subtract spectrum with unit '{blank.y_unit}' from '{self.y_unit}'."
                )
            if np.array_equal(self.wavelengths, blank.wavelengths):
                blank_y = blank.absorbances
            else:
                blank_y = blank.interpolate(self.wavelengths).absorbances
        else:
            blank_y = np.asarray(blank, dtype=np.float64)

        return Spectrum(
            title=title or self.title,
            wavelengths=self.wavelengths.copy(),
            absorbances=self.absorbances - blank_y,
            metadata=dict(self.metadata),
            y_unit=self.y_unit,
        )

    def __sub__(self, other: Spectrum | float | np.ndarray) -> Spectrum:
        return self.subtract(other)

    def normalize(self, at_nm: float | None = None, mode: str = "max") -> Spectrum:
        """
        Returns a normalized copy of this Spectrum.

        Args:
            at_nm: If given, normalize so the intensity at ``at_nm`` equals 1.0.
            mode: One of ``'max'``, ``'minmax'``, or ``'area'`` (used when ``at_nm`` is None).
        """
        if self.num_points == 0:
            raise ValueError(f"Cannot normalize empty spectrum '{self.title}'")

        y = self.absorbances
        if at_nm is not None:
            wl_min = float(np.min(self.wavelengths))
            wl_max = float(np.max(self.wavelengths))
            if not (wl_min <= at_nm <= wl_max):
                raise ValueError(
                    f"Normalization wavelength {at_nm} nm is outside [{wl_min}, {wl_max}] nm for '{self.title}'"
                )
            order = np.argsort(self.wavelengths)
            denom = float(np.interp(at_nm, self.wavelengths[order], y[order]))
            if not np.isfinite(denom) or np.isclose(denom, 0.0):
                raise ValueError(f"Intensity at {at_nm} nm is zero; cannot normalize.")
            norm_y = y / denom
        elif mode == "max":
            denom = float(np.nanmax(y))
            if not np.isfinite(denom) or np.isclose(denom, 0.0):
                raise ValueError("Maximum intensity is zero; cannot normalize.")
            norm_y = y / denom
        elif mode == "minmax":
            y_min = float(np.nanmin(y))
            y_max = float(np.nanmax(y))
            span = y_max - y_min
            if not np.isfinite(span) or np.isclose(span, 0.0):
                raise ValueError("Spectrum span is zero; cannot min-max normalize.")
            norm_y = (y - y_min) / span
        elif mode == "area":
            order = np.argsort(self.wavelengths)
            trapz_fn = getattr(np, "trapezoid", getattr(np, "trapz", None))
            area = float(trapz_fn(np.abs(y[order]), self.wavelengths[order]))
            if np.isclose(area, 0.0):
                raise ValueError("Integrated area is zero; cannot area normalize.")
            norm_y = y / area
        else:
            raise ValueError(
                f"Unknown normalization mode '{mode}'. Expected 'max', 'minmax', or 'area'."
            )

        return Spectrum(
            title=self.title,
            wavelengths=self.wavelengths.copy(),
            absorbances=norm_y,
            metadata=dict(self.metadata),
            y_unit=self.y_unit,
        )

    def peaks(
        self,
        prominence: float = 0.01,
        min_distance_nm: float = 0.0,
        min_height: float | None = None,
    ) -> pd.DataFrame:
        """
        Finds local peaks in the spectrum using pure NumPy prominence calculation.

        Returns a DataFrame with columns ``['Wavelength (nm)', self.y_label, 'Prominence']``
        sorted by wavelength ascending.
        """
        cols = ["Wavelength (nm)", self.y_label, "Prominence"]
        if self.num_points < 3:
            return pd.DataFrame(columns=cols)

        order = np.argsort(self.wavelengths)
        wl = self.wavelengths[order]
        y = self.absorbances[order]
        finite = np.isfinite(wl) & np.isfinite(y)
        wl = wl[finite]
        y = y[finite]
        n = len(y)
        if n < 3:
            return pd.DataFrame(columns=cols)

        # Locate local maxima including flat plateaus (choose plateau midpoint)
        candidates: list[int] = []
        i = 1
        while i < n - 1:
            if y[i] > y[i - 1]:
                j = i
                while j < n - 1 and y[j] == y[j + 1]:
                    j += 1
                if j < n - 1 and y[j] > y[j + 1]:
                    candidates.append((i + j) // 2)
                i = j + 1
            else:
                i += 1

        # Compute prominence for each candidate peak
        filtered: list[tuple[int, float]] = []
        for p in candidates:
            peak_val = float(y[p])
            if min_height is not None and peak_val < min_height:
                continue

            left_min = peak_val
            k = p - 1
            while k >= 0 and y[k] <= peak_val:
                if y[k] < left_min:
                    left_min = float(y[k])
                k -= 1

            right_min = peak_val
            k = p + 1
            while k < n and y[k] <= peak_val:
                if y[k] < right_min:
                    right_min = float(y[k])
                k += 1

            prom = peak_val - max(left_min, right_min)
            if prom >= prominence:
                filtered.append((p, prom))

        if min_distance_nm > 0 and filtered:
            # Greedy non-maximum suppression from tallest to shortest peak
            by_height = sorted(filtered, key=lambda item: float(y[item[0]]), reverse=True)
            kept: list[tuple[int, float]] = []
            for p, prom in by_height:
                if all(abs(float(wl[p] - wl[kp])) >= min_distance_nm for kp, _ in kept):
                    kept.append((p, prom))
            filtered = kept

        filtered.sort(key=lambda item: float(wl[item[0]]))
        if not filtered:
            return pd.DataFrame(columns=cols)

        return pd.DataFrame(
            {
                "Wavelength (nm)": [float(wl[p]) for p, _ in filtered],
                self.y_label: [float(y[p]) for p, _ in filtered],
                "Prominence": [float(prom) for _, prom in filtered],
            }
        )

    def to_absorbance(self) -> Spectrum:
        """Converts Transmittance (%T) data to Absorbance (-log10(%T / 100))."""
        low = self.y_unit.lower()
        if "transmittance" not in low and "%t" not in low:
            return self.copy()
        trans_frac = np.clip(self.absorbances, 1e-6, None) / 100.0
        abs_vals = -np.log10(trans_frac)
        meta = dict(self.metadata)
        meta["y_unit"] = "Absorbance"
        return Spectrum(
            title=self.title,
            wavelengths=self.wavelengths.copy(),
            absorbances=abs_vals,
            metadata=meta,
            y_unit="Absorbance",
        )

    def to_transmittance(self) -> Spectrum:
        """Converts Absorbance data to Transmittance (%T = 100 * 10^(-Abs))."""
        low = self.y_unit.lower()
        if "transmittance" in low or "%t" in low:
            return self.copy()
        trans_vals = 100.0 * (10.0 ** (-self.absorbances))
        meta = dict(self.metadata)
        meta["y_unit"] = "Transmittance (%T)"
        return Spectrum(
            title=self.title,
            wavelengths=self.wavelengths.copy(),
            absorbances=trans_vals,
            metadata=meta,
            y_unit="Transmittance (%T)",
        )

    def to_jcamp(self, filepath: str | os.PathLike[str] | None = None) -> str:
        """
        Formats the spectrum as a JCAMP-DX v5.00 block and optionally writes it to disk.
        """
        y_low = self.y_unit.lower()
        if "transmittance" in y_low or "%t" in y_low:
            y_units_jcamp = "TRANSMITTANCE"
        elif "reflectance" in y_low or "%r" in y_low:
            y_units_jcamp = "REFLECTANCE"
        else:
            y_units_jcamp = "ABSORBANCE"

        lines = [
            f"##TITLE={self.title}",
            "##JCAMP-DX=5.00",
            "##DATA TYPE=UV/VISIBLE SPECTRUM",
            "##ORIGIN=parseUV",
            "##XUNITS=NANOMETERS",
            f"##YUNITS={y_units_jcamp}",
            f"##FIRSTX={self.start_wavelength}",
            f"##LASTX={self.end_wavelength}",
            f"##NPOINTS={self.num_points}",
            "##XFACTOR=1.0",
            "##YFACTOR=1.0",
            "##XYPOINTS=(XY..XY)",
        ]
        for wl, val in zip(self.wavelengths, self.absorbances):
            lines.append(f"{wl:.10g}, {val:.10g}")
        lines.append("##END=")
        text = "\n".join(lines) + "\n"

        if filepath is not None:
            Path(os.fspath(filepath)).write_text(text, encoding="utf-8")
        return text

    def to_dataframe(self) -> pd.DataFrame:
        """Returns a pandas DataFrame representation of the spectrum."""
        return pd.DataFrame({"Wavelength (nm)": self.wavelengths, self.title: self.absorbances})

    def to_dict(self) -> dict[str, Any]:
        """Returns a dictionary representation of the spectrum."""
        return {
            "title": self.title,
            "y_unit": self.y_unit,
            "num_points": self.num_points,
            "start_wavelength": self.start_wavelength,
            "end_wavelength": self.end_wavelength,
            "step_size": self.step_size,
            "wavelengths": self.wavelengths.tolist(),
            "absorbances": self.absorbances.tolist(),
            "metadata": self.metadata,
        }

    def to_csv(self, filepath: str | os.PathLike[str], index: bool = False) -> None:
        """Exports the spectrum data to a CSV file."""
        df = self.to_dataframe()
        df.to_csv(os.fspath(filepath), index=index)

    def plot(
        self,
        show: bool = True,
        save_path: str | os.PathLike[str] | None = None,
        title: str | None = None,
        ax: Any | None = None,
        color: str | None = None,
        **kwargs: Any,
    ):
        """Plots the spectrum using matplotlib."""
        import matplotlib.pyplot as plt

        created_fig = False
        fig = None
        if ax is None:
            fig, ax = plt.subplots(figsize=(8, 5))
            created_fig = True

        line_kwargs: dict[str, Any] = {"label": self.title, "linewidth": 1.8}
        line_kwargs.update(kwargs)
        if color:
            line_kwargs["color"] = color

        ax.plot(self.wavelengths, self.absorbances, **line_kwargs)
        ax.axhline(0, color="0.75", linewidth=0.75, linestyle="-")
        ax.set_xlabel("Wavelength (nm)", fontweight="bold")
        ax.set_ylabel(self.y_label, fontweight="bold")
        plot_title = title or f"Spectrum: {self.title}"
        ax.set_title(plot_title, fontweight="bold")
        ax.legend()

        if created_fig and fig is not None:
            fig.subplots_adjust(top=0.93, bottom=0.150, left=0.1, right=0.96)

        if save_path is not None:
            target_fig = fig if fig is not None else ax.figure
            target_fig.savefig(os.fspath(save_path), dpi=300, bbox_inches="tight")

        if show and created_fig:
            plt.show()
        elif created_fig and fig is not None and save_path is not None:
            plt.close(fig)

        return ax

    def __repr__(self) -> str:
        return (
            f"<Spectrum '{self.title}' | {self.num_points} points "
            f"({self.start_wavelength} -> {self.end_wavelength} nm)>"
        )


def _unique_column_names(spectra: list[Spectrum]) -> list[str]:
    """Generates unique column names preserving order when titles collide."""
    counts: dict[str, int] = {}
    names: list[str] = []
    for s in spectra:
        base = s.title
        if base in counts:
            counts[base] += 1
            names.append(f"{base}_{counts[base]}")
        else:
            counts[base] = 1
            names.append(base)
    return names


def spectra_to_dataframe(
    spectra: list[Spectrum],
    align: str = "auto",
    step: float | None = None,
    decimals: int = 2,
) -> pd.DataFrame:
    """
    Combines a list of Spectrum objects into a single pandas DataFrame aligned by wavelength.

    Args:
        spectra: List of Spectrum objects to combine.
        align: Alignment strategy:
            - ``'auto'``: Fast direct table when grids are identical; interpolates onto a
              clean nominal grid when spectra share point count with tiny hardware encoder
              jitter (WinUV v3.00+); otherwise exact outer join.
            - ``'exact'``: Exact wavelength outer join without interpolation.
            - ``'round'``: Round wavelengths to ``decimals`` decimal places before joining.
            - ``'interpolate'``: Resample all spectra onto a uniform common grid.
        step: Explicit wavelength step (nm) when ``align='interpolate'``.
        decimals: Decimal precision when ``align='round'``.
    """
    if not spectra:
        return pd.DataFrame()

    col_names = _unique_column_names(spectra)
    ref = spectra[0]
    ascending = ref.start_wavelength <= ref.end_wavelength

    if align == "auto":
        if len(spectra) == 1 or all(
            np.array_equal(ref.wavelengths, s.wavelengths) for s in spectra[1:]
        ):
            data: dict[str, np.ndarray] = {"Wavelength (nm)": ref.wavelengths}
            for col, s in zip(col_names, spectra):
                data[col] = s.absorbances
            return pd.DataFrame(data)

        same_len = ref.num_points >= 2 and all(s.num_points == ref.num_points for s in spectra[1:])
        if same_len:
            tol = max(0.5 * abs(ref.step_size), 0.25)
            ref_sorted = np.sort(ref.wavelengths)
            max_diff = max(
                float(np.max(np.abs(np.sort(s.wavelengths) - ref_sorted))) for s in spectra[1:]
            )
            if max_diff <= tol:
                snap_tol = min(0.05, 0.1 * abs(ref.step_size))
                w0_first = float(ref.wavelengths[0])
                w0_last = float(ref.wavelengths[-1])
                grid = ref.wavelengths.copy()
                for dec in (0, 1, 2, 3, 4):
                    r_first = round(w0_first, dec)
                    r_last = round(w0_last, dec)
                    if (
                        r_first != r_last
                        and abs(w0_first - r_first) <= snap_tol
                        and abs(w0_last - r_last) <= snap_tol
                    ):
                        grid = np.round(
                            np.linspace(r_first, r_last, ref.num_points), max(dec + 2, 4)
                        )
                        break
                data = {"Wavelength (nm)": grid}
                for col, s in zip(col_names, spectra):
                    data[col] = s.interpolate(grid).absorbances
                return pd.DataFrame(data)

        align_mode = "exact"
    else:
        align_mode = align

    if align_mode == "interpolate":
        if step is None:
            steps = [abs(s.step_size) for s in spectra if s.num_points >= 2 and s.step_size != 0.0]
            step_val = float(np.median(steps)) if steps else 1.0
        else:
            step_val = abs(float(step))
        if step_val <= 0.0:
            step_val = 1.0

        lo = min(float(np.min(s.wavelengths)) for s in spectra if s.num_points > 0)
        hi = max(float(np.max(s.wavelengths)) for s in spectra if s.num_points > 0)
        n_grid = max(2, int(round((hi - lo) / step_val)) + 1)
        grid = np.round(np.linspace(lo, hi, n_grid), 4)
        if not ascending:
            grid = grid[::-1]

        tol = max(0.5 * step_val, 1e-6)
        data = {"Wavelength (nm)": grid}
        for col, s in zip(col_names, spectra):
            s_lo = float(np.min(s.wavelengths))
            s_hi = float(np.max(s.wavelengths))
            vals = s.interpolate(grid).absorbances.copy()
            vals[(grid < s_lo - tol) | (grid > s_hi + tol)] = np.nan
            data[col] = vals
        return pd.DataFrame(data)

    if align_mode in {"exact", "round"}:
        series_list: list[pd.Series] = []
        for col, s in zip(col_names, spectra):
            wl = np.round(s.wavelengths, decimals) if align_mode == "round" else s.wavelengths
            ser = pd.Series(s.absorbances, index=pd.Index(wl, name="Wavelength (nm)"), name=col)
            if not ser.index.is_unique:
                ser = ser.groupby(level=0).first()
            series_list.append(ser)
        combined = pd.concat(series_list, axis=1)
        combined = combined.sort_index(ascending=ascending).reset_index()
        return combined

    raise ValueError(
        f"Unknown alignment mode '{align}'. Expected 'auto', 'exact', 'round', or 'interpolate'."
    )
