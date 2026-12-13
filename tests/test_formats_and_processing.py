"""
Tests for new spectrometer formats (Shimadzu OLE2, Galactic SPC, JASCO JWS,
PerkinElmer SP, JCAMP-DX, Cary CSV), wavelength alignment, and Spectrum processing.
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pytest

from parseuv import (
    CaryFile,
    Spectrum,
    is_background_spectrum,
    parse_uv,
    spectra_to_dataframe,
)

# ---------------------------------------------------------------------------
# Helpers for synthetic binary formats
# ---------------------------------------------------------------------------


def _build_ole2_file(streams: list[tuple[str, bytes]]) -> bytes:
    """
    Build a minimal valid Microsoft OLE2 Compound File containing regular-sector streams
    (each stream is padded to at least 4096 bytes on disk if needed, while storing exact
    stream size when >= 4096 bytes).
    """
    sector_size = 512
    fat = [0xFFFFFFFF] * 128
    fat[0] = 0xFFFFFFFD  # FATSECT
    fat[1] = 0xFFFFFFFE  # Directory end-of-chain

    stream_blobs: list[bytes] = []
    dir_entries_meta: list[tuple[str, int, int]] = []
    next_sec = 2

    for name, payload in streams:
        n_secs = max(1, (len(payload) + sector_size - 1) // sector_size)
        start_sec = next_sec
        for k in range(n_secs - 1):
            fat[next_sec + k] = next_sec + k + 1
        fat[next_sec + n_secs - 1] = 0xFFFFFFFE
        next_sec += n_secs

        padded = payload.ljust(n_secs * sector_size, b"\x00")
        stream_blobs.append(padded)
        dir_entries_meta.append((name, start_sec, len(payload)))

    # Build 512-byte OLE2 header
    hdr = bytearray(sector_size)
    hdr[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHHHH", hdr, 0x18, 0x003E, 0x0003, 0xFFFE, 9, 6, 0)
    struct.pack_into("<IIIIIIII", hdr, 0x2C, 1, 1, 0, 4096, 0xFFFFFFFE, 0, 0xFFFFFFFE, 0)
    struct.pack_into("<I", hdr, 0x4C, 0)
    for i in range(1, 109):
        struct.pack_into("<I", hdr, 0x4C + i * 4, 0xFFFFFFFF)

    fat_bytes = struct.pack("<128I", *fat)

    # Directory sector (up to 4 entries of 128 bytes each)
    dir_sec = bytearray(sector_size)

    def _write_dir_entry(
        idx: int,
        name: str,
        obj_type: int,
        left_sid: int,
        right_sid: int,
        child_sid: int,
        start_sec: int,
        size: int,
    ) -> None:
        off = idx * 128
        name_u16 = (name + "\x00").encode("utf-16-le")
        dir_sec[off : off + len(name_u16)] = name_u16
        struct.pack_into("<HBB", dir_sec, off + 0x40, len(name_u16), obj_type, 1)
        struct.pack_into("<III", dir_sec, off + 0x44, left_sid, right_sid, child_sid)
        struct.pack_into("<II", dir_sec, off + 0x74, start_sec, size)

    _write_dir_entry(0, "Root Entry", 5, 0xFFFFFFFF, 0xFFFFFFFF, 1, 0xFFFFFFFE, 0)
    for idx, (name, start_sec, size) in enumerate(dir_entries_meta, start=1):
        right = idx + 1 if idx < len(dir_entries_meta) else 0xFFFFFFFF
        _write_dir_entry(idx, name, 2, 0xFFFFFFFF, right, 0xFFFFFFFF, start_sec, size)

    return bytes(hdr) + fat_bytes + bytes(dir_sec) + b"".join(stream_blobs)


def _make_galactic_spc(
    *,
    fversn: int = 0x4B,
    ftflgs: int = 0,
    fexp: int = -128,
    fytype: int = 2,
    subfiles: list[tuple[np.ndarray, np.ndarray | None, int]] | None = None,
    first_x: float = 200.0,
    last_x: float = 800.0,
    n_pts: int = 101,
) -> bytes:
    """Build a Galactic GRAMS .SPC binary blob."""
    if fversn == 0x4D:
        hdr = bytearray(256)
        hdr[0] = ftflgs
        hdr[1] = 0x4D
        struct.pack_into("<b", hdr, 2, fexp)
        struct.pack_into("<fff", hdr, 4, float(n_pts), float(first_x), float(last_x))
        hdr[17] = fytype
        y_arr = subfiles[0][0]
        if fexp == -128:
            y_bytes = y_arr.astype("<f4").tobytes()
        else:
            scaled = np.round(y_arr / (2.0 ** (fexp - 32))).astype("<i4")
            y_bytes = scaled.tobytes()
        return bytes(hdr) + y_bytes

    endian = ">" if fversn == 0x4C else "<"
    hdr = bytearray(512)
    hdr[0] = ftflgs
    hdr[1] = fversn
    struct.pack_into(f"{endian}b", hdr, 3, fexp)
    subfiles = subfiles or [(np.linspace(0.1, 1.0, n_pts), None, fexp)]
    struct.pack_into(
        f"{endian}iddi",
        hdr,
        4,
        n_pts,
        float(first_x),
        float(last_x),
        len(subfiles),
    )
    hdr[29] = fytype

    body = bytearray()
    for y_arr, x_arr, subexp in subfiles:
        subhdr = bytearray(32)
        struct.pack_into(f"{endian}b", subhdr, 1, subexp)
        struct.pack_into(f"{endian}I", subhdr, 16, len(y_arr))
        body.extend(subhdr)
        if x_arr is not None:
            body.extend(x_arr.astype(f"{endian}f4").tobytes())
        eff_exp = fexp if (not (ftflgs & 0x04) or (fexp == -128 and subexp == 0)) else subexp
        if eff_exp == -128:
            body.extend(y_arr.astype(f"{endian}f4").tobytes())
        elif ftflgs & 0x01:
            scaled = np.round(y_arr / (2.0 ** (eff_exp - 16))).astype(f"{endian}i2")
            body.extend(scaled.tobytes())
        else:
            scaled = np.round(y_arr / (2.0 ** (eff_exp - 32))).astype(f"{endian}i4")
            body.extend(scaled.tobytes())

    return bytes(hdr) + bytes(body)


def _make_perkinelmer_pepe(x0: float, x_delta: float, y_vals: np.ndarray) -> bytes:
    """Build a synthetic PerkinElmer PEPE binary .SP file (DSet2DC1DIBlock 120)."""
    hdr = b"PEPE" + b"\x00" * 40
    y_raw = y_vals.astype("<f8").tobytes()
    inner = bytearray()
    inner += struct.pack("<hi", 29839, 8) + struct.pack("<d", x0)
    inner += struct.pack("<hi", 29838, 8) + struct.pack("<d", x_delta)
    inner += struct.pack("<hi", 29835, 4) + struct.pack("<I", len(y_vals))
    inner += struct.pack("<hi", 29828, 4 + len(y_raw)) + struct.pack("<I", len(y_raw)) + y_raw
    outer = struct.pack("<hi", 120, len(inner)) + bytes(inner)
    return hdr + outer


# ---------------------------------------------------------------------------
# Shimadzu OLE2 Real Example Tests
# ---------------------------------------------------------------------------


class TestShimadzuRealFile:
    def test_shimadzu_demo_spc(self):
        demo_path = Path(__file__).resolve().parent.parent / "examples" / "ShimadzuDemo.spc"
        assert demo_path.exists()
        cf = parse_uv(demo_path)
        assert cf.file_type == "SPC"
        assert len(cf) == 1
        s = cf[0]
        assert s.title == "Rek2N-NMe2_164608"
        assert s.num_points == 611
        assert s.start_wavelength == pytest.approx(800.0)
        assert s.end_wavelength == pytest.approx(190.0)
        assert s.y_label == "Absorbance"
        assert cf.header["date_time"] == "2020-08-18 16:48:07"
        assert cf.header["instrument_type"] == "UV-2400PC Series"
        assert cf.header["measuring_mode"] == "Absorbance"


# ---------------------------------------------------------------------------
# Galactic GRAMS .SPC Tests
# ---------------------------------------------------------------------------


class TestGalacticSPC:
    def test_galactic_float32_and_transmittance(self, tmp_path):
        y = np.linspace(95.0, 25.0, 51)
        blob = _make_galactic_spc(fexp=-128, fytype=1, subfiles=[(y, None, -128)], n_pts=51)
        p = tmp_path / "float_t.spc"
        p.write_bytes(blob)
        cf = parse_uv(p)
        assert cf.file_type == "SPC"
        assert cf[0].y_label == "Transmittance (%T)"
        np.testing.assert_allclose(cf[0].absorbances, y, rtol=1e-5)

    def test_galactic_fixed_point_32bit(self, tmp_path):
        y = np.linspace(0.0, 2.0, 61)
        blob = _make_galactic_spc(fexp=16, fytype=2, subfiles=[(y, None, 16)], n_pts=61)
        p = tmp_path / "fixed32.spc"
        p.write_bytes(blob)
        cf = parse_uv(p)
        np.testing.assert_allclose(cf[0].absorbances, y, atol=1e-4)

    def test_galactic_16bit_tsprec(self, tmp_path):
        y = np.linspace(0.1, 1.5, 41)
        blob = _make_galactic_spc(ftflgs=0x01, fexp=4, fytype=2, subfiles=[(y, None, 4)], n_pts=41)
        p = tmp_path / "fixed16.spc"
        p.write_bytes(blob)
        cf = parse_uv(p)
        np.testing.assert_allclose(cf[0].absorbances, y, atol=1e-3)

    def test_galactic_multi_subfile_tmulti(self, tmp_path):
        y1 = np.linspace(0.1, 0.8, 31)
        y2 = np.linspace(0.2, 1.4, 31)
        blob = _make_galactic_spc(
            ftflgs=0x04,
            fexp=-128,
            subfiles=[(y1, None, -128), (y2, None, -128)],
            n_pts=31,
        )
        p = tmp_path / "multi.spc"
        p.write_bytes(blob)
        cf = parse_uv(p)
        assert len(cf) == 2
        np.testing.assert_allclose(cf[0].absorbances, y1, rtol=1e-5)
        np.testing.assert_allclose(cf[1].absorbances, y2, rtol=1e-5)

    def test_galactic_old_0x4d(self, tmp_path):
        y = np.linspace(0.2, 1.2, 25)
        blob = _make_galactic_spc(fversn=0x4D, fexp=-128, subfiles=[(y, None, -128)], n_pts=25)
        p = tmp_path / "old.spc"
        p.write_bytes(blob)
        cf = parse_uv(p)
        assert len(cf) == 1
        np.testing.assert_allclose(cf[0].absorbances, y, rtol=1e-5)


# ---------------------------------------------------------------------------
# JASCO .JWS, PerkinElmer .SP, JCAMP-DX, Cary CSV Tests
# ---------------------------------------------------------------------------


class TestAdditionalFormats:
    def test_jasco_jws_ole2(self, tmp_path):
        n_pts = 1024  # 4096 bytes so regular FAT sector is used cleanly
        y = np.sin(np.linspace(0, 3.14, n_pts)).astype("<f4")
        data_info = bytearray(4096)
        struct.pack_into("<ddd", data_info, 0x18, 800.0, 200.0, -600.0 / (n_pts - 1))
        ole_bytes = _build_ole2_file([("DataInfo", bytes(data_info)), ("Y-Data", y.tobytes())])
        p = tmp_path / "sample.jws"
        p.write_bytes(ole_bytes)

        cf = parse_uv(p)
        assert cf.file_type == "JWS"
        assert cf[0].num_points == n_pts
        assert cf[0].start_wavelength == pytest.approx(800.0)
        assert cf[0].end_wavelength == pytest.approx(200.0)
        np.testing.assert_allclose(cf[0].absorbances, y, rtol=1e-5)

    def test_perkinelmer_pepe_sp(self, tmp_path):
        y = np.linspace(0.05, 1.25, 51)
        blob = _make_perkinelmer_pepe(200.0, 10.0, y)
        p = tmp_path / "lambda.sp"
        p.write_bytes(blob)
        cf = parse_uv(p)
        assert cf.file_type == "SP"
        assert cf[0].start_wavelength == pytest.approx(200.0)
        assert cf[0].end_wavelength == pytest.approx(700.0)
        np.testing.assert_allclose(cf[0].absorbances, y)

    def test_perkinelmer_ascii_sp(self, tmp_path):
        content = "PE UV WinLab\n%T\n#DATA\n200.0 90.5\n210.0 85.0\n220.0 70.2\n"
        p = tmp_path / "ascii.sp"
        p.write_text(content, encoding="utf-8")
        cf = parse_uv(p)
        assert cf.file_type == "SP"
        assert cf[0].y_label == "Transmittance (%T)"
        assert cf[0].num_points == 3

    def test_jcamp_roundtrip_and_xydata(self, tmp_path):
        s1 = Spectrum("Sample 1", [200.0, 250.0, 300.0], [0.1, 0.8, 0.2])
        s2 = Spectrum(
            "Sample 2", [200.0, 250.0, 300.0], [0.2, 1.2, 0.3], y_unit="Transmittance (%T)"
        )
        jdx_path = tmp_path / "multi.jdx"
        jdx_path.write_text(s1.to_jcamp() + "\n" + s2.to_jcamp(), encoding="utf-8")

        cf = parse_uv(jdx_path)
        assert cf.file_type == "JDX"
        assert len(cf) == 2
        assert cf[0].title == "Sample 1"
        assert cf[1].y_label == "Transmittance (%T)"
        np.testing.assert_allclose(cf[0].absorbances, s1.absorbances)

        # XYDATA=(X++(Y..Y)) format with $$ comments and XFACTOR/YFACTOR
        xydata_jdx = tmp_path / "xydata.dx"
        xydata_jdx.write_text(
            "##TITLE=Compact Spectrum\n"
            "##JCAMP-DX=5.00\n"
            "##XUNITS=NANOMETERS\n"
            "##YUNITS=ABSORBANCE\n"
            "##FIRSTX=300\n"
            "##LASTX=306\n"
            "##NPOINTS=4\n"
            "##XFACTOR=1.0\n"
            "##YFACTOR=0.01\n"
            "##XYDATA=(X++(Y..Y)) $$ comment\n"
            "300 10 20 30 40\n"
            "##END=\n",
            encoding="utf-8",
        )
        cf2 = parse_uv(xydata_jdx)
        assert cf2[0].num_points == 4
        np.testing.assert_allclose(cf2[0].wavelengths, [300.0, 302.0, 304.0, 306.0])
        np.testing.assert_allclose(cf2[0].absorbances, [0.1, 0.2, 0.3, 0.4])

    def test_cary_paired_csv_unequal_lengths_and_metadata(self, tmp_path):
        csv_text = (
            "Sample A,,Blank,,\n"
            "Wavelength (nm),Abs,Wavelength (nm),%T,\n"
            "800.0,0.01,800.0,99.5\n"
            "799.0,0.05,799.0,99.4\n"
            "798.0,0.12,,\n"
            "\n"
            "Collection Time: 13/12/2026 10:00:00\n"
            "Instrument: Cary 50\n"
            "Scan Rate (nm/min): 600.0\n"
            "SBW (nm): 1.5\n"
        )
        p = tmp_path / "cary_export.csv"
        p.write_text(csv_text, encoding="utf-8")

        cf = parse_uv(p)
        assert cf.file_type == "CSV"
        assert len(cf) == 2
        assert cf[0].title == "Sample A"
        assert cf[0].num_points == 3
        assert cf[0].y_label == "Absorbance"
        assert cf[1].title == "Blank"
        assert cf[1].num_points == 2
        assert cf[1].y_label == "Transmittance (%T)"
        assert cf.header["instrument"] == "Cary 50"
        assert cf.header["scan_rate"] == "600.00 nm/min"
        assert is_background_spectrum(cf[1])

    def test_tabular_csv_roundtrip(self, tmp_path):
        s1 = Spectrum("TraceA", [400.0, 450.0, 500.0], [0.1, 0.5, 0.2])
        s2 = Spectrum("TraceB", [400.0, 450.0, 500.0], [0.2, 0.7, 0.3])
        df = spectra_to_dataframe([s1, s2])
        csv_p = tmp_path / "roundtrip.csv"
        df.to_csv(csv_p, index=False)

        cf = parse_uv(csv_p)
        assert len(cf) == 2
        np.testing.assert_allclose(cf["TraceA"].absorbances, s1.absorbances)
        np.testing.assert_allclose(cf["TraceB"].absorbances, s2.absorbances)


# ---------------------------------------------------------------------------
# Wavelength Alignment & Spectral Processing Tests
# ---------------------------------------------------------------------------


class TestAlignmentAndProcessing:
    def test_encoder_jitter_alignment_modes(self):
        wl1 = np.array([800.002, 799.004, 797.998, 797.001])
        wl2 = np.array([799.996, 798.997, 798.005, 796.995])
        s1 = Spectrum("Scan1", wl1, [0.1, 0.2, 0.3, 0.4])
        s2 = Spectrum("Scan2", wl2, [0.2, 0.4, 0.6, 0.8])

        df_auto = spectra_to_dataframe([s1, s2], align="auto")
        assert df_auto.shape == (4, 3)
        assert not df_auto.isna().any().any()

        df_exact = spectra_to_dataframe([s1, s2], align="exact")
        assert df_exact.shape == (8, 3)
        assert df_exact.isna().any().any()

        df_round = spectra_to_dataframe([s1, s2], align="round", decimals=1)
        assert df_round.shape == (4, 3)
        assert not df_round.isna().any().any()

        df_interp = spectra_to_dataframe([s1, s2], align="interpolate", step=1.0)
        assert df_interp.shape == (4, 3)
        assert not df_interp.isna().any().any()

    def test_spectrum_processing_pipeline(self):
        wl = np.linspace(200.0, 800.0, 601)
        peak = 0.8 * np.exp(-0.5 * ((wl - 350.0) / 15.0) ** 2) + 0.4 * np.exp(
            -0.5 * ((wl - 520.0) / 20.0) ** 2
        )
        baseline = 0.05 + 0.0 * wl
        sample = Spectrum("Chromophore", wl, peak + baseline)
        blank = Spectrum("Solvent Blank", wl + 0.1, baseline)

        assert is_background_spectrum(blank)
        assert is_background_spectrum("Buffer")
        assert is_background_spectrum("100%T")
        assert not is_background_spectrum(sample)

        corrected = (sample - blank).zero_at(700.0, 780.0).crop(250.0, 650.0)
        assert corrected.start_wavelength == pytest.approx(250.0)
        assert corrected.end_wavelength == pytest.approx(650.0)
        assert corrected.zero_at(640.0).absorbances[-1] == pytest.approx(0.0, abs=1e-6)

        norm_max = corrected.normalize(mode="max")
        assert np.max(norm_max.absorbances) == pytest.approx(1.0)

        norm_minmax = corrected.normalize(mode="minmax")
        assert np.min(norm_minmax.absorbances) == pytest.approx(0.0)
        assert np.max(norm_minmax.absorbances) == pytest.approx(1.0)

        norm_area = corrected.normalize(mode="area")
        trapz_fn = getattr(np, "trapezoid", getattr(np, "trapz", None))
        assert trapz_fn(np.abs(norm_area.absorbances), norm_area.wavelengths) == pytest.approx(1.0)

        norm_at = corrected.normalize(at_nm=350.0)
        assert norm_at.interpolate([350.0]).absorbances[0] == pytest.approx(1.0)

        peaks_df = corrected.peaks(prominence=0.05, min_distance_nm=20.0)
        assert list(peaks_df["Wavelength (nm)"]) == pytest.approx([350.0, 520.0], abs=1.0)

    def test_transmittance_absorbance_conversion(self):
        s_abs = Spectrum("Abs", [400.0, 500.0], [0.0, 1.0])
        s_trans = s_abs.to_transmittance()
        assert s_trans.y_label == "Transmittance (%T)"
        np.testing.assert_allclose(s_trans.absorbances, [100.0, 10.0])

        s_back = s_trans.to_absorbance()
        assert s_back.y_label == "Absorbance"
        np.testing.assert_allclose(s_back.absorbances, [0.0, 1.0], atol=1e-6)

    def test_caryfile_subtract_baseline_and_iter(self, tmp_path):
        csv_text = (
            "Sample1,,Blank,,\n"
            "Wavelength (nm),Abs,Wavelength (nm),Abs,\n"
            "400.0,0.55,400.0,0.05\n"
            "500.0,0.85,500.0,0.05\n"
        )
        p = tmp_path / "pair.csv"
        p.write_text(csv_text, encoding="utf-8")
        cf = CaryFile(p)
        assert len(list(cf)) == 2
        assert len(cf.sample_spectra) == 1
        assert len(cf.background_spectra) == 1
        sub = cf.subtract_baseline()
        np.testing.assert_allclose(sub[0].absorbances, [0.5, 0.8])

        sub_idx = cf.subtract_baseline(1)
        np.testing.assert_allclose(sub_idx[0].absorbances, [0.5, 0.8])


# ---------------------------------------------------------------------------
# Regression tests for deep bug check fixes
# ---------------------------------------------------------------------------


class TestRegressionFixes:
    def test_is_background_spectrum_underscores_and_digits(self):
        for title in ("Baseline_2", "Blank_1", "PBS_Buffer", "Solvent_MeCN", "Ref_1", "Air2"):
            assert is_background_spectrum(title), f"Expected background: {title}"
        for title in ("preference", "repair", "chair", "BufferinSample"):
            assert not is_background_spectrum(title), f"Did not expect background: {title}"

    def test_spectra_to_dataframe_hires_opposite_sweep_and_non_overlapping(self):
        # 0.05 nm high-resolution endpoints must not collapse when snapping
        s_hi = Spectrum("HiRes", [500.05, 500.10, 500.15], [0.1, 0.2, 0.3])
        s_hi2 = Spectrum("HiRes2", [500.051, 500.101, 500.151], [0.2, 0.3, 0.4])
        df_hi = spectra_to_dataframe([s_hi, s_hi2], align="auto")
        np.testing.assert_allclose(df_hi["Wavelength (nm)"], [500.05, 500.10, 500.15], atol=1e-4)

        # Opposite sweep directions align without NaNs
        s_dec = Spectrum("Dec", [800.0, 500.0, 200.0], [0.1, 0.5, 0.2])
        s_inc = Spectrum("Inc", [200.0, 500.0, 800.0], [0.3, 0.7, 0.4])
        df_opp = spectra_to_dataframe([s_dec, s_inc], align="auto")
        assert not df_opp.isna().any().any()
        np.testing.assert_allclose(df_opp["Inc"], [0.4, 0.7, 0.3])

        # Non-overlapping ranges produce NaN instead of fabricated flat plateaus
        s_uv = Spectrum("UV", [200.0, 300.0, 400.0], [0.1, 0.5, 0.2])
        s_vis = Spectrum("Vis", [500.0, 600.0, 700.0], [0.2, 0.6, 0.3])
        df_interp = spectra_to_dataframe([s_uv, s_vis], align="interpolate", step=100.0)
        assert np.isnan(df_interp.loc[df_interp["Wavelength (nm)"] == 700.0, "UV"].iloc[0])
        assert np.isnan(df_interp.loc[df_interp["Wavelength (nm)"] == 200.0, "Vis"].iloc[0])

    def test_jcamp_leading_decimal_bom_wavenumber_link_and_nir_precision(self, tmp_path):
        # Leading decimal, BOM, X_UNITS=1/CM, LINK compound header
        jdx = tmp_path / "link_ir.jdx"
        jdx.write_text(
            "\ufeff##TITLE=Compound Link Container\n"
            "##JCAMP-DX=5.00\n"
            "##DATA TYPE=LINK\n"
            "##BLOCKS=1\n"
            "##TITLE=Child Spectrum\n"
            "##X_UNITS=1/CM\n"
            "##YUNITS=ABSORBANCE\n"
            "##FIRSTX=20000\n"
            "##LASTX=10000\n"
            "##NPOINTS=3\n"
            "##DELTAX=-5000\n"
            "##XYDATA=(X++(Y..Y))\n"
            "20000 .123 -.002 .456\n"
            "##END=\n"
            "##END=\n",
            encoding="utf-8",
        )
        cf = parse_uv(jdx)
        assert len(cf) == 1
        assert cf[0].title == "Child Spectrum"
        np.testing.assert_allclose(cf[0].wavelengths, [500.0, 1000.0 / 1.5, 1000.0])
        np.testing.assert_allclose(cf[0].absorbances, [0.123, -0.002, 0.456])

        # NIR precision above 1000 nm round-trip
        s_nir = Spectrum("NIR", [1000.025, 1000.050, 1000.075], [0.1, 0.2, 0.3])
        nir_path = tmp_path / "nir.jdx"
        s_nir.to_jcamp(nir_path)
        cf_nir = parse_uv(nir_path)
        np.testing.assert_allclose(cf_nir[0].wavelengths, [1000.025, 1000.050, 1000.075], atol=1e-6)

    def test_single_cary_csv_trailing_commas_and_headerless_csv(self, tmp_path):
        cary_single = tmp_path / "single_cary.csv"
        cary_single.write_text(
            "Sample 1,\nWavelength (nm),%T,\n800.0,99.5,\n799.0,98.2,\n\nScan Rate (nm/min) ...\n",
            encoding="utf-8",
        )
        cf1 = parse_uv(cary_single)
        assert len(cf1) == 1
        assert cf1[0].title == "Sample 1"
        assert cf1[0].y_label == "Transmittance (%T)"

        headerless = tmp_path / "headerless.csv"
        headerless.write_text("400.0,0.25\n500.0,0.75\n", encoding="utf-8")
        cf2 = parse_uv(headerless)
        assert cf2[0].num_points == 2
        np.testing.assert_allclose(cf2[0].absorbances, [0.25, 0.75])

    def test_jasco_jws_positive_step_on_decreasing_scan(self, tmp_path):
        n_pts = 1024
        y = np.linspace(0.1, 0.9, n_pts).astype("<f4")
        data_info = bytearray(4096)
        # Positive step (+600/(n_pts-1)) even though xf=800 > xl=200
        struct.pack_into("<ddd", data_info, 0x18, 800.0, 200.0, 600.0 / (n_pts - 1))
        ole_bytes = _build_ole2_file([("DataInfo", bytes(data_info)), ("Y-Data", y.tobytes())])
        p = tmp_path / "pos_step.jws"
        p.write_bytes(ole_bytes)

        cf = parse_uv(p)
        assert cf[0].start_wavelength == pytest.approx(800.0)
        assert cf[0].end_wavelength == pytest.approx(200.0)
        assert cf[0].metadata["step_size"] < 0

    def test_perkinelmer_pepe_negative_tags(self, tmp_path):
        y = np.array([0.1, 0.4, 0.8, 0.3], dtype=np.float64)
        y_raw = y.astype("<f8").tobytes()
        payload = bytearray()
        payload += struct.pack("<h", -29839) + struct.pack("<d", 300.0)
        payload += struct.pack("<h", -29838) + struct.pack("<d", 50.0)
        payload += struct.pack("<h", -29835) + struct.pack("<I", len(y))
        payload += struct.pack("<hH", -29841, 2) + b"%T"
        payload += struct.pack("<hI", -29828, len(y_raw)) + y_raw
        blob = b"PEPE" + b"\x00" * 40 + struct.pack("<hi", 120, len(payload)) + bytes(payload)

        p = tmp_path / "spload_neg.sp"
        p.write_bytes(blob)
        cf = parse_uv(p)
        assert cf.file_type == "SP"
        assert cf[0].y_label == "Transmittance (%T)"
        np.testing.assert_allclose(cf[0].wavelengths, [300.0, 350.0, 400.0, 450.0])
        np.testing.assert_allclose(cf[0].absorbances, y)

    def test_spectrum_validation_and_bounds_errors(self):
        with pytest.raises(ValueError, match="1D arrays"):
            Spectrum("2D", [[400.0, 500.0]], [[0.1, 0.2]])

        s_abs = Spectrum("Sample", [400.0, 500.0], [0.2, 0.6], y_unit="Absorbance")
        s_trans = Spectrum("Blank", [400.0, 500.0], [99.0, 98.0], y_unit="Transmittance (%T)")

        with pytest.raises(ValueError, match="unit"):
            s_abs.subtract(s_trans)

        with pytest.raises(ValueError, match="outside"):
            s_abs.zero_at(900.0)

        with pytest.raises(ValueError, match="outside"):
            s_abs.normalize(at_nm=150.0)
