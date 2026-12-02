"""Core 3MF Packaging & Curved `text_shape` Generator for Bambu Studio / MakerWorld.

Packages any `<Breed>_Complete_Blank.stl` and `<Breed>_Lid.stl` pair into a 100% native,
editable Bambu Studio `.3mf` project archive containing:
- Plate 1 with `<Breed>_Lid.stl` (`object id="2"`) and `<Breed>_Complete_Blank.stl` (`object id="5"`)
- Child `text_shape` Negative Part (`part id="4" subtype="negative_part"`) curved along the front base wall
- Native `<text_info .../>` metadata in `Metadata/model_settings.config` so Bambu Studio's `Ta` tool edits it live.

Performance & Compression Architecture:
- Spatial-order vertex deduplication preserves STL triangle locality so level-6 DEFLATE achieves ~62-65 MB
  (matching Bambu Studio's native `.3mf` size instead of ~140 MB).
- Shared Base Template pre-computes the 1,839,861 unique vertices and pre-compresses the 3,679,726 `<triangle>`
  lines of `Base with Screw2.stl` (66% of every breed blank) once and persists them to `.cache/`.
- Multi-core 8-thread parallel `zlib` level-6 `Z_SYNC_FLUSH` stream composition + GF(2) `crc32_combine`
  compresses cold-cache breeds in ~7.5s and cached breeds in ~0.25s without re-compressing the blank mesh.
"""
from __future__ import annotations

import argparse
import datetime
import io
import json
import math
import os
import re
import struct
import threading
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

import manifold3d as m3d
import numpy as np
import trimesh
from fontTools.ttLib import TTFont
from matplotlib.font_manager import FontProperties, findfont
from matplotlib.textpath import TextPath

# ---------------------------------------------------------------- Constants & Paths
WORKSPACE_DIR = Path(__file__).resolve().parent
MODELS_DIR = WORKSPACE_DIR / "models"
ASSETS_DIR = WORKSPACE_DIR / "assets"
CACHE_DIR = WORKSPACE_DIR / ".cache"
PET_URN_CUSTOMIZER_DIR = WORKSPACE_DIR.parent / "pet-urn-customizer"
BASE_ENGRAVER_DIR = PET_URN_CUSTOMIZER_DIR
BLANK_GEN_OUTPUT_DIR = WORKSPACE_DIR.parent / "blank-generator" / "output"
FONT_FILE = Path(r"C:\Windows\Fonts\arial.ttf")

STL_DTYPE = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])

DEFAULT_SAMPLE_TEXT = "Cleo"
DEFAULT_FONT_NAME = "Arial"
DEFAULT_FONT_SIZE_MM = 12.0
DEFAULT_THICKNESS_MM = 2.0
DEFAULT_EMBED_DEPTH_MM = 0.0
DEFAULT_BASE_RADIUS_MM = 49.679435
DEFAULT_BASE_MID_Z_MM = 6.037605
DEFAULT_BASE_HEIGHT_MM = 11.8025
DEFAULT_BASE_TRIS = 3684056
LEGACY_BASE_TRIS = 3679726
KNOWN_BASE_TRIS: tuple[int, ...] = (DEFAULT_BASE_TRIS, LEGACY_BASE_TRIS)
MAX_TEXT_CHARS = 30
MAX_FRONT_ARC_RAD = math.radians(150.0)
DEFLATE_LEVEL = 6
PARALLEL_WORKERS = min(8, max(2, os.cpu_count() or 4))

# Veterinary & Cremation Ash Capacity Standards
# 1 cubic inch of ash per pound of body weight = 36.127 mL/kg; 44.0 mL/kg adds ~20% buffer for ash bag & comfortable fit
ML_PER_KG = 44.0
ML_PER_FL_OZ = 29.5735
KG_TO_LBS = 2.20462
MIN_WEIGHT_KG = 0.5
MAX_WEIGHT_KG = 75.0
DEFAULT_WEIGHT_KG = 4.5

# Typical adult body weight (kg) and normal adult range (min_kg, max_kg) by pet breed
BREED_TYPICAL_WEIGHTS: dict[str, dict[str, Any]] = {
    # 15 Catalog Cat Breeds + aliases
    "scottish_fold": {"typical_kg": 4.5, "range_kg": (3.0, 6.0), "breed_label": "Scottish Fold"},
    "domestic_shorthair": {"typical_kg": 4.5, "range_kg": (3.6, 5.5), "breed_label": "Domestic Shorthair"},
    "shorthair": {"typical_kg": 4.5, "range_kg": (3.6, 5.5), "breed_label": "Domestic Shorthair"},
    "cat": {"typical_kg": 4.5, "range_kg": (3.6, 5.5), "breed_label": "Domestic Shorthair"},
    "longhair": {"typical_kg": 4.8, "range_kg": (3.6, 5.5), "breed_label": "Domestic Longhair"},
    "domestic_longhair": {"typical_kg": 4.8, "range_kg": (3.6, 5.5), "breed_label": "Domestic Longhair"},
    "siberian": {"typical_kg": 6.0, "range_kg": (4.0, 8.0), "breed_label": "Siberian"},
    "sphynx": {"typical_kg": 4.1, "range_kg": (2.7, 5.5), "breed_label": "Sphynx"},
    "bengal": {"typical_kg": 5.2, "range_kg": (3.6, 6.8), "breed_label": "Bengal"},
    "siamese": {"typical_kg": 3.8, "range_kg": (2.7, 4.5), "breed_label": "Siamese"},
    "norwegian": {"typical_kg": 6.2, "range_kg": (4.0, 8.0), "breed_label": "Norwegian Forest"},
    "norwegian_forest": {"typical_kg": 6.2, "range_kg": (4.0, 8.0), "breed_label": "Norwegian Forest"},
    "maine_coon": {"typical_kg": 7.5, "range_kg": (5.0, 10.0), "breed_label": "Maine Coon"},
    "persian": {"typical_kg": 4.5, "range_kg": (3.2, 5.5), "breed_label": "Persian"},
    "ragdoll": {"typical_kg": 6.8, "range_kg": (4.5, 9.1), "breed_label": "Ragdoll"},
    "british_shorthair": {"typical_kg": 5.5, "range_kg": (3.6, 7.7), "breed_label": "British Shorthair"},
    "abyssinian": {"typical_kg": 3.8, "range_kg": (2.7, 4.5), "breed_label": "Abyssinian"},
    "birman": {"typical_kg": 4.8, "range_kg": (3.5, 6.5), "breed_label": "Birman"},
    "russian_blue": {"typical_kg": 4.5, "range_kg": (3.5, 5.5), "breed_label": "Russian Blue"},
    "oriental_shorthair": {"typical_kg": 4.0, "range_kg": (3.0, 5.0), "breed_label": "Oriental Shorthair"},
    "oriental": {"typical_kg": 4.0, "range_kg": (3.0, 5.0), "breed_label": "Oriental Shorthair"},
    "devon_rex": {"typical_kg": 3.5, "range_kg": (2.5, 4.5), "breed_label": "Devon Rex"},
    "cornish_rex": {"typical_kg": 3.5, "range_kg": (2.5, 4.5), "breed_label": "Cornish Rex"},
    "burmese": {"typical_kg": 4.5, "range_kg": (3.5, 5.5), "breed_label": "Burmese"},
    "exotic_shorthair": {"typical_kg": 4.8, "range_kg": (3.6, 5.8), "breed_label": "Exotic Shorthair"},
    "american_shorthair": {"typical_kg": 5.0, "range_kg": (3.5, 6.8), "breed_label": "American Shorthair"},
    "himalayan": {"typical_kg": 4.5, "range_kg": (3.2, 5.5), "breed_label": "Himalayan"},
    "chartreux": {"typical_kg": 5.2, "range_kg": (3.5, 7.0), "breed_label": "Chartreux"},
    "savannah": {"typical_kg": 7.0, "range_kg": (5.0, 10.0), "breed_label": "Savannah"},
    "manx": {"typical_kg": 4.5, "range_kg": (3.5, 5.5), "breed_label": "Manx"},
    "tonkinese": {"typical_kg": 4.2, "range_kg": (3.0, 5.5), "breed_label": "Tonkinese"},
    "somali": {"typical_kg": 4.2, "range_kg": (3.0, 5.5), "breed_label": "Somali"},
    "turkish_angora": {"typical_kg": 4.0, "range_kg": (2.5, 5.0), "breed_label": "Turkish Angora"},
    "turkish_van": {"typical_kg": 6.0, "range_kg": (4.5, 8.0), "breed_label": "Turkish Van"},
    "bombay": {"typical_kg": 4.2, "range_kg": (3.0, 5.0), "breed_label": "Bombay"},
    "balinese": {"typical_kg": 4.0, "range_kg": (2.5, 5.0), "breed_label": "Balinese"},
    "munchkin": {"typical_kg": 3.4, "range_kg": (2.2, 4.0), "breed_label": "Munchkin"},
    # 15 Catalog Dog Breeds + secondary aliases
    "french_bulldog": {"typical_kg": 10.5, "range_kg": (7.3, 12.7), "breed_label": "French Bulldog"},
    "frenchie": {"typical_kg": 10.5, "range_kg": (7.3, 12.7), "breed_label": "French Bulldog"},
    "labrador": {"typical_kg": 32.0, "range_kg": (25.0, 36.0), "breed_label": "Labrador Retriever"},
    "labrador_retriever": {"typical_kg": 32.0, "range_kg": (25.0, 36.0), "breed_label": "Labrador Retriever"},
    "golden_retriever": {"typical_kg": 30.0, "range_kg": (25.0, 34.0), "breed_label": "Golden Retriever"},
    "german_shepherd": {"typical_kg": 34.0, "range_kg": (23.0, 41.0), "breed_label": "German Shepherd"},
    "dachshund": {"typical_kg": 9.5, "range_kg": (7.3, 14.5), "breed_label": "Dachshund"},
    "poodle": {"typical_kg": 23.0, "range_kg": (18.0, 32.0), "breed_label": "Poodle"},
    "standard_poodle": {"typical_kg": 23.0, "range_kg": (18.0, 32.0), "breed_label": "Poodle"},
    "miniature_poodle": {"typical_kg": 6.8, "range_kg": (5.0, 8.5), "breed_label": "Miniature Poodle"},
    "toy_poodle": {"typical_kg": 3.2, "range_kg": (2.5, 4.5), "breed_label": "Toy Poodle"},
    "beagle": {"typical_kg": 11.0, "range_kg": (9.0, 13.6), "breed_label": "Beagle"},
    "rottweiler": {"typical_kg": 48.0, "range_kg": (36.0, 61.0), "breed_label": "Rottweiler"},
    "german_shorthaired_pointer": {"typical_kg": 26.0, "range_kg": (20.0, 32.0), "breed_label": "German Shorthaired Pointer"},
    "bulldog": {"typical_kg": 21.5, "range_kg": (18.0, 25.0), "breed_label": "Bulldog"},
    "english_bulldog": {"typical_kg": 21.5, "range_kg": (18.0, 25.0), "breed_label": "Bulldog"},
    "cane_corso": {"typical_kg": 47.0, "range_kg": (40.0, 54.0), "breed_label": "Cane Corso"},
    "cavalier_king_charles": {"typical_kg": 7.0, "range_kg": (5.9, 8.2), "breed_label": "Cavalier King Charles"},
    "cavalier": {"typical_kg": 7.0, "range_kg": (5.9, 8.2), "breed_label": "Cavalier King Charles"},
    "yorkshire_terrier": {"typical_kg": 2.8, "range_kg": (1.8, 3.2), "breed_label": "Yorkshire Terrier"},
    "yorkie": {"typical_kg": 2.8, "range_kg": (1.8, 3.2), "breed_label": "Yorkshire Terrier"},
    "australian_shepherd": {"typical_kg": 24.0, "range_kg": (18.0, 29.5), "breed_label": "Australian Shepherd"},
    "doberman": {"typical_kg": 36.0, "range_kg": (27.0, 45.0), "breed_label": "Doberman"},
    "doberman_pinscher": {"typical_kg": 36.0, "range_kg": (27.0, 45.0), "breed_label": "Doberman"},
    "chihuahua": {"typical_kg": 2.5, "range_kg": (1.5, 3.0), "breed_label": "Chihuahua"},
    "pomeranian": {"typical_kg": 2.8, "range_kg": (1.9, 3.5), "breed_label": "Pomeranian"},
    "maltese": {"typical_kg": 3.5, "range_kg": (3.0, 4.0), "breed_label": "Maltese"},
    "papillon": {"typical_kg": 4.0, "range_kg": (3.2, 4.5), "breed_label": "Papillon"},
    "havanese": {"typical_kg": 5.0, "range_kg": (3.5, 6.5), "breed_label": "Havanese"},
    "bichon_frise": {"typical_kg": 5.5, "range_kg": (4.0, 7.0), "breed_label": "Bichon Frise"},
    "pekingese": {"typical_kg": 5.5, "range_kg": (3.5, 6.5), "breed_label": "Pekingese"},
    "italian_greyhound": {"typical_kg": 4.5, "range_kg": (3.5, 5.5), "breed_label": "Italian Greyhound"},
    "jack_russell": {"typical_kg": 6.5, "range_kg": (5.0, 8.0), "breed_label": "Jack Russell Terrier"},
    "miniature_schnauzer": {"typical_kg": 7.0, "range_kg": (5.4, 9.1), "breed_label": "Miniature Schnauzer"},
    "schnauzer": {"typical_kg": 7.0, "range_kg": (5.4, 9.1), "breed_label": "Miniature Schnauzer"},
    "westie": {"typical_kg": 7.5, "range_kg": (6.0, 9.0), "breed_label": "West Highland Terrier"},
    "pug": {"typical_kg": 7.5, "range_kg": (6.3, 8.1), "breed_label": "Pug"},
    "shih_tzu": {"typical_kg": 6.0, "range_kg": (4.0, 7.5), "breed_label": "Shih Tzu"},
    "boston_terrier": {"typical_kg": 8.0, "range_kg": (5.5, 11.0), "breed_label": "Boston Terrier"},
    "shiba_inu": {"typical_kg": 9.5, "range_kg": (8.0, 11.0), "breed_label": "Shiba Inu"},
    "cocker_spaniel": {"typical_kg": 11.5, "range_kg": (9.0, 14.0), "breed_label": "Cocker Spaniel"},
    "corgi": {"typical_kg": 12.0, "range_kg": (10.0, 14.0), "breed_label": "Pembroke Welsh Corgi"},
    "husky": {"typical_kg": 23.0, "range_kg": (16.0, 27.0), "breed_label": "Siberian Husky"},
    "siberian_husky": {"typical_kg": 23.0, "range_kg": (16.0, 27.0), "breed_label": "Siberian Husky"},
    "boxer": {"typical_kg": 29.0, "range_kg": (25.0, 32.0), "breed_label": "Boxer"},
    "great_dane": {"typical_kg": 60.0, "range_kg": (50.0, 79.0), "breed_label": "Great Dane"},
}

DOG_BREED_SLUGS: frozenset[str] = frozenset({
    "french_bulldog", "frenchie", "labrador", "labrador_retriever", "golden_retriever",
    "german_shepherd", "dachshund", "poodle", "standard_poodle", "miniature_poodle", "toy_poodle",
    "beagle", "rottweiler", "german_shorthaired_pointer", "bulldog", "english_bulldog",
    "cane_corso", "cavalier_king_charles", "cavalier", "yorkshire_terrier", "yorkie",
    "australian_shepherd", "doberman", "doberman_pinscher", "chihuahua", "pomeranian", "maltese",
    "papillon", "havanese", "bichon_frise", "pekingese", "italian_greyhound", "jack_russell",
    "miniature_schnauzer", "schnauzer", "westie", "pug", "shih_tzu", "boston_terrier",
    "shiba_inu", "cocker_spaniel", "corgi", "husky", "siberian_husky", "boxer", "great_dane",
})

# Golden Plate 1 Coordinates (from Scottish Fold reference 3MF)
URN_PLATE_X = 168.050335
URN_PLATE_Y = 119.667607
LID_PLATE_X = 77.1783401
LID_PLATE_Y = 118.574852

TAG_URN = 1
TAG_LID = 2
TAG_TEXT = 3

_COMPRESS_POOL = ThreadPoolExecutor(max_workers=PARALLEL_WORKERS)


class Bambu3mfError(ValueError):
    """Raised for user-facing validation or geometry errors."""


# ---------------------------------------------------------------- Font Initialization
def _load_font_resources(preferred: Path) -> tuple[FontProperties, dict[int, int], float]:
    """Load Arial font properties, Unicode cmap, and TrueType H-height ratio (H_units / UPM)."""
    font_path = preferred if preferred.exists() else Path(findfont(FontProperties(family="Arial")))
    props = FontProperties(fname=str(font_path))
    with TTFont(str(font_path)) as tt:
        cmap = dict(tt["cmap"].getBestCmap() or {})
        upm = float(tt["head"].unitsPerEm)
        glyf = tt["glyf"]
        h_glyph = glyf[cmap[ord("H")]]
        h_ratio = float(h_glyph.yMax - h_glyph.yMin) / upm
    return props, cmap, h_ratio


_FONT_PROPS, _CMAP, _H_EM_RATIO = _load_font_resources(FONT_FILE)


# ---------------------------------------------------------------- GF(2) CRC32 Combine & Parallel Deflate
def _gf2_matrix_times(mat: list[int], vec: int) -> int:
    s = 0
    idx = 0
    while vec:
        if vec & 1:
            s ^= mat[idx]
        vec >>= 1
        idx += 1
    return s


def _gf2_matrix_square(mat: list[int]) -> list[int]:
    return [_gf2_matrix_times(mat, mat[n]) for n in range(32)]


def crc32_combine(crc1: int, crc2: int, len2: int) -> int:
    """Combine `crc1 = crc32(A)` and `crc2 = crc32(B)` into `crc32(A + B)` in O(log(len2)) time."""
    if len2 <= 0:
        return crc1 & 0xFFFFFFFF
    odd = [0xEDB88320] + [1 << i for i in range(31)]
    even = _gf2_matrix_square(odd)
    odd = _gf2_matrix_square(even)
    crc1 &= 0xFFFFFFFF
    crc2 &= 0xFFFFFFFF
    while len2 > 0:
        even = _gf2_matrix_square(odd)
        if len2 & 1:
            crc1 = _gf2_matrix_times(even, crc1)
        len2 >>= 1
        if len2 == 0:
            break
        odd = _gf2_matrix_square(even)
        if len2 & 1:
            crc1 = _gf2_matrix_times(odd, crc1)
        len2 >>= 1
    return (crc1 ^ crc2) & 0xFFFFFFFF


def _compress_raw_deflate_task(args: tuple[bytes, int, bool]) -> tuple[bytes, int, int]:
    """Compress a byte block into a raw DEFLATE stream (`Z_SYNC_FLUSH` or `Z_FINISH`) + CRC32."""
    data, level, finish = args
    co = zlib.compressobj(level=level, method=zlib.DEFLATED, wbits=-15)
    comp = co.compress(data) + co.flush(zlib.Z_FINISH if finish else zlib.Z_SYNC_FLUSH)
    crc = zlib.crc32(data, 0) & 0xFFFFFFFF
    return comp, crc, len(data)


def parallel_compress_deflate(
    raw_blocks: list[bytes],
    level: int = DEFLATE_LEVEL,
    finish_last: bool = False,
) -> tuple[bytes, int, int]:
    """Split large byte blocks across worker threads, compress at `level`, and combine into one DEFLATE stream."""
    chunks: list[bytes] = []
    for blk in raw_blocks:
        if not blk:
            continue
        if len(blk) < 512_000:
            chunks.append(blk)
            continue
        step = max(256_000, len(blk) // PARALLEL_WORKERS)
        pos = 0
        while pos < len(blk):
            if pos + step >= len(blk):
                end = len(blk)
            else:
                nl = blk.find(b"\n", pos + step)
                end = len(blk) if nl == -1 else nl + 1
            chunks.append(blk[pos:end])
            pos = end

    if not chunks:
        empty_comp, empty_crc, _ = _compress_raw_deflate_task((b"", level, finish_last))
        return empty_comp, empty_crc, 0

    tasks = [(c, level, finish_last and (i == len(chunks) - 1)) for i, c in enumerate(chunks)]
    results = list(_COMPRESS_POOL.map(_compress_raw_deflate_task, tasks))

    comp_parts: list[bytes] = []
    total_crc = 0
    total_len = 0
    for comp, crc, length in results:
        comp_parts.append(comp)
        total_crc = crc32_combine(total_crc, crc, length)
        total_len += length
    return b"".join(comp_parts), total_crc, total_len


def write_precompressed_zip_entry(
    zf: zipfile.ZipFile,
    arcname: str,
    comp_data: bytes,
    crc: int,
    uncomp_size: int,
) -> None:
    """Write a pre-compressed raw DEFLATE stream directly into an open `ZipFile` with zero re-compression."""
    zi = zipfile.ZipInfo(arcname)._for_archive(zf)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.CRC = crc & 0xFFFFFFFF
    zi.file_size = int(uncomp_size)
    zi.compress_size = len(comp_data)
    zi.flag_bits &= ~0x08
    assert zf.fp is not None
    zi.header_offset = zf.fp.tell()
    use_zip64 = zi.file_size > zipfile.ZIP64_LIMIT or zi.compress_size > zipfile.ZIP64_LIMIT
    zf.fp.write(zi.FileHeader(zip64=use_zip64))
    zf.fp.write(comp_data)
    zf.start_dir = zf.fp.tell()
    zf.filelist.append(zi)
    zf.NameToInfo[zi.filename] = zi


# ---------------------------------------------------------------- STL & Header Helpers
def format_blank_header(capacity_ml: float, face_deg: float, body_tris: int, base_tris: int) -> bytes:
    """Format an 80-byte `BLANKv1` binary STL header."""
    text = f"BLANKv1|cap_ml={capacity_ml:.1f}|face_deg={face_deg:.1f}|body_tris={body_tris}|base_tris={base_tris}"
    return text.encode("ascii", "replace")[:80].ljust(80, b" ")


def parse_blank_header(header_bytes: bytes) -> dict[str, Any]:
    """Parse a `BLANKv1|...` 80-byte STL header into validated metadata."""
    text = header_bytes[:80].decode("ascii", "replace").strip("\x00 ").strip()
    if not text.startswith("BLANKv1|"):
        return {}
    out: dict[str, Any] = {"format": "BLANKv1"}
    for part in text.split("|")[1:]:
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        try:
            if k in ("cap_ml", "face_deg"):
                fv = float(v)
                if math.isfinite(fv):
                    out[k] = fv
            elif k in ("body_tris", "base_tris"):
                iv = int(v)
                if iv > 0:
                    out[k] = iv
        except ValueError:
            continue
    return out


def read_stl_header(path: Path) -> tuple[bytes, int]:
    """Read only the 84-byte binary STL header and triangle count."""
    with open(path, "rb") as f:
        head = f.read(84)
    if len(head) != 84:
        raise Bambu3mfError(f"{path.name}: file too short to be a binary STL.")
    n_tris = struct.unpack("<I", head[80:84])[0]
    if n_tris <= 0:
        raise Bambu3mfError(f"{path.name}: empty STL.")
    return head[:80], n_tris


def recompute_normals(records: np.ndarray) -> np.ndarray:
    """Return a copy of `STL_DTYPE` records with recomputed unit facet normals."""
    out = records.copy()
    v = out["v"].astype(np.float64)
    cross = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
    norms = np.linalg.norm(cross, axis=1, keepdims=True)
    norms = np.where(norms < 1e-12, 1.0, norms)
    out["n"] = (cross / norms).astype(np.float32)
    return out


def load_stl_records(source: Path | str | bytes) -> tuple[bytes, np.ndarray]:
    """Load binary or ASCII STL data into `(header_80_bytes, STL_DTYPE_records)`."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        if not path.is_file():
            raise Bambu3mfError(f"STL file not found: {path}")
        with open(path, "rb") as f:
            head = f.read(84)
            if len(head) < 84:
                raise Bambu3mfError("Invalid STL data: smaller than 84 bytes.")
            hdr = head[:80]
            n_tris = struct.unpack("<I", head[80:84])[0]
            file_size = path.stat().st_size
            expected_len = 84 + n_tris * 50
            is_ascii = head[:5].lower() == b"solid" and file_size != expected_len
            if not is_ascii and n_tris > 0 and file_size >= expected_len:
                rec = np.fromfile(f, dtype=STL_DTYPE, count=n_tris)
                return hdr, rec
        raw_bytes = path.read_bytes()
    elif isinstance(source, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(source)
    else:
        raise Bambu3mfError("Unsupported STL source.")

    if len(raw_bytes) < 84:
        raise Bambu3mfError("Invalid STL data: smaller than 84 bytes.")

    hdr = raw_bytes[:80]
    n_tris = struct.unpack("<I", raw_bytes[80:84])[0]
    expected_len = 84 + n_tris * 50
    is_ascii = raw_bytes[:5].lower() == b"solid" and len(raw_bytes) != expected_len

    if not is_ascii and n_tris > 0 and len(raw_bytes) >= expected_len:
        rec = np.frombuffer(raw_bytes, dtype=STL_DTYPE, count=n_tris, offset=84).copy()
        return hdr, rec

    try:
        loaded = trimesh.load(io.BytesIO(raw_bytes), file_type="stl", process=False)
        if isinstance(loaded, trimesh.Scene):
            loaded = trimesh.util.concatenate(tuple(loaded.geometry.values()))
        verts = np.asarray(loaded.vertices, dtype=np.float32)
        faces = np.asarray(loaded.faces, dtype=np.int64)
        if len(faces) == 0:
            raise Bambu3mfError("STL contains zero triangles.")
        rec = np.zeros(len(faces), dtype=STL_DTYPE)
        rec["v"] = verts[faces]
        return hdr, recompute_normals(rec)
    except Exception as exc:
        raise Bambu3mfError(f"Failed to parse STL mesh: {exc}") from exc


def records_to_stl_bytes(records: np.ndarray, header_text: str | bytes = "Bambu 3MF Preview") -> bytes:
    """Serialize `STL_DTYPE` records into binary STL bytes."""
    hdr = (
        header_text.encode("ascii", "replace")[:80].ljust(80, b" ")
        if isinstance(header_text, str)
        else header_text[:80].ljust(80, b" ")
    )
    buf = io.BytesIO()
    buf.write(hdr)
    buf.write(struct.pack("<I", len(records)))
    buf.write(np.ascontiguousarray(records, dtype=STL_DTYPE).tobytes())
    return buf.getvalue()


def manifold_to_records(manifold_obj: m3d.Manifold) -> np.ndarray:
    """Convert a `manifold3d.Manifold` mesh into `STL_DTYPE` records."""
    mesh = manifold_obj.to_mesh()
    verts = np.asarray(mesh.vert_properties, dtype=np.float32)[:, :3]
    faces = np.asarray(mesh.tri_verts, dtype=np.int64)
    rec = np.zeros(len(faces), dtype=STL_DTYPE)
    rec["v"] = verts[faces]
    return recompute_normals(rec)


def decimate_records(records: np.ndarray, max_tris: int = 45000) -> np.ndarray:
    """Subsample triangles deterministically for fast browser 3D previews."""
    n = len(records)
    if n <= max_tris:
        return records.copy()
    step = max(1, n // max_tris)
    return records[::step].copy()


def _detect_blank_base_tris(
    blank_records: np.ndarray,
    header_meta: dict[str, Any] | None = None,
) -> int:
    """Return the trailing base triangle count (`3684056` upgraded, `3679726` legacy, or header value), or `0`."""
    n_tot = len(blank_records)
    meta = header_meta or {}
    h_base = int(meta.get("base_tris", 0) or 0)
    if 0 < h_base < n_tot:
        return h_base
    h_body = int(meta.get("body_tris", 0) or 0)
    if 0 < h_body < n_tot:
        return n_tot - h_body
    for bt in KNOWN_BASE_TRIS:
        if n_tot > bt + 100:
            sample_z = blank_records["v"][-bt : -bt + 64, :, 2]
            urn_z_max = float(blank_records["v"][:64, :, 2].max())
            if float(sample_z.max()) < max(20.0, 0.35 * urn_z_max):
                return bt
    return 0


# ---------------------------------------------------------------- Symmetry Detection
def _cluster_ear_tips(top: np.ndarray) -> np.ndarray | None:
    """Locate the two highest XY cluster extrema (ear tips) from top vertices."""
    span_xy = top[:, :2].max(axis=0) - top[:, :2].min(axis=0)
    axis = 0 if span_xy[0] >= span_xy[1] else 1
    c = np.array([top[top[:, axis].argmin(), :2], top[top[:, axis].argmax(), :2]])
    lab = np.zeros(len(top), dtype=np.int64)
    for _ in range(30):
        lab = np.argmin(((top[:, None, :2] - c[None]) ** 2).sum(-1), axis=1)
        if np.any(lab == 0) and np.any(lab == 1):
            c = np.array([top[lab == k, :2].mean(0) for k in range(2)])
    if not (np.any(lab == 0) and np.any(lab == 1)):
        return None
    return np.array([top[lab == k][top[lab == k][:, 2].argmax()] for k in range(2)])


def detect_text_azimuth_deg(
    blank_records: np.ndarray,
    header_meta: dict[str, Any] | None = None,
    base_radius_mm: float = DEFAULT_BASE_RADIUS_MM,
) -> float:
    """Determine the front-of-base text azimuth (degrees) directly under the pet's face."""
    meta = header_meta or {}
    n_base = _detect_blank_base_tris(blank_records, meta)
    if 0 < n_base < len(blank_records):
        body_rec = blank_records[: len(blank_records) - n_base]
    else:
        body_rec = blank_records

    v0 = body_rec["v"][:, 0, :].astype(np.float64).copy()
    cx = float(0.5 * (v0[:, 0].min() + v0[:, 0].max()))
    cy = float(0.5 * (v0[:, 1].min() + v0[:, 1].max()))
    v0[:, 0] -= cx
    v0[:, 1] -= cy
    z = v0[:, 2]
    orig_height = float(z.max())
    top = v0[z > orig_height - 12.0]
    tips = _cluster_ear_tips(top) if len(top) >= 4 else None
    if tips is None:
        return float(meta.get("face_deg", -40.0))

    mid = tips.mean(0)
    ear_vec = tips[1, :2] - tips[0, :2]
    ear_norm = float(np.linalg.norm(ear_vec))
    if ear_norm < 1e-4:
        return float(meta.get("face_deg", -40.0))

    n = np.array([-ear_vec[1] / ear_norm, ear_vec[0] / ear_norm])
    forehead = v0[(z > orig_height * 0.68) & (z < orig_height * 0.88), :2]
    if len(forehead) > 0 and (forehead @ n).max() < (forehead @ (-n)).max():
        n = -n

    b_coef = float(mid[:2] @ n)
    c_coef = float(mid[:2] @ mid[:2] - base_radius_mm**2)
    hit = mid[:2] + (-b_coef + math.sqrt(max(0.0, b_coef * b_coef - c_coef))) * n
    return float(math.degrees(math.atan2(hit[1], hit[0])))


# ---------------------------------------------------------------- Text Validation & Curved Mesh
def normalize_sample_text(text: str) -> str:
    """Validate and normalize the sample text for the Bambu `text_shape` object."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        raise Bambu3mfError("Please enter sample text for the text_shape object.")
    if len(cleaned) > MAX_TEXT_CHARS:
        raise Bambu3mfError(f"Sample text is too long ({len(cleaned)} chars, max {MAX_TEXT_CHARS}).")
    missing = sorted({c for c in cleaned if c != " " and ord(c) not in _CMAP})
    if missing:
        raise Bambu3mfError(f"Arial has no glyph for: {' '.join(missing)}")
    return cleaned


def _build_2d_text_polygons(text: str, font_size_mm: float = DEFAULT_FONT_SIZE_MM) -> list[np.ndarray]:
    """Generate 2D glyph outline polygons centered at (0, 0) matching FreeType em scaling."""
    big = 1000.0
    h_big = TextPath((0, 0), "H", size=big, prop=_FONT_PROPS).get_extents().height
    target_h = font_size_mm * _H_EM_RATIO
    scale = target_h / h_big

    path = TextPath((0, 0), text, size=big, prop=_FONT_PROPS)
    raw = [p[:-1] for p in path.to_polygons(closed_only=True) if len(p) > 3]
    if not raw:
        raise Bambu3mfError("Sample text contains no printable characters.")

    polys = [p * scale for p in raw]
    all_pts = np.vstack(polys)
    center_xy = 0.5 * (all_pts.min(axis=0) + all_pts.max(axis=0))
    return [p - center_xy for p in polys]


def _fit_font_size_to_front_arc(clean_text: str, font_size_mm: float, base_radius_mm: float) -> float:
    """Proportionally scale `font_size_mm` down when needed so `clean_text` fits within `MAX_FRONT_ARC_RAD`."""
    f = float(font_size_mm)
    polys = _build_2d_text_polygons(clean_text, font_size_mm=f)
    all_pts = np.vstack(polys)
    span_x = float(all_pts[:, 0].max() - all_pts[:, 0].min())
    max_arc_mm = MAX_FRONT_ARC_RAD * float(base_radius_mm)
    if max_arc_mm > 0 and span_x > max_arc_mm:
        return max(0.6, math.floor(f * (max_arc_mm / span_x) * 100.0) / 100.0)
    return f


def build_curved_text_shape_mesh(
    text: str,
    font_size_mm: float = DEFAULT_FONT_SIZE_MM,
    thickness_mm: float = DEFAULT_THICKNESS_MM,
    embed_depth_mm: float = DEFAULT_EMBED_DEPTH_MM,
    base_radius_mm: float = DEFAULT_BASE_RADIUS_MM,
) -> tuple[np.ndarray, np.ndarray]:
    """Build the curved 3D `text_shape` mesh `(verts, tris)` in Bambu Studio's local text_shape frame."""
    clean_text = normalize_sample_text(text)
    if not math.isfinite(font_size_mm) or font_size_mm <= 0.5 or font_size_mm > 25.0:
        raise Bambu3mfError("Font size must be between 0.5 mm and 25.0 mm.")
    if not math.isfinite(thickness_mm) or thickness_mm <= 0.1 or thickness_mm > 15.0:
        raise Bambu3mfError("Thickness must be between 0.1 mm and 15.0 mm.")
    if not math.isfinite(embed_depth_mm) or embed_depth_mm < -10.0 or embed_depth_mm > 10.0:
        raise Bambu3mfError("Embedded depth must be between -10.0 mm and 10.0 mm.")

    eff_font = _fit_font_size_to_front_arc(clean_text, font_size_mm, base_radius_mm)
    polys = _build_2d_text_polygons(clean_text, font_size_mm=eff_font)
    refine_len = min(0.35, max(0.12, eff_font * 0.05))
    solid = (
        m3d.CrossSection(polys, m3d.FillRule.NonZero)
        .extrude(float(thickness_mm))
        .refine_to_length(refine_len)
    )

    r_base = float(base_radius_mm)
    z_front = 0.10 - float(embed_depth_mm)

    def _wrap_local(v: np.ndarray) -> np.ndarray:
        x = v[:, 0]
        y = v[:, 1]
        t = v[:, 2]
        theta = x / r_base
        rad = r_base + (t - float(thickness_mm) + z_front)
        out = np.empty_like(v)
        out[:, 0] = rad * np.sin(theta)
        out[:, 1] = y
        out[:, 2] = rad * np.cos(theta) - r_base
        return out

    curved = solid.warp_batch(_wrap_local)
    mesh = curved.to_mesh()
    verts = np.asarray(mesh.vert_properties, dtype=np.float32)[:, :3].copy()
    tris = np.asarray(mesh.tri_verts, dtype=np.int32).copy()
    return verts, tris


# ---------------------------------------------------------------- Coordinate Transforms
def compute_text_and_plate_transforms(
    text_azimuth_deg: float,
    urn_height_mm: float,
    lid_height_mm: float,
    base_radius_mm: float = DEFAULT_BASE_RADIUS_MM,
    base_mid_z_mm: float = DEFAULT_BASE_MID_Z_MM,
) -> dict[str, Any]:
    """Compute exact 3MF and `model_settings.config` transform strings for Urn, Lid, and `text_shape`."""
    phi = math.radians(float(text_azimuth_deg))
    c_phi, s_phi = math.cos(phi), math.sin(phi)

    tx = float(base_radius_mm) * c_phi
    ty = float(base_radius_mm) * s_phi
    tz = float(base_mid_z_mm) - 0.5 * float(urn_height_mm)

    part_mat = np.array(
        [
            [-s_phi, 0.0, c_phi, tx],
            [c_phi, 0.0, s_phi, ty],
            [0.0, 1.0, 0.0, tz],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    part_matrix_str = " ".join(f"{val:.16g}" for val in part_mat.ravel())

    comp_vals = [
        part_mat[0, 0], part_mat[1, 0], part_mat[2, 0],
        part_mat[0, 1], part_mat[1, 1], part_mat[2, 1],
        part_mat[0, 2], part_mat[1, 2], part_mat[2, 2],
        tx, ty, tz,
    ]
    component_transform_str = " ".join(f"{val:.9g}" for val in comp_vals)

    psi = math.radians(-90.0 - float(text_azimuth_deg))
    c_psi, s_psi = math.cos(psi), math.sin(psi)
    urn_z_center = 0.5 * float(urn_height_mm)
    urn_build_vals = [
        c_psi, s_psi, 0.0,
        -s_psi, c_psi, 0.0,
        0.0, 0.0, 1.0,
        URN_PLATE_X, URN_PLATE_Y, urn_z_center,
    ]
    urn_build_transform_str = " ".join(f"{val:.9g}" for val in urn_build_vals)

    lid_z_center = 0.5 * float(lid_height_mm)
    lid_build_transform_str = (
        f"1 0 0 0 -1 1.2246468e-16 0 -1.2246468e-16 -1 "
        f"{LID_PLATE_X:.9g} {LID_PLATE_Y:.9g} {lid_z_center:.9g}"
    )

    return {
        "part_mat": part_mat,
        "part_matrix_str": part_matrix_str,
        "component_transform_str": component_transform_str,
        "urn_build_transform_str": urn_build_transform_str,
        "lid_build_transform_str": lid_build_transform_str,
        "urn_z_center": urn_z_center,
        "lid_z_center": lid_z_center,
        "plate_yaw_rad": psi,
    }


def measure_base_geometry(
    blank_records: np.ndarray,
    header_meta: dict[str, Any] | None = None,
) -> tuple[float, float, float]:
    """Measure `(base_radius_mm, base_mid_z_mm, urn_height_mm)` dynamically for any blank scale."""
    n_base = _detect_blank_base_tris(blank_records, header_meta)
    if 0 < n_base < len(blank_records) and n_base in KNOWN_BASE_TRIS:
        base_first_v = blank_records["v"][-n_base:, 0, :]
        body_v = blank_records["v"][: len(blank_records) - n_base].reshape(-1, 3)
        z_min = float(base_first_v[:, 2].min())
        z_max = float(body_v[:, 2].max())
        urn_height_mm = z_max - z_min
        cx = float(0.5 * (base_first_v[:, 0].min() + base_first_v[:, 0].max()))
        cy = float(0.5 * (base_first_v[:, 1].min() + base_first_v[:, 1].max()))
        base_radius_mm = float(np.hypot(base_first_v[:, 0] - cx, base_first_v[:, 1] - cy).max())
        scale_ratio = base_radius_mm / DEFAULT_BASE_RADIUS_MM
        return base_radius_mm, DEFAULT_BASE_MID_Z_MM * scale_ratio, urn_height_mm

    verts = blank_records["v"].reshape(-1, 3)
    vmin = verts.min(axis=0)
    vmax = verts.max(axis=0)
    urn_height_mm = float(vmax[2] - vmin[2])
    cx = float(0.5 * (vmin[0] + vmax[0]))
    cy = float(0.5 * (vmin[1] + vmax[1]))

    z_cut = float(vmin[2]) + max(2.0, 0.085 * urn_height_mm)
    low_mask = verts[:, 2] <= z_cut
    low_pts = verts[low_mask] if np.any(low_mask) else verts
    radii = np.hypot(low_pts[:, 0] - cx, low_pts[:, 1] - cy)
    base_radius_mm = float(radii.max()) if len(radii) > 0 else DEFAULT_BASE_RADIUS_MM
    scale_ratio = base_radius_mm / DEFAULT_BASE_RADIUS_MM
    base_mid_z_mm = DEFAULT_BASE_MID_Z_MM * scale_ratio
    return base_radius_mm, base_mid_z_mm, urn_height_mm


# ---------------------------------------------------------------- Spatial Vertex Deduplication & Shared Base Cache
def _dedup_vertices_spatial(verts_3d: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Deduplicate `(N, 3)` float32 vertices preserving first-appearance spatial STL order."""
    u32 = np.ascontiguousarray(verts_3d, dtype=np.float32).view(np.uint32)
    h64 = (
        (u32[:, 0].astype(np.uint64) * np.uint64(0x9E3779B185EBCA87))
        ^ (u32[:, 1].astype(np.uint64) * np.uint64(0xC2B2AE3D27D4EB4F))
        ^ u32[:, 2].astype(np.uint64)
    )
    _, first_idx, inv = np.unique(h64, return_index=True, return_inverse=True)
    order = np.argsort(first_idx)
    rank = np.empty_like(order, dtype=np.int32)
    rank[order] = np.arange(len(order), dtype=np.int32)
    uniq_verts = verts_3d[first_idx[order]]
    tris = rank[inv].reshape(-1, 3)
    return uniq_verts, tris


def deduplicate_stl_records(records: np.ndarray) -> tuple[np.ndarray, np.ndarray, tuple[float, float, float], float]:
    """Center STL vertices around their bbox center `(cx, cy, cz)` and deduplicate in spatial order."""
    verts_all = np.ascontiguousarray(records["v"].reshape(-1, 3), dtype=np.float32).copy()
    vmin = verts_all.min(axis=0)
    vmax = verts_all.max(axis=0)
    center = 0.5 * (vmin + vmax)
    z_span = float(vmax[2] - vmin[2])
    verts_all -= center
    uniq_verts, tris = _dedup_vertices_spatial(verts_all)
    return uniq_verts, tris, (float(center[0]), float(center[1]), float(center[2])), z_span


def format_object_xml_block(
    object_id: int,
    uuid_str: str,
    obj_type: str,
    verts: np.ndarray,
    tris: np.ndarray,
) -> bytes:
    """Serialize a `<object id="...">...</object>` 3MF XML block using fast `tolist()` formatting."""
    v_str = "\n".join(f'     <vertex x="{x:.7g}" y="{y:.7g}" z="{z:.7g}"/>' for x, y, z in verts.tolist())
    t_str = "\n".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in tris.tolist())
    return (
        f'  <object id="{object_id}" p:UUID="{uuid_str}" type="{obj_type}">\n'
        f"   <mesh>\n    <vertices>\n{v_str}\n    </vertices>\n"
        f"    <triangles>\n{t_str}\n    </triangles>\n   </mesh>\n  </object>\n"
    ).encode("utf-8")


_MODEL_XML_HEAD = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<model unit="millimeter" xml:lang="en-US" '
    b'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
    b'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
    b'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
    b'requiredextensions="p">\n'
    b' <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
    b" <resources>\n"
)
_MODEL_XML_TAIL = b" </resources>\n <build/>\n</model>\n"

_OBJ3_OPEN_VERTICES = (
    b'  <object id="3" p:UUID="000c0000-81cb-4c03-9d28-80fed5dfa1dc" type="model">\n'
    b"   <mesh>\n    <vertices>\n"
)
_OBJ3_MID_TRIANGLES = b"    </vertices>\n    <triangles>\n"
_OBJ3_CLOSE = b"    </triangles>\n   </mesh>\n  </object>\n"


def _wrap_model_xml(inner_objects_bytes: bytes) -> bytes:
    """Wrap one or more `<object>` blocks in a complete 3MF `<model>` XML document."""
    return _MODEL_XML_HEAD + inner_objects_bytes + _MODEL_XML_TAIL


def lookup_breed_typical_weight(breed_id_or_name: str) -> dict[str, Any]:
    """Return typical adult weight (kg/lbs), normal adult range, and required ash capacity for a pet breed."""
    raw = re.sub(r"(_Complete_Blank|_Blank|_Lid|_Urn|\.stl)+$", "", str(breed_id_or_name or ""), flags=re.IGNORECASE)
    slug = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")

    spec = BREED_TYPICAL_WEIGHTS.get(slug)
    if spec is None and len(slug) >= 3:
        for key, candidate in sorted(BREED_TYPICAL_WEIGHTS.items(), key=lambda kv: len(kv[0]), reverse=True):
            if key != "cat" and (key in slug or slug in key):
                spec = candidate
                break
    if spec is None:
        spec = {
            "typical_kg": DEFAULT_WEIGHT_KG,
            "range_kg": (3.5, 5.5),
            "breed_label": raw.replace("_", " ").strip() or "Domestic Cat",
        }

    w_kg = float(spec["typical_kg"])
    r_min, r_max = float(spec["range_kg"][0]), float(spec["range_kg"][1])
    cap_ml = round(w_kg * ML_PER_KG, 1)
    return {
        "typical_weight_kg": round(w_kg, 2),
        "typical_weight_lbs": round(w_kg * KG_TO_LBS, 1),
        "weight_range_kg": [round(r_min, 1), round(r_max, 1)],
        "weight_range_lbs": [round(r_min * KG_TO_LBS, 1), round(r_max * KG_TO_LBS, 1)],
        "typical_capacity_ml": cap_ml,
        "typical_capacity_oz": round(cap_ml / ML_PER_FL_OZ, 1),
        "breed_label": str(spec["breed_label"]),
    }


def measure_useful_ash_capacity_ml(
    blank_records: np.ndarray,
    header_meta: dict[str, Any] | None = None,
) -> float:
    """Measure the exact useful ash chamber capacity (mL = cm^3) from `BLANKv1` header or 3D body mesh."""
    meta = header_meta or {}
    hdr_cap = float(meta.get("cap_ml", 0.0) or 0.0)
    if math.isfinite(hdr_cap) and hdr_cap > 5.0:
        return round(hdr_cap, 1)

    n_base = _detect_blank_base_tris(blank_records, meta)
    if 0 < n_base < len(blank_records):
        body_rec = blank_records[: len(blank_records) - n_base]
    else:
        body_rec = blank_records

    if len(body_rec) > 0:
        v = body_rec["v"].astype(np.float64)
        v_flat = v.reshape(-1, 3)
        z_min = float(v_flat[:, 2].min())
        cx = float(0.5 * (v_flat[:, 0].min() + v_flat[:, 0].max()))
        cy = float(0.5 * (v_flat[:, 1].min() + v_flat[:, 1].max()))
        v_rel = v - np.array([cx, cy, z_min], dtype=np.float64)
        sv = np.einsum("ij,ij->i", v_rel[:, 0], np.cross(v_rel[:, 1], v_rel[:, 2])) / 6000.0
        csum = np.cumsum(sv)
        measured_cavity_ml = float(csum.max() - csum[-1])
        if measured_cavity_ml > 15.0:
            return round(measured_cavity_ml, 1)

    if len(body_rec) > 0:
        total_signed = abs(float(sv.sum()))
        if total_signed > 20.0:
            return round(total_signed * 0.72, 1)
    return 450.0


def compute_breed_sizing(
    unscaled_capacity_ml: float,
    breed_id_or_name: str,
    target_weight_kg: float | None = None,
) -> dict[str, Any]:
    """Compute target pet weight (kg & lbs), useful ash capacity (mL & fl oz), and uniform 3D scale factor."""
    breed_info = lookup_breed_typical_weight(breed_id_or_name)
    typical_kg = float(breed_info["typical_weight_kg"])

    if target_weight_kg is None:
        w_kg = typical_kg
    elif isinstance(target_weight_kg, bool):
        raise Bambu3mfError("Invalid target pet weight.")
    else:
        try:
            w_kg = float(target_weight_kg)
        except (TypeError, ValueError) as exc:
            raise Bambu3mfError("Invalid target pet weight.") from exc

    if not math.isfinite(w_kg) or w_kg < MIN_WEIGHT_KG or w_kg > MAX_WEIGHT_KG:
        raise Bambu3mfError(f"Target pet weight must be between {MIN_WEIGHT_KG} kg and {MAX_WEIGHT_KG} kg.")

    base_cap = max(float(unscaled_capacity_ml), 1.0)
    target_cap_ml = w_kg * ML_PER_KG
    target_cap_oz = target_cap_ml / ML_PER_FL_OZ
    scale_factor = float((target_cap_ml / base_cap) ** (1.0 / 3.0))

    unscaled_w_kg = base_cap / ML_PER_KG
    return {
        "breed_label": breed_info["breed_label"],
        "typical_weight_kg": typical_kg,
        "typical_weight_lbs": breed_info["typical_weight_lbs"],
        "weight_range_kg": breed_info["weight_range_kg"],
        "weight_range_lbs": breed_info["weight_range_lbs"],
        "typical_capacity_ml": breed_info["typical_capacity_ml"],
        "typical_capacity_oz": breed_info["typical_capacity_oz"],
        "weight_kg": round(w_kg, 2),
        "weight_lbs": round(w_kg * KG_TO_LBS, 1),
        "capacity_ml": round(target_cap_ml, 1),
        "capacity_oz": round(target_cap_oz, 1),
        "unscaled_capacity_ml": round(base_cap, 1),
        "unscaled_capacity_oz": round(base_cap / ML_PER_FL_OZ, 1),
        "unscaled_weight_kg": round(unscaled_w_kg, 2),
        "unscaled_weight_lbs": round(unscaled_w_kg * KG_TO_LBS, 1),
        "scale_factor": round(scale_factor, 5),
        "scale_percent": round(scale_factor * 100.0, 1),
    }


def format_export_3mf_filename(breed_prefix: str, weight_kg: float, capacity_ml: float) -> str:
    """Build `<Breed>_<W>kg_<W>lbs_<V>mL_<V>floz_Complete_Blank_and_Lid.3mf` for EU & US customers."""
    raw = re.sub(r"(_Complete_Blank|_Blank|_Lid|_Urn|\.stl)+$", "", str(breed_prefix or ""), flags=re.IGNORECASE)
    safe_prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_") or "Pet_Urn"
    w_kg_str = f"{round(float(weight_kg), 1):g}kg"
    w_lbs_str = f"{round(float(weight_kg) * KG_TO_LBS, 1):g}lbs"
    v_ml_str = f"{int(round(float(capacity_ml)))}mL"
    v_oz_str = f"{round(float(capacity_ml) / ML_PER_FL_OZ, 1):g}floz"
    return f"{safe_prefix}_{w_kg_str}_{w_lbs_str}_{v_ml_str}_{v_oz_str}_Complete_Blank_and_Lid.3mf"


_SHARED_BASE_LOCK = threading.Lock()
_SHARED_BASE_CACHES: dict[int, dict[str, Any]] = {}


def _get_or_build_shared_base_template(base_records: np.ndarray) -> dict[str, Any]:
    """Return or initialize the shared `Base with Screw2.stl` pre-compressed template keyed by tri count."""
    n_b = int(len(base_records))
    with _SHARED_BASE_LOCK:
        cached = _SHARED_BASE_CACHES.get(n_b)
        if cached is not None:
            return cached

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if n_b == LEGACY_BASE_TRIS and (CACHE_DIR / "shared_base_v2.npz").is_file() and (CACHE_DIR / "shared_base_tris_v1.zbin").is_file():
            npz_path = CACHE_DIR / "shared_base_v2.npz"
            zbin_path = CACHE_DIR / "shared_base_tris_v1.zbin"
        else:
            npz_path = CACHE_DIR / f"shared_base_v3_{n_b}.npz"
            zbin_path = CACHE_DIR / f"shared_base_tris_v3_{n_b}.zbin"

        if npz_path.is_file() and zbin_path.is_file():
            try:
                with np.load(npz_path) as data:
                    cached = {
                        "base_uniq_v": data["base_uniq_v"],
                        "base_v_rows": data["base_v_rows"],
                        "base_z_uniq": data["base_z_uniq"],
                        "base_z_inv": data["base_z_inv"],
                        "num_base_verts": int(data["num_base_verts"]),
                        "base_tri_crc": int(data["base_tri_crc"]),
                        "base_tri_uncomp_len": int(data["base_tri_uncomp_len"]),
                        "base_tri_comp_bytes": zbin_path.read_bytes(),
                    }
                _SHARED_BASE_CACHES[n_b] = cached
                return cached
            except Exception:
                pass

        base_v_raw = np.ascontiguousarray(base_records["v"].reshape(-1, 3), dtype=np.float32).copy()
        base_v_raw[:, 0] -= 128.0
        base_v_raw[:, 1] -= 128.0
        base_uniq_v, base_tris = _dedup_vertices_spatial(base_v_raw)
        base_z_uniq, base_z_inv = np.unique(base_uniq_v[:, 2], return_inverse=True)

        base_v_rows = np.frombuffer(
            b"".join(
                f'     <vertex x="{x:.7g}" y="{y:.7g}"'.ljust(49).encode("ascii") + b' z="-00.00000"/>\n'
                for x, y in base_uniq_v[:, :2].tolist()
            ),
            dtype=np.uint8,
        ).reshape(len(base_uniq_v), 66).copy()

        if n_b == LEGACY_BASE_TRIS and zbin_path.is_file() and (CACHE_DIR / "shared_base_v1.npz").is_file():
            with np.load(CACHE_DIR / "shared_base_v1.npz") as old_d:
                base_tri_crc = int(old_d["base_tri_crc"])
                base_tri_uncomp_len = int(old_d["base_tri_uncomp_len"])
                base_tri_comp_bytes = zbin_path.read_bytes()
        else:
            base_tri_bytes = (
                "\n".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in base_tris.tolist()) + "\n"
            ).encode("ascii")
            base_tri_comp_bytes, base_tri_crc, base_tri_uncomp_len = parallel_compress_deflate(
                [base_tri_bytes], level=DEFLATE_LEVEL, finish_last=False
            )
            try:
                zbin_path.write_bytes(base_tri_comp_bytes)
            except OSError:
                pass

        try:
            np.savez(
                npz_path,
                base_uniq_v=base_uniq_v,
                base_v_rows=base_v_rows,
                base_z_uniq=base_z_uniq,
                base_z_inv=base_z_inv.astype(np.int32),
                num_base_verts=np.int64(len(base_uniq_v)),
                base_tri_crc=np.int64(base_tri_crc),
                base_tri_uncomp_len=np.int64(base_tri_uncomp_len),
            )
        except OSError:
            pass

        cached = {
            "base_uniq_v": base_uniq_v,
            "base_v_rows": base_v_rows,
            "base_z_uniq": base_z_uniq,
            "base_z_inv": base_z_inv.astype(np.int32),
            "num_base_verts": len(base_uniq_v),
            "base_tri_crc": int(base_tri_crc),
            "base_tri_uncomp_len": int(base_tri_uncomp_len),
            "base_tri_comp_bytes": base_tri_comp_bytes,
        }
        _SHARED_BASE_CACHES[n_b] = cached
        return cached


def build_compressed_blank_object3(
    blank_records: np.ndarray,
    scale_factor: float = 1.0,
    pre_dedup_body: dict[str, Any] | None = None,
    n_base_tris: int | None = None,
) -> tuple[bytes, int, int, tuple[float, float, float], float]:
    """Build `<object id="3">...</object>` as a pre-compressed raw DEFLATE stream (`Z_SYNC_FLUSH`).

    Supports arbitrary uniform 3D `scale_factor` while reusing pre-compressed `<triangle>` streams.
    Returns `(comp_bytes, crc32, uncomp_len, blank_center, scaled_urn_height_mm)`.
    """
    s = float(scale_factor)
    n_total = len(blank_records)
    det_base = int(n_base_tris) if n_base_tris is not None else _detect_blank_base_tris(blank_records)
    if 0 < det_base < n_total and det_base in KNOWN_BASE_TRIS:
        n_body = n_total - det_base
        shared = _get_or_build_shared_base_template(blank_records[-det_base:])

        if pre_dedup_body is not None:
            uniq_body_v0 = pre_dedup_body["uniq_body_v0"]
            z_max0 = float(pre_dedup_body["z_max0"])
            c_part3 = pre_dedup_body["c_part3"]
            crc3 = int(pre_dedup_body["crc3"])
            len3 = int(pre_dedup_body["len3"])
        else:
            body_v_raw = np.ascontiguousarray(blank_records["v"][:n_body].reshape(-1, 3), dtype=np.float32).copy()
            z_max0 = float(body_v_raw[:, 2].max())
            body_v_raw[:, 0] -= 128.0
            body_v_raw[:, 1] -= 128.0
            uniq_body_v0, body_tris = _dedup_vertices_spatial(body_v_raw)
            body_tris = body_tris + int(shared["num_base_verts"])
            body_tri_bytes = (
                "\n".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in body_tris.tolist())
                + "\n"
            ).encode("ascii")
            c_part3, crc3, len3 = parallel_compress_deflate(
                [body_tri_bytes, _OBJ3_CLOSE],
                level=DEFLATE_LEVEL,
                finish_last=False,
            )

        z_max_scaled = z_max0 * s
        z_center = 0.5 * z_max_scaled
        blank_center = (128.0, 128.0, z_center)

        if abs(s - 1.0) < 1e-5 and 40.0 <= z_center <= 95.0:
            z_shifted = shared["base_z_uniq"] - np.float32(z_center)
            z_lut = np.frombuffer(
                b"".join(f"{z:9.5f}".encode("ascii") for z in z_shifted.tolist()),
                dtype=np.uint8,
            ).reshape(len(z_shifted), 9)
            base_v_now = shared["base_v_rows"].copy()
            base_v_now[:, 53:62] = z_lut[shared["base_z_inv"]]
            base_v_bytes = base_v_now.tobytes()

            body_v_shifted = uniq_body_v0.copy()
            body_v_shifted[:, 2] -= np.float32(z_center)
            body_v_bytes = (
                "\n".join(f'     <vertex x="{x:.7g}" y="{y:.7g}" z="{z:.7g}"/>' for x, y, z in body_v_shifted.tolist())
                + "\n"
            ).encode("ascii")
            c_part1, crc1, len1 = parallel_compress_deflate(
                [_OBJ3_OPEN_VERTICES, base_v_bytes, body_v_bytes, _OBJ3_MID_TRIANGLES],
                level=DEFLATE_LEVEL,
                finish_last=False,
            )
        else:
            sf = np.float32(s)
            zc_f = np.float32(z_center)
            all_v = np.vstack([shared["base_uniq_v"], uniq_body_v0]) * sf
            all_v[:, 2] -= zc_f
            all_v_bytes = (
                "\n".join(f'     <vertex x="{x:.7g}" y="{y:.7g}" z="{z:.7g}"/>' for x, y, z in all_v.tolist())
                + "\n"
            ).encode("ascii")
            c_part1, crc1, len1 = parallel_compress_deflate(
                [_OBJ3_OPEN_VERTICES, all_v_bytes, _OBJ3_MID_TRIANGLES],
                level=DEFLATE_LEVEL,
                finish_last=False,
            )

        comp_all = c_part1 + shared["base_tri_comp_bytes"] + c_part3
        crc_all = crc32_combine(crc1, shared["base_tri_crc"], shared["base_tri_uncomp_len"])
        crc_all = crc32_combine(crc_all, crc3, len3)
        len_all = len1 + shared["base_tri_uncomp_len"] + len3
        return comp_all, crc_all, len_all, blank_center, z_max_scaled

    blank_verts, blank_tris, blank_center0, urn_height0 = deduplicate_stl_records(blank_records)
    if abs(s - 1.0) > 1e-6:
        blank_verts = (blank_verts * np.float32(s)).astype(np.float32)
    urn_height_mm = float(urn_height0) * s
    blank_center = (float(blank_center0[0]), float(blank_center0[1]), 0.5 * urn_height_mm)
    raw_obj3 = format_object_xml_block(
        object_id=3,
        uuid_str="000c0000-81cb-4c03-9d28-80fed5dfa1dc",
        obj_type="model",
        verts=blank_verts,
        tris=blank_tris,
    )
    comp_all, crc_all, len_all = parallel_compress_deflate([raw_obj3], level=DEFLATE_LEVEL, finish_last=False)
    return comp_all, crc_all, len_all, blank_center, urn_height_mm


# ---------------------------------------------------------------- 3MF XML Config Builders
def _build_3dmodel_xml(tf: dict[str, Any]) -> bytes:
    today = datetime.date.today().isoformat()
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">
 <metadata name="Application">BambuStudio-02.09.01.70</metadata>
 <metadata name="BambuStudio:3mfVersion">1</metadata>
 <metadata name="Copyright"></metadata>
 <metadata name="CreationDate">{today}</metadata>
 <metadata name="Description"></metadata>
 <metadata name="Designer"></metadata>
 <metadata name="DesignerCover"></metadata>
 <metadata name="DesignerUserId">1578245582</metadata>
 <metadata name="License"></metadata>
 <metadata name="ModificationDate">{today}</metadata>
 <metadata name="Origin"></metadata>
 <metadata name="ProfileCover"></metadata>
 <metadata name="ProfileDescription"></metadata>
 <metadata name="ProfileTitle"></metadata>
 <metadata name="Title"></metadata>
 <resources>
  <object id="2" p:UUID="0000000b-61cb-4c03-9d28-80fed5dfa1dc" type="model">
   <components>
    <component p:path="/3D/Objects/object_11.model" objectid="1" p:UUID="000b0000-b206-40ff-9872-83e8017abed1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>
   </components>
  </object>
  <object id="5" p:UUID="0000000c-61cb-4c03-9d28-80fed5dfa1dc" type="model">
   <components>
    <component p:path="/3D/Objects/object_12.model" objectid="3" p:UUID="000c0000-b206-40ff-9872-83e8017abed1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>
    <component p:path="/3D/Objects/object_12.model" objectid="4" p:UUID="000c0001-b206-40ff-9872-83e8017abed1" transform="{tf['component_transform_str']}"/>
   </components>
  </object>
 </resources>
 <build p:UUID="2c7c17d8-22b5-4d84-8835-1976022ea369">
  <item objectid="2" p:UUID="00000002-b1ec-4553-aec9-835e5b724bb4" transform="{tf['lid_build_transform_str']}" printable="1"/>
  <item objectid="5" p:UUID="00000005-b1ec-4553-aec9-835e5b724bb4" transform="{tf['urn_build_transform_str']}" printable="1"/>
 </build>
</model>
"""
    return xml.encode("utf-8")


def _build_model_settings_xml(
    blank_filename: str,
    lid_filename: str,
    blank_faces: int,
    lid_faces: int,
    text_faces: int,
    blank_center: tuple[float, float, float],
    lid_center: tuple[float, float, float],
    sample_text: str,
    font_size_mm: float,
    thickness_mm: float,
    embed_depth_mm: float,
    tf: dict[str, Any],
) -> bytes:
    q_blank = quoteattr(blank_filename)
    q_lid = quoteattr(lid_filename)
    q_text = quoteattr(sample_text)
    f_size = f"{font_size_mm:g}"
    f_thick = f"{thickness_mm:g}"
    f_embed = f"{embed_depth_mm:g}"

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="2">
    <metadata key="name" value={q_lid}/>
    <metadata key="extruder" value="1"/>
    <metadata face_count="{lid_faces}"/>
    <part id="1" subtype="normal_part" uuid="b19eb4fc-e366-478a-85be-4e81ba3bd29c">
      <metadata key="name" value={q_lid}/>
      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>
      <metadata key="source_file" value={q_lid}/>
      <metadata key="source_object_id" value="0"/>
      <metadata key="source_volume_id" value="0"/>
      <metadata key="source_offset_x" value="{lid_center[0]:.16g}"/>
      <metadata key="source_offset_y" value="{lid_center[1]:.16g}"/>
      <metadata key="source_offset_z" value="{lid_center[2]:.16g}"/>
      <mesh_stat face_count="{lid_faces}" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>
    </part>
  </object>
  <object id="5">
    <metadata key="name" value={q_blank}/>
    <metadata key="extruder" value="1"/>
    <metadata face_count="{blank_faces}"/>
    <part id="3" subtype="normal_part" uuid="83515deb-3ce9-4cad-bb1c-15984636aebf">
      <metadata key="name" value={q_blank}/>
      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>
      <metadata key="source_file" value={q_blank}/>
      <metadata key="source_object_id" value="0"/>
      <metadata key="source_volume_id" value="0"/>
      <metadata key="source_offset_x" value="{blank_center[0]:.16g}"/>
      <metadata key="source_offset_y" value="{blank_center[1]:.16g}"/>
      <metadata key="source_offset_z" value="{blank_center[2]:.16g}"/>
      <mesh_stat face_count="{blank_faces}" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>
    </part>
    <part id="4" subtype="negative_part">
      <metadata key="name" value="text_shape"/>
      <metadata key="matrix" value="{tf['part_matrix_str']}"/>
      <metadata key="extruder" value="1"/>
      <text_info text={q_text} font_name="Arial" font_version="2.8" style_name="Recommend" boldness="0" skew="0" font_index="-1" font_size="{f_size}" thickness="{f_thick}" embeded_depth="{f_embed}" rotate_angle="0" text_gap="0" horizontal="center" vertical="middle" bold="0" italic="0" surface_type="1" hit_mesh="0" hit_position="0 0 0" hit_normal="0 0 0" />
      <mesh_stat face_count="{text_faces}" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>
    </part>
  </object>
  <plate>
    <metadata key="plater_id" value="1"/>
    <metadata key="plater_name" value=""/>
    <metadata key="locked" value="false"/>
    <metadata key="filament_map_mode" value="Auto For Flush"/>
    <metadata key="filament_maps" value="1 1 1 1"/>
    <metadata key="filament_volume_maps" value="0 0 0 0"/>
    <metadata key="thumbnail_file" value="Metadata/plate_1.png"/>
    <metadata key="thumbnail_no_light_file" value="Metadata/plate_no_light_1.png"/>
    <metadata key="top_file" value="Metadata/top_1.png"/>
    <metadata key="pick_file" value="Metadata/pick_1.png"/>
    <model_instance>
      <metadata key="object_id" value="2"/>
      <metadata key="instance_id" value="0"/>
      <metadata key="identify_id" value="3693"/>
    </model_instance>
    <model_instance>
      <metadata key="object_id" value="5"/>
      <metadata key="instance_id" value="0"/>
      <metadata key="identify_id" value="3715"/>
    </model_instance>
  </plate>
  <assemble>
   <assemble_item object_id="2" instance_id="0" transform="1 0 0 0 1 0 0 0 1 184.61199951171875 0 {lid_center[2]:.16g}" offset="0 0 0" />
   <assemble_item object_id="2" volume_id="0" transform="1 0 0 0 1 0 0 0 1 0 0 0" />
   <assemble_item object_id="5" instance_id="0" transform="1 0 0 0 1 0 0 0 1 92.305999755859375 0 {blank_center[2]:.16g}" offset="0 0 0" />
   <assemble_item object_id="5" volume_id="0" transform="1 0 0 0 1 0 0 0 1 0 0 0" />
  </assemble>
</config>
"""
    return xml.encode("utf-8")


_CONTENT_TYPES_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
 <Default Extension="png" ContentType="image/png"/>
 <Default Extension="gcode" ContentType="text/x.gcode"/>
</Types>"""

_ROOT_RELS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
 <Relationship Target="/Metadata/plate_1.png" Id="rel-2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"/>
 <Relationship Target="/Metadata/plate_1.png" Id="rel-4" Type="http://schemas.bambulab.com/package/2021/cover-thumbnail-middle"/>
<Relationship Target="/Metadata/plate_1_small.png" Id="rel-5" Type="http://schemas.bambulab.com/package/2021/cover-thumbnail-small"/>
</Relationships>"""

_MODEL_RELS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/Objects/object_11.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
 <Relationship Target="/3D/Objects/object_12.model" Id="rel-2" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>"""

_CUT_INFO_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<objects>
 <object id="1">
  <cut_id id="0" check_sum="1" connectors_cnt="0"/>
 </object>
 <object id="2">
  <cut_id id="0" check_sum="1" connectors_cnt="0"/>
 </object>
</objects>"""

_SLICE_INFO_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<config>
  <header>
    <header_item key="X-BBL-Client-Type" value="slicer"/>
    <header_item key="X-BBL-Client-Version" value="02.09.01.70"/>
  </header>
</config>
"""

_FILAMENT_SEQ_JSON = b'{"plate_1":{"nozzle_sequence":[],"optimal_assignment":[],"sequence":[]}}'


def _load_default_project_settings() -> bytes:
    cfg_path = ASSETS_DIR / "project_settings.config"
    if cfg_path.is_file():
        return cfg_path.read_bytes()
    fallback = {
        "printer_settings_id": "Bambu Lab A1 0.4 nozzle",
        "print_settings_id": "0.08mm Extra Fine @BBL A1",
        "filament_settings_id": ["Generic PLA @BBL A1"] * 4,
        "sparse_infill_density": "15%",
        "wall_loops": "2",
        "curr_bed_type": "Textured PEI Plate",
    }
    return json.dumps(fallback, indent=2).encode("utf-8")


# ---------------------------------------------------------------- Standalone 3MF & Preview Builders
def _effective_font_size_for_scale(font_size_mm: float, scale_factor: float) -> float:
    """Clamp font size proportionally when `scale_factor < 1.0` so letters never overflow the scaled base wall."""
    s = float(scale_factor)
    f = float(font_size_mm)
    if s < 0.999:
        max_band_font = max(4.0, round(DEFAULT_FONT_SIZE_MM * s, 1))
        if f > max_band_font:
            return max_band_font
    return f


def generate_bambu_3mf_from_records(
    blank_records: np.ndarray,
    lid_records: np.ndarray,
    blank_filename: str = "Complete_Blank.stl",
    lid_filename: str = "Lid.stl",
    sample_text: str = DEFAULT_SAMPLE_TEXT,
    face_deg: float | None = None,
    font_size_mm: float = DEFAULT_FONT_SIZE_MM,
    thickness_mm: float = DEFAULT_THICKNESS_MM,
    embed_depth_mm: float = DEFAULT_EMBED_DEPTH_MM,
    scale_factor: float = 1.0,
    cached_blank_deflate: tuple[bytes, int, int] | None = None,
    cached_blank_center: tuple[float, float, float] | None = None,
    cached_lid_model_xml: bytes | None = None,
    cached_lid_center: tuple[float, float, float] | None = None,
    base_geom_override: tuple[float, float, float] | None = None,
    blank_faces_override: int | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Build a complete, editable Bambu Studio `.3mf` archive from Blank + Lid STL records."""
    clean_text = normalize_sample_text(sample_text)
    s = float(scale_factor)
    if not math.isfinite(s) or s <= 0.05 or s > 5.0:
        raise Bambu3mfError("Scale factor must be between 0.05 and 5.0.")

    if base_geom_override is not None:
        base_r0, base_mid_z0, urn_h0 = base_geom_override
    else:
        base_r0, base_mid_z0, urn_h0 = measure_base_geometry(blank_records)

    text_az_deg = (
        float(face_deg)
        if face_deg is not None
        else detect_text_azimuth_deg(blank_records, base_radius_mm=base_r0)
    )

    base_radius_mm = float(base_r0) * s
    base_mid_z_mm = float(base_mid_z0) * s
    urn_height_mm = float(urn_h0) * s
    eff_font_size_mm = _fit_font_size_to_front_arc(
        clean_text, _effective_font_size_for_scale(font_size_mm, s), base_radius_mm
    )

    if cached_lid_model_xml is not None and cached_lid_center is not None and abs(s - 1.0) < 1e-5:
        lid_model_xml = cached_lid_model_xml
        lid_center = cached_lid_center
        lv = lid_records["v"].reshape(-1, 3)
        lid_height_mm = float(lv[:, 2].max() - lv[:, 2].min())
    else:
        lid_verts, lid_tris, lid_center0, lid_height0 = deduplicate_stl_records(lid_records)
        if abs(s - 1.0) > 1e-6:
            lid_verts = (lid_verts * np.float32(s)).astype(np.float32)
        lid_height_mm = float(lid_height0) * s
        lid_center = (float(lid_center0[0]), float(lid_center0[1]), float(lid_center0[2]) * s)
        lid_obj_xml = format_object_xml_block(
            object_id=1,
            uuid_str="000b0000-81cb-4c03-9d28-80fed5dfa1dc",
            obj_type="model",
            verts=lid_verts,
            tris=lid_tris,
        )
        lid_model_xml = _wrap_model_xml(lid_obj_xml)

    if cached_blank_deflate is not None and cached_blank_center is not None:
        blank_comp, blank_crc, blank_uncomp_len = cached_blank_deflate
        blank_center = cached_blank_center
    else:
        blank_comp, blank_crc, blank_uncomp_len, blank_center, _ = build_compressed_blank_object3(
            blank_records, scale_factor=s
        )

    text_verts, text_tris = build_curved_text_shape_mesh(
        text=clean_text,
        font_size_mm=eff_font_size_mm,
        thickness_mm=thickness_mm,
        embed_depth_mm=embed_depth_mm,
        base_radius_mm=base_radius_mm,
    )
    text_obj_xml = format_object_xml_block(
        object_id=4,
        uuid_str="000c0001-81cb-4c03-9d28-80fed5dfa1dc",
        obj_type="other",
        verts=text_verts,
        tris=text_tris,
    )

    c_head, crc_head, len_head = _compress_raw_deflate_task((_MODEL_XML_HEAD, DEFLATE_LEVEL, False))
    c_tail, crc_tail, len_tail = _compress_raw_deflate_task((text_obj_xml + _MODEL_XML_TAIL, DEFLATE_LEVEL, True))

    obj12_comp = c_head + blank_comp + c_tail
    obj12_crc = crc32_combine(crc_head, blank_crc, blank_uncomp_len)
    obj12_crc = crc32_combine(obj12_crc, crc_tail, len_tail)
    obj12_uncomp_len = len_head + blank_uncomp_len + len_tail

    tf = compute_text_and_plate_transforms(
        text_azimuth_deg=text_az_deg,
        urn_height_mm=urn_height_mm,
        lid_height_mm=lid_height_mm,
        base_radius_mm=base_radius_mm,
        base_mid_z_mm=base_mid_z_mm,
    )

    total_blank_faces = int(blank_faces_override) if blank_faces_override is not None else len(blank_records)
    model_settings_xml = _build_model_settings_xml(
        blank_filename=blank_filename,
        lid_filename=lid_filename,
        blank_faces=total_blank_faces,
        lid_faces=len(lid_records),
        text_faces=len(text_tris),
        blank_center=blank_center,
        lid_center=lid_center,
        sample_text=clean_text,
        font_size_mm=eff_font_size_mm,
        thickness_mm=thickness_mm,
        embed_depth_mm=embed_depth_mm,
        tf=tf,
    )

    plate_json = json.dumps(
        {
            "bbox_all": [47.84834, 69.98838, 217.72954, 169.3468],
            "bbox_objects": [
                {
                    "area": round(2950.56 * s * s, 2),
                    "bbox": [47.84834, 88.45, 109.48034, 149.71525],
                    "id": 3733,
                    "layer_height": 0.2,
                    "name": lid_filename,
                },
                {
                    "area": round(4635.80 * s * s, 2),
                    "bbox": [118.37112, 69.98838, 217.72954, 169.3468],
                    "id": 4229,
                    "layer_height": 0.2,
                    "name": blank_filename,
                },
            ],
            "bed_type": "textured_plate",
            "filament_colors": [],
            "filament_ids": [],
            "first_extruder": 0,
            "first_layer_time": 287.54,
            "is_seq_print": False,
            "nozzle_diameter": 0.4,
            "version": 2,
        }
    ).encode("utf-8")

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=DEFLATE_LEVEL) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _ROOT_RELS_XML)
        zf.writestr("3D/3dmodel.model", _build_3dmodel_xml(tf))
        zf.writestr("3D/_rels/3dmodel.model.rels", _MODEL_RELS_XML)
        zf.writestr("3D/Objects/object_11.model", lid_model_xml)
        write_precompressed_zip_entry(
            zf,
            arcname="3D/Objects/object_12.model",
            comp_data=obj12_comp,
            crc=obj12_crc,
            uncomp_size=obj12_uncomp_len,
        )
        zf.writestr("Metadata/model_settings.config", model_settings_xml)
        zf.writestr("Metadata/project_settings.config", _load_default_project_settings())
        zf.writestr("Metadata/cut_information.xml", _CUT_INFO_XML)
        zf.writestr("Metadata/slice_info.config", _SLICE_INFO_XML)
        zf.writestr("Metadata/filament_sequence.json", _FILAMENT_SEQ_JSON)
        zf.writestr("Metadata/plate_1.json", plate_json)

        for png_name in ("plate_1.png", "plate_1_small.png", "plate_no_light_1.png", "top_1.png", "pick_1.png"):
            png_path = ASSETS_DIR / png_name
            if png_path.is_file():
                zf.writestr(f"Metadata/{png_name}", png_path.read_bytes(), compress_type=zipfile.ZIP_STORED)

    meta = {
        "sample_text": clean_text,
        "font_name": DEFAULT_FONT_NAME,
        "font_size_mm": eff_font_size_mm,
        "thickness_mm": thickness_mm,
        "embed_depth_mm": embed_depth_mm,
        "face_deg": round(text_az_deg, 2),
        "scale_factor": round(s, 5),
        "base_radius_mm": round(base_radius_mm, 2),
        "urn_height_mm": round(urn_height_mm, 2),
        "lid_height_mm": round(lid_height_mm, 2),
        "blank_tris": len(blank_records),
        "lid_tris": len(lid_records),
        "text_tris": len(text_tris),
    }
    return out_buf.getvalue(), meta


def build_preview_stl_from_records(
    blank_records: np.ndarray,
    lid_records: np.ndarray,
    sample_text: str = DEFAULT_SAMPLE_TEXT,
    face_deg: float | None = None,
    font_size_mm: float = DEFAULT_FONT_SIZE_MM,
    thickness_mm: float = DEFAULT_THICKNESS_MM,
    embed_depth_mm: float = DEFAULT_EMBED_DEPTH_MM,
    scale_factor: float = 1.0,
    decimated_blank: np.ndarray | None = None,
    blank_center_override: tuple[float, float, float] | None = None,
    base_geom_override: tuple[float, float, float] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Build a fast tagged binary STL preview (`TAG_URN=1`, `TAG_LID=2`, `TAG_TEXT=3`) on Plate 1."""
    clean_text = normalize_sample_text(sample_text)
    s = float(scale_factor)
    if base_geom_override is not None:
        base_r0, base_mid_z0, urn_h0 = base_geom_override
    else:
        base_r0, base_mid_z0, urn_h0 = measure_base_geometry(blank_records)

    text_az_deg = (
        float(face_deg)
        if face_deg is not None
        else detect_text_azimuth_deg(blank_records, base_radius_mm=base_r0)
    )

    base_radius_mm = float(base_r0) * s
    base_mid_z_mm = float(base_mid_z0) * s
    urn_height_mm = float(urn_h0) * s
    eff_font_size_mm = _fit_font_size_to_front_arc(
        clean_text, _effective_font_size_for_scale(font_size_mm, s), base_radius_mm
    )

    urn_prev = decimated_blank.copy() if decimated_blank is not None else decimate_records(blank_records, max_tris=45000)
    if blank_center_override is not None:
        b_cx, b_cy, b_cz = blank_center_override
    else:
        bv = blank_records["v"].reshape(-1, 3)
        bmin, bmax = bv.min(axis=0), bv.max(axis=0)
        b_cx, b_cy, b_cz = float(0.5 * (bmin[0] + bmax[0])), float(0.5 * (bmin[1] + bmax[1])), float(0.5 * (bmin[2] + bmax[2]))

    lv = lid_records["v"].reshape(-1, 3)
    lmin, lmax = lv.min(axis=0), lv.max(axis=0)
    l_cx, l_cy, l_cz = float(0.5 * (lmin[0] + lmax[0])), float(0.5 * (lmin[1] + lmax[1])), float(0.5 * (lmin[2] + lmax[2]))

    lid_height_mm = float(lmax[2] - lmin[2]) * s
    tf = compute_text_and_plate_transforms(
        text_az_deg,
        urn_height_mm,
        lid_height_mm,
        base_radius_mm=base_radius_mm,
        base_mid_z_mm=base_mid_z_mm,
    )

    psi = tf["plate_yaw_rad"]
    c_psi, s_psi = math.cos(psi), math.sin(psi)
    rot_plate = np.array([[c_psi, -s_psi, 0.0], [s_psi, c_psi, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)

    uv = urn_prev["v"].copy()
    uv -= np.array([b_cx, b_cy, b_cz], dtype=np.float32)
    if abs(s - 1.0) > 1e-6:
        uv *= np.float32(s)
    uv = uv @ rot_plate.T
    uv += np.array([URN_PLATE_X - 128.0, URN_PLATE_Y - 128.0, urn_height_mm * 0.5], dtype=np.float32)
    urn_prev["v"] = uv
    urn_prev = recompute_normals(urn_prev)
    urn_prev["a"] = TAG_URN

    lid_prev = lid_records.copy()
    lv_p = lid_prev["v"].copy()
    lv_p -= np.array([l_cx, l_cy, l_cz], dtype=np.float32)
    if abs(s - 1.0) > 1e-6:
        lv_p *= np.float32(s)
    lv_p[:, :, 1] = -lv_p[:, :, 1]
    lv_p[:, :, 2] = -lv_p[:, :, 2]
    lv_p += np.array([LID_PLATE_X - 128.0, LID_PLATE_Y - 128.0, lid_height_mm * 0.5], dtype=np.float32)
    lid_prev["v"] = lv_p
    lid_prev = recompute_normals(lid_prev)
    lid_prev["a"] = TAG_LID

    t_verts, t_tris = build_curved_text_shape_mesh(
        text=clean_text,
        font_size_mm=eff_font_size_mm,
        thickness_mm=thickness_mm,
        embed_depth_mm=embed_depth_mm,
        base_radius_mm=base_radius_mm,
    )
    part_mat = tf["part_mat"].astype(np.float32)
    t_urn = (t_verts @ part_mat[:3, :3].T) + part_mat[:3, 3]
    t_plate = (t_urn @ rot_plate.T) + np.array([URN_PLATE_X - 128.0, URN_PLATE_Y - 128.0 - 0.25, urn_height_mm * 0.5], dtype=np.float32)

    text_rec = np.zeros(len(t_tris), dtype=STL_DTYPE)
    text_rec["v"] = t_plate[t_tris]
    text_rec = recompute_normals(text_rec)
    text_rec["a"] = TAG_TEXT

    combined = np.concatenate([urn_prev, lid_prev, text_rec])
    meta = {
        "sample_text": clean_text,
        "face_deg": round(text_az_deg, 2),
        "font_size_mm": eff_font_size_mm,
        "scale_factor": round(s, 5),
        "base_radius_mm": round(base_radius_mm, 2),
        "urn_height_mm": round(urn_height_mm, 2),
        "lid_height_mm": round(lid_height_mm, 2),
        "text_tris": len(t_tris),
    }
    return records_to_stl_bytes(combined, "BAMBU_3MF_PREVIEW"), meta


# ---------------------------------------------------------------- Catalog & Disk/RAM Caching Engine
def _slugify_breed(stem: str) -> tuple[str, str]:
    """Convert `<Breed>_Complete_Blank` into `(breed_id, display_label)`."""
    raw = re.sub(r"_Complete_Blank$", "", stem, flags=re.IGNORECASE)
    breed_id = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_") or "custom_urn"
    species = "Dog Urn" if (breed_id in DOG_BREED_SLUGS or "dog" in breed_id.split("_")) else "Cat Urn"
    label = f"{raw.replace('_', ' ').strip()} {species}"
    return breed_id, label


class Bambu3mfEngine:
    """Manages catalog discovery, fast STL loading, and persistent `.cache/` DEFLATE stream caching."""

    def __init__(self, search_dirs: list[Path] | None = None) -> None:
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.search_dirs = search_dirs if search_dirs is not None else [
            MODELS_DIR,
            PET_URN_CUSTOMIZER_DIR,
            BLANK_GEN_OUTPUT_DIR,
        ]
        self._lock = threading.Lock()
        self._upload_gen: int = 0
        self._cached_key: str | None = None
        self._cached_data: dict[str, Any] | None = None
        self.uploaded_blank: tuple[str, np.ndarray, dict[str, Any]] | None = None
        self.uploaded_lid: tuple[str, np.ndarray] | None = None

    def _ensure_state(self) -> None:
        """Ensure all engine state attributes exist across in-place hot reloads."""
        if not hasattr(self, "_lock") or self._lock is None:
            self._lock = threading.Lock()
        if not hasattr(self, "_upload_gen"):
            self._upload_gen = 0
        if not hasattr(self, "_cached_key"):
            self._cached_key = None
        if not hasattr(self, "_cached_data"):
            self._cached_data = None
        if not hasattr(self, "uploaded_blank"):
            self.uploaded_blank = None
        if not hasattr(self, "uploaded_lid"):
            self.uploaded_lid = None

    def warm_shared_base_async(self) -> None:
        """Warm the one-time Shared Base Template in a background thread if a catalog blank exists."""
        def _worker() -> None:
            try:
                cat = self.scan_catalog()
                for item in cat:
                    p = Path(item["blankPath"])
                    head_b, n_tot = read_stl_header(p)
                    hdr = parse_blank_header(head_b)
                    n_base = int(hdr.get("base_tris", DEFAULT_BASE_TRIS) or DEFAULT_BASE_TRIS)
                    if n_base in KNOWN_BASE_TRIS and n_tot > n_base:
                        with open(p, "rb") as f:
                            f.seek(84 + (n_tot - n_base) * 50)
                            base_rec = np.fromfile(f, dtype=STL_DTYPE, count=n_base)
                        _get_or_build_shared_base_template(base_rec)
                        break
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def scan_catalog(self) -> list[dict[str, Any]]:
        """Discover all `<Breed>_Complete_Blank.stl` + `<Breed>_Lid.stl` pairs with typical breed weight & ash capacity."""
        self._ensure_state()
        seen: dict[str, dict[str, Any]] = {}
        for folder in self.search_dirs:
            if not folder.exists() or not folder.is_dir():
                continue
            for blank_path in sorted(folder.glob("*_Complete_Blank.stl")):
                breed_id, label = _slugify_breed(blank_path.stem)
                if breed_id in seen:
                    continue
                prefix = re.sub(r"_Complete_Blank$", "", blank_path.stem, flags=re.IGNORECASE)
                lid_candidates = [
                    folder / f"{prefix}_Lid.stl",
                    PET_URN_CUSTOMIZER_DIR / f"{prefix}_Lid.stl",
                    MODELS_DIR / f"{prefix}_Lid.stl",
                    PET_URN_CUSTOMIZER_DIR / "Scottish_Fold_Lid.stl",
                ]
                lid_path = next((p for p in lid_candidates if p.is_file()), None)
                if lid_path is None:
                    continue
                try:
                    head_b, n_tris = read_stl_header(blank_path)
                    hdr = parse_blank_header(head_b)
                except Exception:
                    continue
                unscaled_cap_ml = round(float(hdr.get("cap_ml", 450.0)), 1)
                sizing = compute_breed_sizing(unscaled_cap_ml, breed_id)
                seen[breed_id] = {
                    "id": breed_id,
                    "label": label,
                    "breedLabel": sizing["breed_label"],
                    "blankFilename": blank_path.name,
                    "lidFilename": lid_path.name,
                    "blankPath": str(blank_path.resolve()),
                    "lidPath": str(lid_path.resolve()),
                    "sourceDir": folder.name,
                    "unscaledCapacityMl": unscaled_cap_ml,
                    "unscaledCapacityOz": sizing["unscaled_capacity_oz"],
                    "unscaledWeightKg": sizing["unscaled_weight_kg"],
                    "unscaledWeightLbs": sizing["unscaled_weight_lbs"],
                    "typicalWeightKg": sizing["typical_weight_kg"],
                    "typicalWeightLbs": sizing["typical_weight_lbs"],
                    "weightRangeKg": sizing["weight_range_kg"],
                    "weightRangeLbs": sizing["weight_range_lbs"],
                    "capacityMl": sizing["capacity_ml"],
                    "capacityOz": sizing["capacity_oz"],
                    "scaleFactor": sizing["scale_factor"],
                    "scalePercent": sizing["scale_percent"],
                    "faceDeg": round(float(hdr.get("face_deg", -40.0)), 1),
                    "totalTris": n_tris,
                }
        return list(seen.values())

    def set_uploaded(self, role: str, filename: str, raw_bytes: bytes) -> dict[str, Any]:
        """Store an uploaded Blank or Lid STL in memory and measure its useful ash capacity."""
        self._ensure_state()
        hdr_bytes, rec = load_stl_records(raw_bytes)
        hdr_meta = parse_blank_header(hdr_bytes)
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(filename).name) or f"{role}.stl"
        extra_info: dict[str, Any] = {}
        if role == "blank":
            measured_cap = measure_useful_ash_capacity_ml(rec, hdr_meta)
            hdr_meta = {**hdr_meta, "cap_ml": measured_cap}
            sizing = compute_breed_sizing(measured_cap, safe_name)
            extra_info = {
                "unscaledCapacityMl": measured_cap,
                "typicalWeightKg": sizing["typical_weight_kg"],
                "typicalWeightLbs": sizing["typical_weight_lbs"],
                "capacityMl": sizing["capacity_ml"],
                "capacityOz": sizing["capacity_oz"],
                "scalePercent": sizing["scale_percent"],
            }
        with self._lock:
            if role == "blank":
                self.uploaded_blank = (safe_name, rec, hdr_meta)
            elif role == "lid":
                self.uploaded_lid = (safe_name, rec)
            else:
                raise Bambu3mfError("Upload role must be 'blank' or 'lid'.")
            self._upload_gen += 1
            self._cached_key = None
            self._cached_data = None
        return {
            "role": role,
            "filename": safe_name,
            "tris": len(rec),
            "headerMeta": hdr_meta,
            **extra_info,
        }

    def _load_entry(self, breed_id: str) -> dict[str, Any]:
        """Load and cache Blank + Lid records, useful ash capacity, and preview geometry for `breed_id`."""
        self._ensure_state()
        blank_path_obj: Path | None = None
        current_cache_tag: str | None = None
        spec: dict[str, Any] | None = None

        if breed_id != "uploaded":
            catalog = {item["id"]: item for item in self.scan_catalog()}
            if breed_id not in catalog:
                raise Bambu3mfError(f"Breed '{breed_id}' not found in catalog.")
            spec = catalog[breed_id]
            blank_path_obj = Path(spec["blankPath"])
            if blank_path_obj.is_file():
                st = blank_path_obj.stat()
                current_cache_tag = f"{breed_id}_{st.st_size}_{st.st_mtime_ns}"

        with self._lock:
            if self._cached_key == breed_id and self._cached_data is not None:
                if "unscaled_capacity_ml" in self._cached_data:
                    if breed_id == "uploaded" or self._cached_data.get("cache_tag") == current_cache_tag:
                        return self._cached_data
            gen_snapshot = self._upload_gen
            up_blank = self.uploaded_blank
            up_lid = self.uploaded_lid

        if breed_id == "uploaded":
            if up_blank is None:
                raise Bambu3mfError("Please upload a Complete Blank STL first.")
            blank_name, blank_rec, hdr_meta = up_blank
            if up_lid is not None:
                lid_name, lid_rec = up_lid
            else:
                catalog_list = self.scan_catalog()
                if catalog_list:
                    _, lid_rec = load_stl_records(Path(catalog_list[0]["lidPath"]))
                    lid_name = catalog_list[0]["lidFilename"]
                else:
                    lid_m = m3d.Manifold.cylinder(height=8.78, radius_low=32.306, radius_high=32.306, circular_segments=32).translate([128.0, 128.0, 0.0])
                    lid_rec = manifold_to_records(lid_m)
                    lid_name = "Uploaded_Lid.stl"
            breed_lookup_name = blank_name
        else:
            assert spec is not None and blank_path_obj is not None
            blank_name = spec["blankFilename"]
            lid_name = spec["lidFilename"]
            hdr_bytes, blank_rec = load_stl_records(blank_path_obj)
            hdr_meta = parse_blank_header(hdr_bytes)
            _, lid_rec = load_stl_records(Path(spec["lidPath"]))
            breed_lookup_name = breed_id

        unscaled_cap_ml = measure_useful_ash_capacity_ml(blank_rec, hdr_meta)
        n_base_tris = _detect_blank_base_tris(blank_rec, hdr_meta)
        base_r, base_mid_z, urn_h = measure_base_geometry(blank_rec, hdr_meta)
        face_deg = detect_text_azimuth_deg(blank_rec, hdr_meta, base_radius_mm=base_r)
        if n_base_tris in KNOWN_BASE_TRIS and 0 < n_base_tris < len(blank_rec) and abs(base_r - DEFAULT_BASE_RADIUS_MM) < 0.2:
            b_center = (128.0, 128.0, 0.5 * urn_h)
        else:
            bv = blank_rec["v"].reshape(-1, 3)
            bmin, bmax = bv.min(axis=0), bv.max(axis=0)
            b_center = (
                float(0.5 * (bmin[0] + bmax[0])),
                float(0.5 * (bmin[1] + bmax[1])),
                float(0.5 * (bmin[2] + bmax[2])),
            )
        decimated = decimate_records(blank_rec, max_tris=45000)

        cache_tag = None
        if blank_path_obj is not None and blank_path_obj.is_file():
            st = blank_path_obj.stat()
            cache_tag = f"{breed_id}_{st.st_size}_{st.st_mtime_ns}"

        entry: dict[str, Any] = {
            "breed_id": breed_id,
            "breed_lookup_name": breed_lookup_name,
            "unscaled_capacity_ml": unscaled_cap_ml,
            "n_base_tris": n_base_tris,
            "cache_tag": cache_tag,
            "blank_filename": blank_name,
            "lid_filename": lid_name,
            "blank_records": blank_rec,
            "lid_records": lid_rec,
            "face_deg": face_deg,
            "base_geom": (base_r, base_mid_z, urn_h),
            "blank_center": b_center,
            "decimated_blank": decimated,
            "deflate_by_scale": {},
            "pre_dedup_body": None,
            "lid_by_scale": {},
            "xml_lock": threading.Lock(),
        }

        with self._lock:
            if breed_id != "uploaded" or self._upload_gen == gen_snapshot:
                self._cached_key = breed_id
                self._cached_data = entry

        return entry

    @staticmethod
    def _ensure_deflate_cached(
        entry: dict[str, Any],
        scale_factor: float = 1.0,
    ) -> tuple[tuple[bytes, int, int], tuple[float, float, float], bytes, tuple[float, float, float]]:
        s = float(scale_factor)
        s_tag = f"{s:.5f}"
        with entry["xml_lock"]:
            deflate_map = entry.setdefault("deflate_by_scale", {})
            lid_map = entry.setdefault("lid_by_scale", {})

            if s_tag not in deflate_map:
                cache_tag = entry.get("cache_tag")
                zpath = CACHE_DIR / f"blank_{cache_tag}_s{s_tag}.zbin" if cache_tag else None
                mpath = CACHE_DIR / f"blank_{cache_tag}_s{s_tag}.json" if cache_tag else None

                # Backwards compatibility with unscaled v1 cache files when scale == 1.0
                if abs(s - 1.0) < 1e-5 and cache_tag and (zpath is None or not zpath.is_file()):
                    z_v1 = CACHE_DIR / f"blank_{cache_tag}.zbin"
                    m_v1 = CACHE_DIR / f"blank_{cache_tag}.json"
                    if z_v1.is_file() and m_v1.is_file():
                        zpath, mpath = z_v1, m_v1

                loaded_tuple = None
                if zpath is not None and mpath is not None and zpath.is_file() and mpath.is_file():
                    try:
                        mdata = json.loads(mpath.read_text("utf-8"))
                        loaded_tuple = (
                            (zpath.read_bytes(), int(mdata["crc"]), int(mdata["uncomp_len"])),
                            tuple(mdata["blank_center"]),
                        )
                    except Exception:
                        loaded_tuple = None

                if loaded_tuple is None:
                    blank_rec = entry["blank_records"]
                    n_base_tris = int(entry.get("n_base_tris", 0) or _detect_blank_base_tris(blank_rec))
                    if entry.get("pre_dedup_body") is None and 0 < n_base_tris < len(blank_rec) and n_base_tris in KNOWN_BASE_TRIS:
                        shared = _get_or_build_shared_base_template(blank_rec[-n_base_tris:])
                        n_body = len(blank_rec) - n_base_tris
                        body_v_raw = np.ascontiguousarray(blank_rec["v"][:n_body].reshape(-1, 3), dtype=np.float32).copy()
                        z_max0 = float(body_v_raw[:, 2].max())
                        body_v_raw[:, 0] -= 128.0
                        body_v_raw[:, 1] -= 128.0
                        uniq_body_v0, body_tris = _dedup_vertices_spatial(body_v_raw)
                        body_tris = body_tris + int(shared["num_base_verts"])
                        body_tri_bytes = (
                            "\n".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in body_tris.tolist())
                            + "\n"
                        ).encode("ascii")
                        c_part3, crc3, len3 = parallel_compress_deflate(
                            [body_tri_bytes, _OBJ3_CLOSE],
                            level=DEFLATE_LEVEL,
                            finish_last=False,
                        )
                        entry["pre_dedup_body"] = {
                            "uniq_body_v0": uniq_body_v0,
                            "z_max0": z_max0,
                            "c_part3": c_part3,
                            "crc3": crc3,
                            "len3": len3,
                        }

                    comp, crc, ulen, b_center, _ = build_compressed_blank_object3(
                        blank_rec,
                        scale_factor=s,
                        pre_dedup_body=entry.get("pre_dedup_body"),
                        n_base_tris=n_base_tris,
                    )
                    loaded_tuple = ((comp, crc, ulen), b_center)
                    if cache_tag:
                        out_z = CACHE_DIR / f"blank_{cache_tag}_s{s_tag}.zbin"
                        out_m = CACHE_DIR / f"blank_{cache_tag}_s{s_tag}.json"
                        try:
                            out_z.write_bytes(comp)
                            out_m.write_text(
                                json.dumps({"crc": crc, "uncomp_len": ulen, "blank_center": list(b_center)}),
                                encoding="utf-8",
                            )
                        except OSError:
                            pass

                deflate_map[s_tag] = loaded_tuple

            if s_tag not in lid_map:
                if "lid_dedup0" not in entry:
                    entry["lid_dedup0"] = deduplicate_stl_records(entry["lid_records"])
                l_verts0, l_tris, l_center0, _ = entry["lid_dedup0"]
                l_verts = (l_verts0 * np.float32(s)).astype(np.float32) if abs(s - 1.0) > 1e-6 else l_verts0
                l_center = (float(l_center0[0]), float(l_center0[1]), float(l_center0[2]) * s)
                l_obj = format_object_xml_block(
                    object_id=1,
                    uuid_str="000b0000-81cb-4c03-9d28-80fed5dfa1dc",
                    obj_type="model",
                    verts=l_verts,
                    tris=l_tris,
                )
                lid_map[s_tag] = (_wrap_model_xml(l_obj), l_center)

            b_deflate, b_center = deflate_map[s_tag]
            l_xml, l_center = lid_map[s_tag]
            return b_deflate, b_center, l_xml, l_center

    def build_preview(
        self,
        breed_id: str,
        sample_text: str = DEFAULT_SAMPLE_TEXT,
        font_size_mm: float = DEFAULT_FONT_SIZE_MM,
        thickness_mm: float = DEFAULT_THICKNESS_MM,
        embed_depth_mm: float = DEFAULT_EMBED_DEPTH_MM,
        target_weight_kg: float | None = None,
    ) -> tuple[bytes, dict[str, Any]]:
        entry = self._load_entry(breed_id)
        sizing = compute_breed_sizing(
            entry["unscaled_capacity_ml"],
            entry["breed_lookup_name"],
            target_weight_kg=target_weight_kg,
        )
        scale_factor = float(sizing["scale_factor"])
        stl_bytes, meta = build_preview_stl_from_records(
            blank_records=entry["blank_records"],
            lid_records=entry["lid_records"],
            sample_text=sample_text,
            face_deg=entry["face_deg"],
            font_size_mm=font_size_mm,
            thickness_mm=thickness_mm,
            embed_depth_mm=embed_depth_mm,
            scale_factor=scale_factor,
            decimated_blank=entry["decimated_blank"],
            blank_center_override=entry["blank_center"],
            base_geom_override=entry["base_geom"],
        )
        prefix = re.sub(r"(_Complete_Blank)?\.stl$", "", entry["blank_filename"], flags=re.IGNORECASE)
        meta.update(sizing)
        meta["blank_filename"] = entry["blank_filename"]
        meta["lid_filename"] = entry["lid_filename"]
        meta["output_filename"] = format_export_3mf_filename(
            prefix, sizing["weight_kg"], sizing["capacity_ml"]
        )
        return stl_bytes, meta

    def generate_3mf(
        self,
        breed_id: str,
        sample_text: str = DEFAULT_SAMPLE_TEXT,
        font_size_mm: float = DEFAULT_FONT_SIZE_MM,
        thickness_mm: float = DEFAULT_THICKNESS_MM,
        embed_depth_mm: float = DEFAULT_EMBED_DEPTH_MM,
        target_weight_kg: float | None = None,
    ) -> tuple[bytes, str, dict[str, Any]]:
        entry = self._load_entry(breed_id)
        sizing = compute_breed_sizing(
            entry["unscaled_capacity_ml"],
            entry["breed_lookup_name"],
            target_weight_kg=target_weight_kg,
        )
        scale_factor = float(sizing["scale_factor"])
        b_deflate, b_center, l_xml, l_center = self._ensure_deflate_cached(entry, scale_factor=scale_factor)
        archive_bytes, meta = generate_bambu_3mf_from_records(
            blank_records=entry["blank_records"],
            lid_records=entry["lid_records"],
            blank_filename=entry["blank_filename"],
            lid_filename=entry["lid_filename"],
            sample_text=sample_text,
            face_deg=entry["face_deg"],
            font_size_mm=font_size_mm,
            thickness_mm=thickness_mm,
            embed_depth_mm=embed_depth_mm,
            scale_factor=scale_factor,
            cached_blank_deflate=b_deflate,
            cached_blank_center=b_center,
            cached_lid_model_xml=l_xml,
            cached_lid_center=l_center,
            base_geom_override=entry["base_geom"],
        )
        prefix = re.sub(r"(_Complete_Blank)?\.stl$", "", entry["blank_filename"], flags=re.IGNORECASE)
        out_filename = format_export_3mf_filename(
            prefix, sizing["weight_kg"], sizing["capacity_ml"]
        )
        meta.update(sizing)
        meta["output_filename"] = out_filename
        return archive_bytes, out_filename, meta


_ENGINE: Bambu3mfEngine | None = None
_ENGINE_LOCK = threading.Lock()


def get_engine() -> Bambu3mfEngine:
    """Return or initialize the singleton `Bambu3mfEngine`."""
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            _ENGINE = Bambu3mfEngine()
            _ENGINE.warm_shared_base_async()
        else:
            _ENGINE._ensure_state()
        return _ENGINE


# ---------------------------------------------------------------- CLI Entrypoint
def main() -> None:
    parser = argparse.ArgumentParser(description="Generate an editable Bambu Studio .3mf file for a Pet Urn Blank.")
    parser.add_argument("--breed", default="scottish_fold", help="Breed ID from catalog (default: scottish_fold)")
    parser.add_argument("--text", default=DEFAULT_SAMPLE_TEXT, help="Sample text for text_shape (default: Cleo)")
    parser.add_argument("--weight-kg", type=float, default=None, help="Override target pet weight in kg (default: typical breed weight)")
    parser.add_argument("--out", default="", help="Output .3mf file path")
    args = parser.parse_args()

    eng = get_engine()
    data, fname, meta = eng.generate_3mf(
        breed_id=args.breed,
        sample_text=args.text,
        target_weight_kg=args.weight_kg,
    )
    out_path = Path(args.out) if args.out else (WORKSPACE_DIR / "output" / fname)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)
    print(
        f"Saved {out_path} ({len(data) / 1e6:.2f} MB) | "
        f"weight={meta['weight_kg']}kg ({meta['weight_lbs']}lbs) | "
        f"capacity={meta['capacity_ml']}mL ({meta['capacity_oz']}floz) | "
        f"scale={meta['scale_percent']}% | text_shape='{meta['sample_text']}'"
    )


if __name__ == "__main__":
    main()
