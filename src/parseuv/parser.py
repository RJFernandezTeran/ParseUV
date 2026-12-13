"""
Binary and text parser for Varian/Agilent Cary (.DSW, .BSW, .CSV),
Shimadzu (.SPC), Galactic GRAMS (.SPC), JASCO (.JWS), PerkinElmer (.SP),
and JCAMP-DX (.JDX, .DX) spectrometer files.
"""

from __future__ import annotations

import csv
import datetime
import io
import os
import re
import struct
from pathlib import Path
from typing import Any

import numpy as np
import olefile
import pandas as pd

from .spectrum import Spectrum, is_background_spectrum, spectra_to_dataframe
from .style import get_style_path

SUPPORTED_EXTENSIONS = (".bsw", ".dsw", ".spc", ".jws", ".sp", ".jdx", ".dx", ".csv")

_GALACTIC_Y_TYPES = {
    1: "Transmittance (%T)",
    2: "Absorbance",
    7: "Reflectance (%R)",
}


def _decode_text(data: bytes) -> str:
    """Decodes text bytes with UTF-8 BOM stripping and Latin-1 fallback."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


class CaryFile:
    """
    Parser for spectrometer files across Varian/Agilent Cary (.DSW, .BSW, .CSV),
    Shimadzu / Galactic GRAMS (.SPC), JASCO (.JWS), PerkinElmer (.SP), and
    JCAMP-DX (.JDX, .DX).

    Attributes:
        filepath (str): Absolute path to the spectrometer file.
        file_type (str): Format type ('DSW', 'BSW', 'SPC', 'JWS', 'SP', 'JDX', or 'CSV').
        header (dict): Extracted header metadata (magic, instrument, software, date/time, scan rate).
        spectra (list[Spectrum]): List of parsed Spectrum objects.
    """

    def __init__(self, filepath: str | os.PathLike[str]):
        self.filepath = os.path.abspath(os.fspath(filepath))
        if not os.path.isfile(self.filepath):
            raise FileNotFoundError(f"File not found: {self.filepath}")

        ext = os.path.splitext(self.filepath)[1].upper()
        if ext == ".BSW":
            self.file_type = "BSW"
        elif ext == ".DSW":
            self.file_type = "DSW"
        elif ext == ".SPC":
            self.file_type = "SPC"
        elif ext == ".JWS":
            self.file_type = "JWS"
        elif ext == ".SP":
            self.file_type = "SP"
        elif ext in {".JDX", ".DX"}:
            self.file_type = "JDX"
        elif ext == ".CSV":
            self.file_type = "CSV"
        else:
            self.file_type = "CARY"

        with open(self.filepath, "rb") as f:
            self._data = f.read()

        if self._data.startswith(b"\xd0\xcf\x11\xe0"):
            self._dispatch_ole2()
        elif self._data.startswith(b"PEPE") or ext == ".SP":
            self.file_type = "SP"
            self.header = {
                "magic": "PerkinElmer SP",
                "filepath": self.filepath,
                "filename": os.path.basename(self.filepath),
                "file_type": "SP",
            }
            if self._data.startswith(b"PEPE"):
                self.spectra = self._parse_perkinelmer_pepe()
            else:
                self.spectra = self._parse_perkinelmer_ascii()
        elif self.file_type == "SPC":
            self.header = {
                "magic": "Galactic GRAMS SPC",
                "filepath": self.filepath,
                "filename": os.path.basename(self.filepath),
                "file_type": "SPC",
            }
            self.spectra = self._parse_galactic_spc()
        elif self.file_type == "JDX" or (
            not self._data.startswith(b"\x11Varian")
            and (
                "##jcamp-dx" in _decode_text(self._data[:2048]).lstrip().lower()
                or _decode_text(self._data[:1024]).lstrip().lower().startswith("##title=")
            )
        ):
            self.file_type = "JDX"
            self.header = {
                "magic": "JCAMP-DX",
                "filepath": self.filepath,
                "filename": os.path.basename(self.filepath),
                "file_type": "JDX",
            }
            self.spectra = self._parse_jcamp()
        elif self.file_type == "CSV":
            self.header = {
                "magic": "CSV",
                "filepath": self.filepath,
                "filename": os.path.basename(self.filepath),
                "file_type": "CSV",
            }
            self.spectra = self._parse_csv_file()
        else:
            self.header = self._parse_header()
            self.spectra = self._parse_spectra()

    def _dispatch_ole2(self) -> None:
        """Inspects an OLE2 container and routes to JASCO (.JWS) or Shimadzu (.SPC)."""
        try:
            with olefile.OleFileIO(io.BytesIO(self._data)) as ole:
                streams = ["/".join(s) for s in ole.listdir()]
                stream_names_lower = {s.lower(): s for s in streams}
                by_basename = {s.rsplit("/", 1)[-1].lower(): s for s in streams}

                jws_map: dict[str, str] | None = None
                if "datainfo" in stream_names_lower and "y-data" in stream_names_lower:
                    jws_map = stream_names_lower
                elif "datainfo" in by_basename and "y-data" in by_basename:
                    jws_map = {
                        "datainfo": by_basename["datainfo"],
                        "y-data": by_basename["y-data"],
                    }
                    if "x-data" in by_basename:
                        jws_map["x-data"] = by_basename["x-data"]

                if jws_map is not None:
                    self.file_type = "JWS"
                    self.header = {
                        "magic": "JASCO JWS / OLE2",
                        "filepath": self.filepath,
                        "filename": os.path.basename(self.filepath),
                        "file_type": "JWS",
                        "software": "JASCO Spectra Manager",
                    }
                    self.spectra = self._parse_jws_ole(ole, jws_map)
                    return

                self.file_type = "SPC"
                self.header = {
                    "magic": "Shimadzu SPC / OLE2",
                    "filepath": self.filepath,
                    "filename": os.path.basename(self.filepath),
                    "file_type": "SPC",
                }
                self.spectra = self._parse_shimadzu_ole(ole, streams)
                return
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"Unable to parse OLE2 spectrometer file: {self.filepath}") from exc

    def _extract_cary_text_metadata(self, data: bytes) -> dict[str, Any]:
        """Extracts acquisition date, software, instrument, scan rate, SBW, and mode from Cary files."""
        meta: dict[str, Any] = {}
        ascii_blocks = [
            x.decode("ascii", errors="ignore").strip() for x in re.findall(b"[\x20-\x7e]{4,}", data)
        ]

        for item in ascii_blocks:
            if "Scan Rate (nm/min)" in item:
                val = item.split("Scan Rate (nm/min)")[-1].strip(" .\t\r\n:")
                m_val = re.search(r"\d+(?:\.\d+)?", val)
                if m_val:
                    meta["scan_rate"] = f"{float(m_val.group(0)):.2f} nm/min"
            elif "Ave. Time (sec)" in item or "Average Time (sec)" in item:
                val = item.split("(sec)")[-1].strip(" .\t\r\n:")
                m_val = re.search(r"\d+(?:\.\d+)?", val)
                if m_val:
                    meta["ave_time"] = f"{float(m_val.group(0)):.4f} s"
            elif "SBW (nm)" in item:
                val = item.split("SBW (nm)")[-1].strip(" .\t\r\n:")
                m_val = re.search(r"\d+(?:\.\d+)?", val)
                if m_val:
                    meta["sbw"] = f"{float(m_val.group(0)):.2f} nm"
                    meta["slit_width"] = meta["sbw"]
            elif "Y Mode" in item or "Ordinate Mode" in item:
                low = item.lower()
                if "%t" in low or "transmittance" in low:
                    meta["measuring_mode"] = "Transmittance (%T)"
                    meta["y_unit"] = "Transmittance (%T)"
                elif "%r" in low or "reflectance" in low:
                    meta["measuring_mode"] = "Reflectance (%R)"
                    meta["y_unit"] = "Reflectance (%R)"
                elif "abs" in low:
                    meta["measuring_mode"] = "Absorbance"
                    meta["y_unit"] = "Absorbance"
            elif item.startswith("Instrument") and "Cary" in item:
                val = item.replace("Instrument", "").strip(" .\t\r\n:")
                if val:
                    meta["instrument"] = val
            elif "Date/Time stamp:" in item:
                val = item.split("Date/Time stamp:")[-1].strip(" .\t\r\n")
                if val:
                    meta["date_time"] = val
            elif not meta.get("date_time"):
                m = re.search(
                    r"\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s+[AP]M)?)?\b",
                    item,
                )
                if m:
                    meta["date_time"] = m.group(0)

        if not meta.get("instrument"):
            if b"Cary 5000" in data:
                meta["instrument"] = "Cary 5000"
            elif b"Cary 50" in data:
                meta["instrument"] = "Cary 50"
            elif b"Cary" in data:
                meta["instrument"] = "Varian Cary"

        meta["software"] = "Varian Cary WinUV"
        return meta

    def _parse_header(self) -> dict[str, Any]:
        """Validates the file magic bytes and extracts default parameters for Cary files."""
        if len(self._data) < 18:
            raise ValueError(
                f"File too small to be a valid Cary spectrometer file: {self.filepath}"
            )

        str_len = self._data[0]
        magic = self._data[1 : 1 + str_len].decode("ascii", errors="ignore")
        if not magic.startswith("Varian UV-VIS"):
            raise ValueError(
                f"Invalid file format (header magic: '{magic}'). Expected 'Varian UV-VIS...'."
            )

        start_w, end_w, n_pts = None, None, None
        try:
            v1 = struct.unpack("<f", self._data[0x5D:0x61])[0]
            v2 = struct.unpack("<f", self._data[0x61:0x65])[0]
            v3 = struct.unpack("<i", self._data[0x6D:0x71])[0]
            if 190 <= v1 <= 1100 and 190 <= v2 <= 1100 and 1 <= v3 <= 10000:
                end_w, start_w, n_pts = v1, v2, v3
        except Exception:
            pass

        step_size = None
        sweep_direction = None
        if start_w is not None and end_w is not None and n_pts and n_pts > 1:
            step_size = (end_w - start_w) / (n_pts - 1)
            sweep_direction = "Decreasing" if end_w < start_w else "Increasing"

        scan_mode = (
            "Continuous Wavelength Sweep (TContinuumStore)"
            if b"TContinuumStore" in self._data
            else "Wavelength Scan"
        )

        header_dict: dict[str, Any] = {
            "magic": magic,
            "filepath": self.filepath,
            "filename": os.path.basename(self.filepath),
            "file_type": self.file_type,
            "scan_mode": scan_mode,
            "default_start_wavelength": start_w,
            "default_end_wavelength": end_w,
            "default_num_points": n_pts,
            "default_step_size": step_size,
            "sweep_direction": sweep_direction,
        }
        cary_text_meta = self._extract_cary_text_metadata(self._data)
        header_dict.update(cary_text_meta)
        return header_dict

    def _find_cary_candidate_offsets(self, data: bytes) -> list[int]:
        """Vectorized pre-scan across all 8 byte alignments to locate spectral pair starts."""
        n_bytes = len(data)
        if n_bytes < 16:
            return []

        candidates: list[int] = []
        for align in range(8):
            usable = ((n_bytes - align) // 8) * 8
            if usable < 16:
                continue
            arr = np.frombuffer(data, dtype="<f4", count=usable // 4, offset=align)
            w = arr[0::2]
            y = arr[1::2]
            with np.errstate(invalid="ignore"):
                dw = np.abs(w[1:] - w[:-1])
                mask = (
                    np.isfinite(w[:-1])
                    & np.isfinite(w[1:])
                    & np.isfinite(y[:-1])
                    & np.isfinite(y[1:])
                    & (w[:-1] >= 190.0)
                    & (w[:-1] <= 1100.0)
                    & (w[1:] >= 190.0)
                    & (w[1:] <= 1100.0)
                    & (dw >= 0.01)
                    & (dw <= 25.0)
                    & (y[:-1] >= -10.0)
                    & (y[:-1] <= 100.0)
                    & (y[1:] >= -10.0)
                    & (y[1:] <= 100.0)
                )
            idxs = np.flatnonzero(mask)
            for k in idxs:
                candidates.append(align + int(k) * 8)

        candidates.sort()
        return candidates

    def _parse_spectra(self) -> list[Spectrum]:
        """
        Scans the binary stream for Cary spectral data blocks and metadata headers.

        Handles both fixed arithmetic wavelength steps and empirical monochromator encoder
        wavelength arrays across variable sampling intervals (0.01 nm to 25.0 nm step sizes).
        """
        data = self._data
        blocks: list[dict[str, Any]] = []
        candidates = self._find_cary_candidate_offsets(data)

        skip_until = -1
        for i in candidates:
            if i < skip_until or i > len(data) - 16:
                continue

            w0, y0 = struct.unpack("<ff", data[i : i + 8])
            w1, y1 = struct.unpack("<ff", data[i + 8 : i + 16])
            dw = w1 - w0
            is_decreasing = dw < 0

            pts_w = [round(w0, 3), round(w1, 3)]
            pts_y = [y0, y1]
            prev_raw_w = w1
            curr = i + 16

            while curr + 8 <= len(data):
                cw, cy = struct.unpack("<ff", data[curr : curr + 8])
                step = cw - prev_raw_w

                if 190.0 <= cw <= 1100.0 and -10.0 <= cy <= 1000.0:
                    if is_decreasing and (-30.0 <= step <= -0.001):
                        pts_w.append(round(cw, 3))
                        pts_y.append(cy)
                        prev_raw_w = cw
                        curr += 8
                    elif (not is_decreasing) and (0.001 <= step <= 30.0):
                        pts_w.append(round(cw, 3))
                        pts_y.append(cy)
                        prev_raw_w = cw
                        curr += 8
                    else:
                        break
                else:
                    break

            if len(pts_w) >= 30:
                title = f"Spectrum_{len(blocks) + 1}"
                title_offset = i - 256
                if title_offset >= 0:
                    try:
                        raw_slice = data[title_offset : title_offset + 128]
                        null_idx = raw_slice.find(b"\x00")
                        raw_title = raw_slice[:null_idx] if null_idx != -1 else raw_slice
                        if all(32 <= b <= 126 for b in raw_title):
                            s = raw_title.decode("ascii").strip()
                            if s and any(c.isalnum() for c in s):
                                title = s
                    except Exception:
                        pass

                blocks.append(
                    {
                        "title": title,
                        "offset": i,
                        "end_offset": curr,
                        "num_points": len(pts_w),
                        "start_wavelength": pts_w[0],
                        "end_wavelength": pts_w[-1],
                        "wavelengths": pts_w,
                        "absorbances": pts_y,
                    }
                )
                skip_until = curr

        unique_blocks: list[dict[str, Any]] = []
        for b in sorted(blocks, key=lambda x: x["offset"]):
            if not unique_blocks:
                unique_blocks.append(b)
            else:
                prev = unique_blocks[-1]
                if b["offset"] < prev["end_offset"]:
                    if b["num_points"] > prev["num_points"]:
                        unique_blocks[-1] = b
                else:
                    unique_blocks.append(b)

        spectra_list: list[Spectrum] = []
        title_counts: dict[str, int] = {}
        for b in unique_blocks:
            t = b["title"]
            if t in title_counts:
                title_counts[t] += 1
                unique_title = f"{t}_{title_counts[t]}"
            else:
                title_counts[t] = 1
                unique_title = t

            step_s = (
                (b["end_wavelength"] - b["start_wavelength"]) / (b["num_points"] - 1)
                if b["num_points"] > 1
                else 0.0
            )
            sweep_dir = (
                "Decreasing" if b["end_wavelength"] < b["start_wavelength"] else "Increasing"
            )
            scan_m = (
                "Continuous Wavelength Sweep (TContinuumStore)"
                if b"TContinuumStore" in self._data
                else "Wavelength Scan"
            )

            spec_meta: dict[str, Any] = {
                "file_offset": b["offset"],
                "data_bytes": (b["end_offset"] - b["offset"]),
                "start_wavelength": b["start_wavelength"],
                "end_wavelength": b["end_wavelength"],
                "num_points": b["num_points"],
                "step_size": step_s,
                "sweep_direction": sweep_dir,
                "scan_mode": scan_m,
                "min_absorbance": float(min(b["absorbances"])),
                "max_absorbance": float(max(b["absorbances"])),
                "file_type": self.file_type,
            }
            spec_meta.update(self.header)

            spectrum = Spectrum(
                title=unique_title,
                wavelengths=b["wavelengths"],
                absorbances=b["absorbances"],
                metadata=spec_meta,
            )
            spectra_list.append(spectrum)

        return spectra_list

    def _extract_spc_ole_metadata(
        self,
        ole: olefile.OleFileIO,
        streams: list[str],
        prefix: str = "",
    ) -> dict[str, Any]:
        """Extracts instrumental methods, timestamps, sample names, and header metadata from Shimadzu OLE2."""
        metadata: dict[str, Any] = {}
        method_props: dict[str, str] = {}
        header_info: list[str] = []

        scoped = [s for s in streams if s.startswith(prefix)] if prefix else streams

        for path in scoped:
            if "DataSetHeaderInfo" in path:
                try:
                    raw = ole.openstream(path).read()
                    # Parse length-prefixed dataset label and OLE Automation timestamp
                    if raw:
                        label_len = raw[0]
                        if 1 <= label_len < len(raw) and all(
                            32 <= b <= 126 for b in raw[1 : 1 + label_len]
                        ):
                            ds_label = (
                                raw[1 : 1 + label_len].decode("ascii", errors="ignore").strip()
                            )
                            if ds_label:
                                metadata["dataset_label"] = ds_label
                            ts_off = 5 + label_len
                            if ts_off + 8 <= len(raw):
                                ole_days = struct.unpack_from("<d", raw, ts_off)[0]
                                if 20000.0 < ole_days < 80000.0:
                                    dt = datetime.datetime(1899, 12, 30) + datetime.timedelta(
                                        days=ole_days
                                    )
                                    metadata["date_time"] = dt.strftime("%Y-%m-%d %H:%M:%S")
                    matches = [
                        x.decode("ascii", errors="ignore").strip()
                        for x in re.findall(b"[\x20-\x7e]{2,}", raw)
                        if x.decode("ascii", errors="ignore").strip()
                    ]
                    header_info.extend(matches)
                    if "UVProbe" in matches:
                        idx = matches.index("UVProbe")
                        if idx + 1 < len(matches) and re.match(r"^\d+(\.\d+)+$", matches[idx + 1]):
                            metadata["software"] = f"Shimadzu UVProbe {matches[idx + 1]}"
                        else:
                            metadata["software"] = "Shimadzu UVProbe"
                except Exception:
                    pass
            elif "MethodStorage/PageTexts" in path:
                try:
                    raw = ole.openstream(path).read()
                    matches = [
                        x.decode("ascii", errors="ignore").strip()
                        for x in re.findall(b"[\x20-\x7e]{2,}", raw)
                        if x.decode("ascii", errors="ignore").strip()
                    ]
                    i = 0
                    while i < len(matches):
                        item = matches[i]
                        if item.endswith(":") and (i + 1) < len(matches):
                            val = matches[i + 1]
                            if not val.startswith("[") and not val.endswith(":"):
                                key = item[:-1].strip()
                                method_props[key] = val
                                i += 1
                        i += 1
                except Exception:
                    pass
            elif "DataSetHistory" in path:
                try:
                    raw = ole.openstream(path).read()
                    m_hist = re.search(rb"Created new data set:\s*(.+?)(?:\x00|$)", raw)
                    if m_hist:
                        text_line = m_hist.group(1).decode("ascii", errors="ignore").strip()
                        # Trim trailing ' - RawData.' suffix if present
                        cleaned = re.sub(r"\s*-\s*RawData\.?$", "", text_line, flags=re.I).strip()
                        if cleaned:
                            metadata["sample_name"] = cleaned
                    hist = [
                        x.decode("ascii", errors="ignore").strip()
                        for x in re.findall(b"[\x20-\x7e]{3,}", raw)
                        if x.decode("ascii", errors="ignore").strip()
                    ]
                    if hist:
                        metadata["history"] = hist
                except Exception:
                    pass

        if method_props:
            metadata["method_properties"] = method_props
            for k, v in method_props.items():
                clean_key = (
                    k.lower().replace(" ", "_").replace(".", "").replace("(", "").replace(")", "")
                )
                metadata[clean_key] = v

        if "instrument_type" in metadata and not metadata.get("instrument"):
            metadata["instrument"] = metadata["instrument_type"]

        if header_info:
            metadata["header_info"] = header_info

        return metadata

    def _parse_shimadzu_ole(self, ole: olefile.OleFileIO, streams: list[str]) -> list[Spectrum]:
        """Parses Shimadzu UVProbe OLE2 Compound (.SPC) files."""
        global_meta = self._extract_spc_ole_metadata(ole, streams)
        self.header.update(global_meta)

        dataset_paths: set[tuple[str, str]] = set()
        for s in streams:
            if "DataSpectrumStorage/Data/X Data." in s:
                prefix, num = s.split("DataSpectrumStorage/Data/X Data.", 1)
                dataset_paths.add((prefix, num))

        if not dataset_paths:
            raise ValueError(
                f"No spectral data streams found in Shimadzu SPC file: {self.filepath}"
            )

        spectra: list[Spectrum] = []
        base_name = os.path.splitext(os.path.basename(self.filepath))[0]
        title_counts: dict[str, int] = {}

        stream_set = set(streams)
        for prefix, num in sorted(dataset_paths):
            x_stream_name = f"{prefix}DataSpectrumStorage/Data/X Data.{num}"
            y_stream_name = f"{prefix}DataSpectrumStorage/Data/Y Data.{num}"
            if y_stream_name not in stream_set:
                continue

            ds_meta = (
                self._extract_spc_ole_metadata(ole, streams, prefix=prefix)
                if prefix
                else dict(global_meta)
            )

            ds_label = str(ds_meta.get("dataset_label", "")).strip()
            sample_name = str(ds_meta.get("sample_name", "")).strip()
            if ds_label and ds_label.lower() not in {"rawdata", "data"}:
                raw_title = ds_label
            elif sample_name:
                raw_title = sample_name
            elif len(dataset_paths) == 1:
                raw_title = base_name
            else:
                raw_title = f"{base_name}_{num}"

            if raw_title in title_counts:
                title_counts[raw_title] += 1
                title = f"{raw_title}_{title_counts[raw_title]}"
            else:
                title_counts[raw_title] = 1
                title = raw_title

            x_data = ole.openstream(x_stream_name).read()
            y_data = ole.openstream(y_stream_name).read()

            n_pts = min(len(x_data) // 8, len(y_data) // 8)

            x_vals = list(struct.unpack(f"<{n_pts}d", x_data[: n_pts * 8]))
            y_vals = list(struct.unpack(f"<{n_pts}d", y_data[: n_pts * 8]))

            spec_meta: dict[str, Any] = {
                "stream_index": num,
                "file_type": "Shimadzu_SPC",
                "start_wavelength": float(x_vals[0]) if x_vals else 0.0,
                "end_wavelength": float(x_vals[-1]) if x_vals else 0.0,
                "num_points": len(x_vals),
                "min_absorbance": float(min(y_vals)) if y_vals else 0.0,
                "max_absorbance": float(max(y_vals)) if y_vals else 0.0,
            }
            spec_meta.update(ds_meta)

            spectra.append(
                Spectrum(
                    title=title,
                    wavelengths=x_vals,
                    absorbances=y_vals,
                    metadata=spec_meta,
                )
            )

        if not spectra:
            raise ValueError(
                f"No complete X/Y spectral stream pairs found in Shimadzu SPC file: {self.filepath}"
            )
        return spectra

    def _decode_galactic_y(
        self,
        raw: bytes,
        offset: int,
        n_pts: int,
        exp: int,
        is_16bit: bool,
        endian: str,
    ) -> np.ndarray:
        """Decodes Galactic GRAMS Y arrays supporting float32 (exp == -128) and scaled ints."""
        if exp == -128 or exp == 0x80:
            byte_len = n_pts * 4
            if offset + byte_len > len(raw):
                raise ValueError("Truncated Galactic SPC float32 Y data.")
            return np.frombuffer(raw, dtype=f"{endian}f4", count=n_pts, offset=offset).astype(
                np.float64
            )

        if is_16bit:
            byte_len = n_pts * 2
            if offset + byte_len > len(raw):
                raise ValueError("Truncated Galactic SPC 16-bit Y data.")
            ints = np.frombuffer(raw, dtype=f"{endian}i2", count=n_pts, offset=offset).astype(
                np.float64
            )
            return ints * (2.0 ** (exp - 16))

        byte_len = n_pts * 4
        if offset + byte_len > len(raw):
            raise ValueError("Truncated Galactic SPC 32-bit Y data.")
        ints = np.frombuffer(raw, dtype=f"{endian}i4", count=n_pts, offset=offset).astype(
            np.float64
        )
        return ints * (2.0 ** (exp - 32))

    def _parse_galactic_spc(self) -> list[Spectrum]:
        """
        Parses Galactic GRAMS binary .SPC files (versions 0x4B, 0x4C, and legacy 0x4D).
        Supports IEEE float32 (fexp == -128), fixed-point 32-bit/16-bit scaled integers,
        explicit X arrays (TXVALS / TXYXYS), and multi-subfile datasets (TMULTI).
        """
        data = self._data
        if len(data) < 256:
            raise ValueError(f"Unable to parse Galactic SPC file (too small): {self.filepath}")

        ftflgs = data[0]
        fversn = data[1]
        base_name = os.path.splitext(os.path.basename(self.filepath))[0]

        # Legacy 256-byte Old Format (0x4D)
        if fversn == 0x4D:
            fexp = struct.unpack_from("<b", data, 2)[0]
            fnpts_f, ffirst, flast = struct.unpack_from("<fff", data, 4)
            fnpts = int(round(fnpts_f))
            fytype = data[17]
            y_unit = _GALACTIC_Y_TYPES.get(fytype, "Absorbance")
            is_16bit = bool(ftflgs & 0x01)
            if fnpts <= 0 or fnpts > 1_000_000:
                raise ValueError(f"Invalid point count in legacy SPC file: {fnpts}")

            wavelengths = np.linspace(float(ffirst), float(flast), fnpts)
            bpp = 2 if (is_16bit and fexp != -128) else 4
            y_off = 288 if len(data) >= 288 + fnpts * bpp else 256
            y_vals = self._decode_galactic_y(data, y_off, fnpts, fexp, is_16bit, "<")
            self.header["y_unit"] = y_unit
            return [
                Spectrum(
                    title=base_name,
                    wavelengths=wavelengths,
                    absorbances=y_vals,
                    metadata={"file_type": "Galactic_SPC_Old", "y_unit": y_unit},
                    y_unit=y_unit,
                )
            ]

        if fversn in {0x4B, 0x4C} and len(data) >= 512:
            endian = ">" if fversn == 0x4C else "<"
            fexp = struct.unpack_from(f"{endian}b", data, 3)[0]
            fnpts, ffirst, flast, fnsub = struct.unpack_from(f"{endian}iddi", data, 4)
            fytype = data[29]
            y_unit = _GALACTIC_Y_TYPES.get(fytype, "Absorbance")
            self.header["y_unit"] = y_unit

            is_16bit = bool(ftflgs & 0x01)
            is_multi = bool(ftflgs & 0x04)
            is_xyxys = bool(ftflgs & 0x40)
            has_xvals = bool(ftflgs & 0x80)

            n_subfiles = max(1, fnsub) if is_multi else 1
            pos = 512

            global_x: np.ndarray | None = None
            if has_xvals and not is_xyxys:
                if fnpts <= 0 or pos + fnpts * 4 > len(data):
                    raise ValueError(
                        f"Invalid global X array in Galactic SPC file: {self.filepath}"
                    )
                global_x = np.frombuffer(data, dtype=f"{endian}f4", count=fnpts, offset=pos).astype(
                    np.float64
                )
                pos += fnpts * 4

            spectra: list[Spectrum] = []
            for sub_idx in range(n_subfiles):
                if pos + 32 > len(data):
                    break
                subexp = struct.unpack_from(f"{endian}b", data, pos + 1)[0]
                subnpts = struct.unpack_from(f"{endian}I", data, pos + 16)[0]
                pos += 32

                n_pts = subnpts if (is_xyxys and subnpts > 0) else fnpts
                if n_pts <= 0 or n_pts > 1_000_000:
                    raise ValueError(f"Invalid subfile point count ({n_pts}) in {self.filepath}")

                if is_xyxys:
                    if pos + n_pts * 4 > len(data):
                        raise ValueError("Truncated TXYXYS X array in Galactic SPC file.")
                    wl = np.frombuffer(data, dtype=f"{endian}f4", count=n_pts, offset=pos).astype(
                        np.float64
                    )
                    pos += n_pts * 4
                elif global_x is not None:
                    wl = global_x
                else:
                    wl = np.linspace(float(ffirst), float(flast), n_pts)

                eff_exp = fexp if (not is_multi or (subexp == 0 and fexp != 0)) else subexp
                y_vals = self._decode_galactic_y(data, pos, n_pts, eff_exp, is_16bit, endian)
                pos += n_pts * (2 if is_16bit and eff_exp != -128 else 4)

                title = base_name if n_subfiles == 1 else f"{base_name}_{sub_idx + 1}"
                spectra.append(
                    Spectrum(
                        title=title,
                        wavelengths=wl,
                        absorbances=y_vals,
                        metadata={
                            "file_type": "Galactic_SPC",
                            "subfile_index": sub_idx + 1,
                            "y_unit": y_unit,
                        },
                        y_unit=y_unit,
                    )
                )

            if spectra:
                return spectra

        # Generic fallback for synthetic or non-standard SPC headers
        try:
            if len(data) >= 160:
                fnpts = struct.unpack("<i", data[4:8])[0]
                ffirst = struct.unpack("<d", data[8:16])[0]
                flast = struct.unpack("<d", data[16:24])[0]
                if 1 <= fnpts <= 100000 and 100 <= ffirst <= 10000 and 100 <= flast <= 10000:
                    wavelengths = np.linspace(ffirst, flast, fnpts)
                    pts_offset = 544 if len(data) >= 544 + fnpts * 4 else 512
                    absorbances = struct.unpack(
                        f"<{fnpts}f", data[pts_offset : pts_offset + fnpts * 4]
                    )
                    return [
                        Spectrum(title=base_name, wavelengths=wavelengths, absorbances=absorbances)
                    ]
        except Exception:
            pass

        raise ValueError(f"Unable to parse Shimadzu/Galactic SPC file: {self.filepath}")

    def _parse_jws_ole(
        self, ole: olefile.OleFileIO, stream_names_lower: dict[str, str]
    ) -> list[Spectrum]:
        """Parses JASCO (.JWS) OLE2 compound files containing DataInfo and Y-Data streams."""
        data_info = ole.openstream(stream_names_lower["datainfo"]).read()
        y_bytes = ole.openstream(stream_names_lower["y-data"]).read()

        n_pts_f4 = len(y_bytes) // 4 if len(y_bytes) % 4 == 0 else -1
        n_pts_f8 = len(y_bytes) // 8 if len(y_bytes) % 8 == 0 else -1

        x_first = x_last = x_step = None
        n_pts = None
        dtype = "<f4"

        candidate_offsets = [0x18] + [
            off for off in range(0, max(0, len(data_info) - 24 + 1), 4) if off != 0x18
        ]
        for off in candidate_offsets:
            if off + 24 > len(data_info):
                continue
            xf, xl, xs = struct.unpack_from("<ddd", data_info, off)
            if not (np.isfinite(xf) and np.isfinite(xl) and np.isfinite(xs)) or xs == 0.0:
                continue
            ratio = abs(xl - xf) / abs(xs)
            if (
                not np.isfinite(ratio)
                or ratio < 1.0
                or ratio > 1_000_000.0
                or abs(ratio - round(ratio)) >= 1e-3
            ):
                continue
            est_pts = int(round(ratio)) + 1
            if est_pts == n_pts_f4:
                x_first, x_last, x_step, n_pts, dtype = xf, xl, xs, est_pts, "<f4"
                break
            if est_pts == n_pts_f8:
                x_first, x_last, x_step, n_pts, dtype = xf, xl, xs, est_pts, "<f8"
                break

        if n_pts is None or x_first is None or x_last is None:
            raise ValueError(
                f"Unable to decode DataInfo axis parameters in JWS file: {self.filepath}"
            )

        y_vals = np.frombuffer(y_bytes, dtype=dtype, count=n_pts).astype(np.float64)

        if "x-data" in stream_names_lower:
            x_bytes = ole.openstream(stream_names_lower["x-data"]).read()
            if len(x_bytes) == n_pts * 8:
                wavelengths = np.frombuffer(x_bytes, dtype="<f8", count=n_pts).astype(np.float64)
            elif len(x_bytes) == n_pts * 4:
                wavelengths = np.frombuffer(x_bytes, dtype="<f4", count=n_pts).astype(np.float64)
            else:
                wavelengths = np.linspace(x_first, x_last, n_pts)
        else:
            wavelengths = np.linspace(x_first, x_last, n_pts)

        actual_step = (x_last - x_first) / (n_pts - 1) if n_pts > 1 else x_step
        base_name = os.path.splitext(os.path.basename(self.filepath))[0]
        meta = {
            "file_type": "JWS",
            "software": "JASCO Spectra Manager",
            "start_wavelength": float(wavelengths[0]),
            "end_wavelength": float(wavelengths[-1]),
            "num_points": n_pts,
            "step_size": float(actual_step),
        }
        self.header.update(meta)
        return [
            Spectrum(title=base_name, wavelengths=wavelengths, absorbances=y_vals, metadata=meta)
        ]

    def _parse_perkinelmer_pepe(self) -> list[Spectrum]:
        """Parses PerkinElmer binary PEPE (.SP) files (DSet2DC1DIBlock block 120)."""
        data = self._data
        if len(data) < 50 or not data.startswith(b"PEPE"):
            raise ValueError(f"Invalid PerkinElmer PEPE header: {self.filepath}")

        x0 = x_delta = None
        n_pts = None
        y_vals: np.ndarray | None = None
        pe_y_unit: str | None = None

        pos = 44
        while pos + 6 <= len(data):
            block_id, block_size = struct.unpack_from("<hi", data, pos)
            pos += 6
            if block_size < 0 or pos + block_size > len(data):
                break
            payload = data[pos : pos + block_size]
            pos += block_size

            if block_id == 120 and len(payload) >= 6:
                first_tag = struct.unpack_from("<h", payload, 0)[0]
                if first_tag > 0:
                    p = 0
                    while p + 6 <= len(payload):
                        tag, size = struct.unpack_from("<hi", payload, p)
                        p += 6
                        if size < 0 or p + size > len(payload):
                            break
                        chunk = payload[p : p + size]
                        p += size
                        abs_tag = abs(tag)
                        if abs_tag == 29839 and len(chunk) >= 8:
                            x0 = struct.unpack_from("<d", chunk, 0)[0]
                        elif abs_tag == 29838 and len(chunk) >= 8:
                            x_delta = struct.unpack_from("<d", chunk, 0)[0]
                        elif abs_tag == 29835 and len(chunk) >= 4:
                            n_pts = struct.unpack_from("<I", chunk, 0)[0]
                        elif abs_tag == 29828 and len(chunk) >= 8:
                            if len(chunk) >= 4:
                                inner_len = struct.unpack_from("<I", chunk, 0)[0]
                                if inner_len == len(chunk) - 4 and inner_len % 8 == 0:
                                    y_vals = np.frombuffer(chunk, dtype="<f8", offset=4).astype(
                                        np.float64
                                    )
                                    continue
                            if len(chunk) % 8 == 0:
                                y_vals = np.frombuffer(chunk, dtype="<f8").astype(np.float64)
                else:
                    p = 0
                    while p + 2 <= len(payload):
                        tag = struct.unpack_from("<h", payload, p)[0]
                        p += 2
                        if tag == -29839 and p + 8 <= len(payload):
                            x0 = struct.unpack_from("<d", payload, p)[0]
                            p += 8
                        elif tag == -29838 and p + 8 <= len(payload):
                            x_delta = struct.unpack_from("<d", payload, p)[0]
                            p += 8
                        elif tag == -29837 and p + 8 <= len(payload):
                            p += 8
                        elif tag == -29835 and p + 4 <= len(payload):
                            n_pts = struct.unpack_from("<I", payload, p)[0]
                            p += 4
                        elif tag in {-29833, -29832} and p + 8 <= len(payload):
                            p += 8
                        elif tag in {-29842, -29841, -29840, -29827} and p + 2 <= len(payload):
                            slen = struct.unpack_from("<H", payload, p)[0]
                            if tag == -29841 and p + 2 + slen <= len(payload):
                                y_unit_raw = (
                                    payload[p + 2 : p + 2 + slen]
                                    .decode("ascii", errors="ignore")
                                    .strip()
                                )
                                if y_unit_raw:
                                    pe_y_unit = y_unit_raw
                            p += 2 + slen
                        elif tag in {-29836, -29834, -29831, -29830, -29829} and p + 2 <= len(
                            payload
                        ):
                            p += 2
                        elif tag == -29828 and p + 4 <= len(payload):
                            byte_len = struct.unpack_from("<I", payload, p)[0]
                            p += 4
                            if p + byte_len <= len(payload) and byte_len % 8 == 0:
                                y_vals = np.frombuffer(
                                    payload, dtype="<f8", count=byte_len // 8, offset=p
                                ).astype(np.float64)
                            p += byte_len
                        elif y_vals is None:
                            while p + 2 <= len(payload):
                                cand = struct.unpack_from("<h", payload, p)[0]
                                if cand in {-29839, -29838, -29835, -29828}:
                                    break
                                p += 2
                        else:
                            break

        if y_vals is None or x0 is None or x_delta is None:
            raise ValueError(f"Missing spectral data block in PerkinElmer SP file: {self.filepath}")

        count = len(y_vals) if n_pts is None else min(n_pts, len(y_vals))
        y_vals = y_vals[:count]
        wavelengths = x0 + x_delta * np.arange(count, dtype=np.float64)
        base_name = os.path.splitext(os.path.basename(self.filepath))[0]

        meta: dict[str, Any] = {
            "file_type": "PerkinElmer_SP",
            "software": "PerkinElmer UV WinLab",
            "start_wavelength": float(wavelengths[0]),
            "end_wavelength": float(wavelengths[-1]),
            "num_points": count,
            "step_size": float(x_delta),
        }
        if pe_y_unit:
            meta["y_unit"] = pe_y_unit
        self.header.update(meta)
        return [
            Spectrum(
                title=base_name,
                wavelengths=wavelengths,
                absorbances=y_vals,
                metadata=meta,
                y_unit=pe_y_unit,
            )
        ]

    def _parse_perkinelmer_ascii(self) -> list[Spectrum]:
        """Parses PerkinElmer ASCII UV WinLab (.SP) files containing a #DATA marker."""
        text = _decode_text(self._data)
        lines = text.splitlines()

        data_idx = None
        for idx, line in enumerate(lines):
            if line.strip().upper().startswith("#DATA"):
                data_idx = idx
                break

        if data_idx is None:
            raise ValueError(f"Unable to locate #DATA section in ASCII SP file: {self.filepath}")

        header_lines = lines[:data_idx]
        y_unit = "Absorbance"
        title = os.path.splitext(os.path.basename(self.filepath))[0]
        meta: dict[str, Any] = {
            "file_type": "PerkinElmer_SP_ASCII",
            "software": "PerkinElmer UV WinLab",
        }

        for hline in header_lines:
            s = hline.strip()
            if not s or s.startswith("#"):
                continue
            low = s.lower()
            if "%t" in low or "transmittance" in low:
                y_unit = "Transmittance (%T)"
            elif "%r" in low or "reflectance" in low:
                y_unit = "Reflectance (%R)"
            elif s.endswith(".sp") or s.endswith(".SP"):
                title = os.path.splitext(os.path.basename(s))[0]

        wl_list: list[float] = []
        y_list: list[float] = []
        for line in lines[data_idx + 1 :]:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = [p for p in re.split(r"[\s,;]+", s) if p]
            if len(parts) >= 2:
                try:
                    wl_list.append(float(parts[0]))
                    y_list.append(float(parts[1]))
                except ValueError:
                    continue

        if not wl_list:
            raise ValueError(f"No spectral data points found in ASCII SP file: {self.filepath}")

        meta["y_unit"] = y_unit
        self.header.update(meta)
        return [
            Spectrum(
                title=title,
                wavelengths=wl_list,
                absorbances=y_list,
                metadata=meta,
                y_unit=y_unit,
            )
        ]

    def _parse_jcamp(self) -> list[Spectrum]:
        """Parses single or multi-block JCAMP-DX (.JDX, .DX) files."""
        text = _decode_text(self._data)
        lines = text.splitlines()

        blocks: list[list[str]] = []
        current: list[str] = []
        title_re = re.compile(r"^##\s*TITLE\s*=", re.I)
        end_re = re.compile(r"^##\s*END\s*=", re.I)
        xy_re = re.compile(r"^##\s*XY(?:DATA|POINTS)\s*=", re.I)

        for line in lines:
            s_line = line.strip()
            if title_re.match(s_line) and current:
                if any(xy_re.match(l.strip()) for l in current):
                    blocks.append(current)
                # Discard LINK parent blocks without spectral data when a child ##TITLE= begins
                current = [line]
                continue
            current.append(line)
            if end_re.match(s_line):
                if any(xy_re.match(l.strip()) for l in current):
                    blocks.append(current)
                current = []
        if current and any(xy_re.match(l.strip()) for l in current):
            blocks.append(current)

        if not blocks:
            raise ValueError(f"No JCAMP-DX spectral blocks found in file: {self.filepath}")

        base_name = os.path.splitext(os.path.basename(self.filepath))[0]
        spectra: list[Spectrum] = []
        title_counts: dict[str, int] = {}

        for idx, blk in enumerate(blocks, 1):
            ldr: dict[str, str] = {}
            data_mode: str | None = None
            data_lines: list[str] = []
            in_data = False

            for raw_line in blk:
                stripped = raw_line.strip()
                if not stripped or stripped.startswith("$$"):
                    continue
                if stripped.startswith("##"):
                    in_data = False
                    no_comment = stripped.split("$$", 1)[0].strip()
                    if "=" in no_comment:
                        k_raw, v_raw = no_comment[2:].split("=", 1)
                        k = re.sub(r"[\s_-]+", "", k_raw).upper()
                        v = v_raw.strip()
                        if k in {"XYDATA", "XYPOINTS"}:
                            data_mode = k
                            in_data = True
                            ldr[k] = v
                        elif k == "END":
                            break
                        else:
                            ldr[k] = v
                elif in_data:
                    clean = stripped.split("$$", 1)[0].strip()
                    if clean:
                        data_lines.append(clean)

            if not data_lines or data_mode is None:
                continue

            xfactor = float(ldr.get("XFACTOR", "1.0"))
            yfactor = float(ldr.get("YFACTOR", "1.0"))
            xunits = ldr.get("XUNITS", "NANOMETERS").upper()
            yunits = ldr.get("YUNITS", "ABSORBANCE")

            x_vals: list[float] = []
            y_vals: list[float] = []
            num_re = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")

            if data_mode == "XYPOINTS":
                for dl in data_lines:
                    nums = [float(m) for m in num_re.findall(dl)]
                    for j in range(0, len(nums) - 1, 2):
                        x_vals.append(nums[j] * xfactor)
                        y_vals.append(nums[j + 1] * yfactor)
            else:
                firstx = float(ldr["FIRSTX"]) if "FIRSTX" in ldr else None
                lastx = float(ldr["LASTX"]) if "LASTX" in ldr else None
                npoints = int(float(ldr["NPOINTS"])) if "NPOINTS" in ldr else None
                if "DELTAX" in ldr:
                    deltax = float(ldr["DELTAX"])
                elif firstx is not None and lastx is not None and npoints and npoints > 1:
                    deltax = (lastx - firstx) / (npoints - 1)
                else:
                    deltax = 1.0

                for dl in data_lines:
                    nums = [float(m) for m in num_re.findall(dl)]
                    if len(nums) < 2:
                        continue
                    row_x0 = nums[0] * xfactor
                    for offset_idx, y_raw in enumerate(nums[1:]):
                        x_vals.append(row_x0 + offset_idx * deltax)
                        y_vals.append(y_raw * yfactor)

            if not x_vals:
                continue

            wl_arr = np.asarray(x_vals, dtype=np.float64)
            if "MICROMETER" in xunits:
                wl_arr *= 1000.0
            elif "1/CM" in xunits and np.all(wl_arr > 0):
                wl_arr = 1e7 / wl_arr
            y_arr = np.asarray(y_vals, dtype=np.float64)

            raw_title = ldr.get("TITLE") or (
                base_name if len(blocks) == 1 else f"{base_name}_{idx}"
            )
            if raw_title in title_counts:
                title_counts[raw_title] += 1
                title = f"{raw_title}_{title_counts[raw_title]}"
            else:
                title_counts[raw_title] = 1
                title = raw_title

            spec_meta = {
                "file_type": "JCAMP-DX",
                "origin": ldr.get("ORIGIN", ""),
                "y_unit": yunits,
            }
            spectra.append(
                Spectrum(
                    title=title,
                    wavelengths=wl_arr,
                    absorbances=y_arr,
                    metadata=spec_meta,
                    y_unit=yunits,
                )
            )

        if not spectra:
            raise ValueError(f"Failed to parse spectral data from JCAMP-DX file: {self.filepath}")

        self.header.update(spectra[0].metadata)
        return spectra

    def _parse_csv_file(self) -> list[Spectrum]:
        """
        Parses both Agilent/Varian Cary multi-column paired CSV exports (with unequal
        column lengths and trailing instrument metadata) and standard tabular CSVs.
        """
        text = _decode_text(self._data)
        rows = list(csv.reader(io.StringIO(text)))
        if len(rows) < 2:
            raise ValueError(f"CSV file is empty or malformed: {self.filepath}")

        # Detect Cary WinUV paired layout: Row 1 has repeating Wavelength headers
        trimmed_r1 = [c.strip().lower() for c in rows[1]]
        while trimmed_r1 and not trimmed_r1[-1]:
            trimmed_r1.pop()

        is_cary_paired = (
            len(rows) >= 3
            and len(trimmed_r1) >= 2
            and len(trimmed_r1) % 2 == 0
            and all("wavelength" in trimmed_r1[i] for i in range(0, len(trimmed_r1), 2))
            and any(
                k in trimmed_r1[1]
                for k in ("abs", "%t", "%r", "transmittance", "reflectance", "log")
            )
        )

        if is_cary_paired:
            return self._parse_cary_paired_csv(rows)

        # Standard tabular CSV (or headerless numeric CSV)
        def _is_numeric_row(r: list[str]) -> bool:
            non_empty = [c.strip() for c in r if c.strip()]
            if len(non_empty) < 2:
                return False
            try:
                for c in non_empty:
                    float(c)
                return True
            except ValueError:
                return False

        if _is_numeric_row(rows[0]):
            header = ["Wavelength (nm)"] + [f"Spectrum_{i}" for i in range(1, len(rows[0]))]
            data_rows = rows
        else:
            header = [c.strip() for c in rows[0]]
            data_rows = rows[1:]

        if not header or len(header) < 2:
            raise ValueError(f"CSV file lacks spectrum columns: {self.filepath}")

        wl_col_vals: list[float] = []
        col_data: list[list[float]] = [[] for _ in range(len(header) - 1)]
        for row in data_rows:
            if not row or not any(c.strip() for c in row):
                continue
            try:
                wl_val = float(row[0])
            except ValueError:
                continue
            wl_col_vals.append(wl_val)
            for c_idx in range(1, len(header)):
                raw_cell = row[c_idx].strip() if c_idx < len(row) else ""
                try:
                    col_data[c_idx - 1].append(float(raw_cell) if raw_cell else np.nan)
                except ValueError:
                    col_data[c_idx - 1].append(np.nan)

        if not wl_col_vals:
            raise ValueError(f"No numeric data rows found in CSV file: {self.filepath}")

        wl_arr = np.asarray(wl_col_vals, dtype=np.float64)
        spectra: list[Spectrum] = []
        for idx, col_title in enumerate(header[1:]):
            y_arr = np.asarray(col_data[idx], dtype=np.float64)
            valid = ~np.isnan(y_arr)
            if not np.any(valid):
                continue
            spectra.append(
                Spectrum(
                    title=col_title or f"Spectrum_{idx + 1}",
                    wavelengths=wl_arr[valid],
                    absorbances=y_arr[valid],
                    metadata={"file_type": "CSV"},
                )
            )

        if not spectra:
            raise ValueError(f"No valid spectra parsed from CSV file: {self.filepath}")
        return spectra

    def _parse_cary_paired_csv(self, rows: list[list[str]]) -> list[Spectrum]:
        """Parses Agilent Cary WinUV multi-column paired CSV files."""
        row0 = rows[0]
        row1 = list(rows[1])
        while row1 and not row1[-1].strip():
            row1.pop()
        n_pairs = len(row1) // 2

        pair_titles: list[str] = []
        pair_y_units: list[str] = []
        pair_x: list[list[float]] = [[] for _ in range(n_pairs)]
        pair_y: list[list[float]] = [[] for _ in range(n_pairs)]

        for p_idx in range(n_pairs):
            raw_title = row0[2 * p_idx].strip() if 2 * p_idx < len(row0) else ""
            pair_titles.append(raw_title or f"Spectrum_{p_idx + 1}")
            y_hdr = row1[2 * p_idx + 1].strip() if 2 * p_idx + 1 < len(row1) else "Abs"
            pair_y_units.append(y_hdr)

        footer_lines: list[str] = []
        in_footer = False
        for row in rows[2:]:
            if not row or not any(c.strip() for c in row):
                if any(pair_x):
                    in_footer = True
                continue
            if in_footer:
                footer_lines.append(" ".join(c.strip() for c in row if c.strip()))
                continue

            row_has_numeric = False
            for p_idx in range(n_pairs):
                c_x = 2 * p_idx
                c_y = c_x + 1
                if c_y >= len(row):
                    continue
                sx, sy = row[c_x].strip(), row[c_y].strip()
                if not sx or not sy:
                    continue
                try:
                    vx, vy = float(sx), float(sy)
                    pair_x[p_idx].append(vx)
                    pair_y[p_idx].append(vy)
                    row_has_numeric = True
                except ValueError:
                    continue

            if not row_has_numeric:
                in_footer = True
                footer_lines.append(" ".join(c.strip() for c in row if c.strip()))

        footer_bytes = "\n".join(footer_lines).encode("ascii", errors="ignore")
        footer_meta = self._extract_cary_text_metadata(footer_bytes) if footer_lines else {}
        footer_meta["file_type"] = "Cary_CSV"
        self.header.update(footer_meta)

        spectra: list[Spectrum] = []
        title_counts: dict[str, int] = {}
        for p_idx in range(n_pairs):
            if not pair_x[p_idx]:
                continue
            raw_t = pair_titles[p_idx]
            if raw_t in title_counts:
                title_counts[raw_t] += 1
                title = f"{raw_t}_{title_counts[raw_t]}"
            else:
                title_counts[raw_t] = 1
                title = raw_t

            spec_meta = dict(footer_meta)
            spec_meta["y_unit"] = pair_y_units[p_idx]
            spectra.append(
                Spectrum(
                    title=title,
                    wavelengths=pair_x[p_idx],
                    absorbances=pair_y[p_idx],
                    metadata=spec_meta,
                    y_unit=pair_y_units[p_idx],
                )
            )

        if not spectra:
            raise ValueError(f"No spectral data found in Cary CSV file: {self.filepath}")
        return spectra

    @property
    def sample_spectra(self) -> list[Spectrum]:
        """Returns spectra not classified as baseline/background/blank."""
        return [s for s in self.spectra if not is_background_spectrum(s)]

    @property
    def background_spectra(self) -> list[Spectrum]:
        """Returns spectra classified as baseline/background/blank."""
        return [s for s in self.spectra if is_background_spectrum(s)]

    def subtract_baseline(self, blank: Spectrum | int | str | None = None) -> list[Spectrum]:
        """
        Subtracts a blank/baseline spectrum from every sample spectrum.
        If ``blank`` is None, uses the first spectrum in ``self.background_spectra``.
        If ``blank`` is an int or str, resolves it via ``self[blank]``.
        """
        if blank is None:
            bgs = self.background_spectra
            if not bgs:
                raise ValueError("No background/baseline spectrum found to subtract.")
            blank = bgs[0]
        elif isinstance(blank, (int, str)):
            blank = self[blank]
        return [s.subtract(blank) for s in self.sample_spectra]

    def crop(self, min_nm: float | None = None, max_nm: float | None = None) -> list[Spectrum]:
        """Crops every spectrum in this file to ``[min_nm, max_nm]`` nm."""
        return [s.crop(min_nm=min_nm, max_nm=max_nm) for s in self.spectra]

    def to_dataframe(
        self,
        align: str = "auto",
        step: float | None = None,
        decimals: int = 2,
    ) -> pd.DataFrame:
        """
        Combines all spectra in the file into a single pandas DataFrame aligned by wavelength.
        """
        return spectra_to_dataframe(self.spectra, align=align, step=step, decimals=decimals)

    def to_csv(
        self,
        filepath: str | os.PathLike[str],
        index: bool = False,
        align: str = "auto",
    ) -> None:
        """Exports all spectra to a single combined CSV file."""
        df = self.to_dataframe(align=align)
        df.to_csv(os.fspath(filepath), index=index)

    def to_jcamp(self, filepath: str | os.PathLike[str] | None = None) -> str:
        """
        Exports all spectra in the file as a multi-block JCAMP-DX string and optionally
        writes it to ``filepath``.
        """
        blocks = [s.to_jcamp() for s in self.spectra]
        text = "\n".join(blocks)
        if filepath is not None:
            Path(os.fspath(filepath)).write_text(text, encoding="utf-8")
        return text

    def plot(
        self,
        show: bool = True,
        save_path: str | os.PathLike[str] | None = None,
        title: str | None = None,
        ax: Any | None = None,
    ):
        """
        Plots all spectra in the file using matplotlib.
        """
        import matplotlib.pyplot as plt

        style_path = get_style_path("regular")
        ctx = plt.style.context(str(style_path)) if style_path.exists() else None

        def _render():
            created_fig = False
            fig = None
            target_ax = ax
            if target_ax is None:
                fig, target_ax = plt.subplots(figsize=(10, 6))
                created_fig = True

            for s in self.spectra:
                target_ax.plot(s.wavelengths, s.absorbances, label=s.title)

            y_labels = {s.y_label for s in self.spectra}
            y_label = next(iter(y_labels)) if len(y_labels) == 1 else "Intensity"

            target_ax.axhline(0, color="0.75", linewidth=0.75, linestyle="-")
            target_ax.set_xlabel("Wavelength (nm)", fontweight="bold")
            target_ax.set_ylabel(y_label, fontweight="bold")
            plot_title = title or f"{self.file_type} Spectra - {self.header['filename']}"
            target_ax.set_title(plot_title, fontweight="bold")
            target_ax.legend()

            if created_fig and fig is not None:
                fig.subplots_adjust(top=0.93, bottom=0.150, left=0.1, right=0.96)

            if save_path is not None:
                target_fig = fig if fig is not None else target_ax.figure
                target_fig.savefig(os.fspath(save_path), dpi=300, bbox_inches="tight")

            if show and created_fig:
                plt.show()
            elif created_fig and fig is not None and save_path is not None:
                plt.close(fig)

            return target_ax

        if ctx is not None:
            with ctx:
                return _render()
        return _render()

    def __len__(self) -> int:
        return len(self.spectra)

    def __iter__(self):
        return iter(self.spectra)

    def __getitem__(self, item: int | str) -> Spectrum:
        if isinstance(item, int):
            return self.spectra[item]
        if isinstance(item, str):
            for s in self.spectra:
                if s.title.lower() == item.lower():
                    return s
            raise KeyError(f"No spectrum found with title '{item}'")
        raise TypeError(f"Invalid index type: {type(item)}")

    def __repr__(self) -> str:
        return (
            f"<CaryFile '{self.header['filename']}' ({self.file_type}) | "
            f"{len(self.spectra)} spectra>"
        )


def parse_uv(filepath: str | os.PathLike[str]) -> CaryFile:
    """
    Main function to parse a supported spectrometer file
    (.DSW, .BSW, .SPC, .JWS, .SP, .JDX/.DX, or Cary .CSV).
    """
    return CaryFile(filepath)


read_uv = parse_uv
read_cary = parse_uv
