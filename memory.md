# Project Memory (`memory.md`)

> **Project:** Pet Urn Bambu 3MF Generator (`bambu-3mf-generator`)  
> **Last Updated:** 2026-11-21

---

## 1. Golden Reference `.3mf` Findings (`Scottich_Fold_Complete_Blank and Lid.3mf`)
- **Application Version:** `BambuStudio-02.09.01.70` (`BambuStudio:3mfVersion = 1`).
- **Print Profile (`Metadata/project_settings.config`):**
  - Printer: `Bambu Lab A1 0.4 nozzle`
  - Process: `0.08mm Extra Fine @BBL A1`
  - Sparse Infill Density: `15%`
  - Wall Loops: `2`
  - Bed Type: `Textured PEI Plate` (`256 × 256 mm`)
- **Object Layout on Plate 1:**
  - **Object 2 (`<Breed>_Lid.stl`):**
    - Centered in local space by subtracting `source_offset = (128, 128, H_lid / 2)` (`4.39 mm`).
    - Placed on build plate via `<item objectid="2" transform="1 0 0 0 -1 1.2246468e-16 0 -1.2246468e-16 -1 77.1783401 118.574852 4.38999987" printable="1"/>` (flipped upside down so flat top of lid sits on the PEI plate!).
  - **Object 5 (`<Breed>_Complete_Blank.stl`):**
    - **Part 3 (`normal_part`):** Complete Blank mesh centered in local space by subtracting `source_offset = (128, 128, H_urn / 2)` (`74.7380447 mm` for Scottish Fold).
    - **Part 4 (`negative_part`, `name="text_shape"`):**
      - Local `text_shape` coordinates:
        - `+X`: Horizontal text reading direction (left-to-right), centered at `x = 0`.
        - `+Y`: Vertical letter height direction, centered at `y = 0`, scaled directly by TrueType `font_size / unitsPerEm` (`12.0 / 2048` in `arial.ttf`, giving `8.8828 mm` height for `"Cleo"`).
        - `+Z`: Outward surface normal direction. At `x = 0`, outer face is at `z ≈ +0.10 mm` and inner cut face is at `z ≈ -1.90 mm` (`thickness = 2.0 mm`, `embeded_depth = 0.0 mm`), curving in `-Z` with radius `R_base ≈ 49.7609 mm` via $\Delta z(x) = \sqrt{R^2 - x^2} - R$.
      - Local-to-Urn 4x4 row-major matrix in `Metadata/model_settings.config` at front azimuth $\phi$ (in the Urn's local XY frame):
        $$R = \begin{bmatrix} -\sin\phi & 0 & \cos\phi \\ \cos\phi & 0 & \sin\phi \\ 0 & 1 & 0 \end{bmatrix}, \quad T = \begin{bmatrix} R_{\text{base}}\cos\phi \\ R_{\text{base}}\sin\phi \\ z_{\text{base\_mid}} - \frac{H_{\text{urn}}}{2} \end{bmatrix}$$
        where $R_{\text{base}} = 49.7609\text{ mm}$ and $z_{\text{base\_mid}} = 6.037605\text{ mm}$ above the build plate (`Z = 0`).
      - In `3D/3dmodel.model`, `<component objectid="4" transform="..."/>` stores the same transform in 3MF's 12-float format (`m00 m10 m20 m01 m11 m21 m02 m12 m22 tx ty tz`):
        `(-sin(phi), cos(phi), 0,  0, 0, 1,  cos(phi), sin(phi), 0,  Tx, Ty, Tz)`.
      - In `3D/3dmodel.model`, `<item objectid="5" transform="..."/>` rotates the Urn around Z by $\psi = -90^\circ - \phi$ so the pet's face and `text_shape` point toward $-Y$ (the front of the Bambu build plate) and translates to `(168.050335, 119.667607, H_urn / 2)`.

---

## 2. Performance & File Size Optimization Architecture
- **Why Naive 3MF Export Was 140 MB and 65–256 Seconds:**
  1. Sorting vertices by a 64-bit hash (`np.unique(h64)`) without restoring spatial STL encounter order (`np.argsort(first_idx)`) scrambled both `<vertex>` coordinates and `<triangle v1="..." v2="..." v3="..."/>` indices into pseudorandom order, destroying LZ77 sliding-window compression and bloating the file from `~64 MB` to `~140 MB` (especially when combined with `compresslevel=1`).
  2. `np.savetxt` is a pure-Python `for` loop (`8.66M` iterations per model), and spawning background `np.savetxt` threads during `/api/preview` caused severe Python GIL contention when switching breeds (stretching 65s into 256s).
  3. Every `<Breed>_Complete_Blank.stl` (`~5.6M–5.8M` triangles) contains `3,679,726` identical `Base with Screw2.stl` triangles (`66%` of the file).
- **Zero-Quality-Loss Solution (`bambu_3mf.py`):**
  1. **Spatial Order Restoration (`_dedup_vertices_spatial`):** Restores first-appearance STL vertex order (`np.argsort(first_idx)`), shrinking level-6 compressed `.3mf` output back to **`60–65 MB`** (matching Bambu Studio's manual `.3mf` size).
  2. **Shared Base Template (`.cache/shared_base_v1.npz` + `shared_base_tris_v1.zbin`):** Places the `1,839,861` unique Base vertices first (`0 .. 1,839,860`) so the `3,679,726` Base `<triangle>` lines (`165 MB` XML -> `20.01 MB` level-6 DEFLATE stream) are invariant across all breeds and pre-compressed once. Base vertex Z coordinates (`7,784` unique Z levels) are updated for any breed height via a 9-byte NumPy LUT in **`45 ms`**.
  3. **8-Thread Parallel Level-6 DEFLATE + GF(2) `crc32_combine` + Disk `.cache/`:** Cold-cache breeds build in **`~8–9 seconds`** (down from 65–256s), and cached breeds export with any new sample text in **`~0.45 seconds`** with zero re-compression of the blank mesh.

---

## 3. Sibling Workspace Integration
- `bambu-3mf-generator` runs on `http://127.0.0.1:8002`.
- `blank-generator` (`http://127.0.0.1:8001`) exposes `POST /api/deploy-to-3mf-generator` and a **"Send to 3MF Generator"** button in its UI, writing `<Breed>_Complete_Blank.stl` and `<Breed>_Lid.stl` directly into `bambu-3mf-generator/models/`.

---

## 4. Breed Typical Weight, Useful Ash Capacity Measurement & Conforming 3D Scaling
- **Direct 3D Mesh Useful Ash Capacity Measurement (`measure_useful_ash_capacity_ml`):**
  - Computes the exact interior cavity volume (`mL = cm^3`) directly from the 3D hollowed body triangles using the Divergence Theorem (`sv = np.einsum("ij,ij->i", v_rel[:, 0], np.cross(v_rel[:, 1], v_rel[:, 2])) / 6000.0; csum = np.cumsum(sv); measured = float(csum.max() - csum[-1])`), matching the `BLANKv1` header `cap_ml` to `0.0 mL` across all 8 catalog breeds and working seamlessly on arbitrary uploaded Blank STLs without a `BLANKv1` header.
- **Breed Typical Weight Database & Upgraded Base (`BREED_TYPICAL_WEIGHTS` & `KNOWN_BASE_TRIS`):**
  - Supports `1.0–75.0 kg` across all 30 catalog breeds (15 Cat + 15 Dog, including `dachshund: 9.5 kg`, `poodle: 23.0 kg`, `rottweiler: 48.0 kg`, `cane_corso: 47.0 kg`), with longest-key substring fallback.
  - `_detect_blank_base_tris` and `_get_or_build_shared_base_template` support both the upgraded `45°`-beveled self-supporting Base (`3,684,056` tris, `.cache/shared_base_v3_3684056.*`) and legacy blanks (`3,679,726` tris), reading `BLANKv1` `cap_ml` first so above-lid usable ash volume matches `blank-generator` and `pet-urn-customizer`.
- **Conforming 3D Scaling (`compute_breed_sizing`):**
  - Uniformly scales the Urn Blank (`object_12.model`), matching Screw Lid (`object_11.model`), and curved `text_shape` wrap radius/mid-height by $s = (V_{\text{target}} / V_{\text{unscaled}})^{1/3}$, clamping `font_size_mm` proportionally when $s < 1.0$ so the letters stay centered inside the scaled base band.
  - Because triangle connectivity (`v1, v2, v3`) is invariant under vertex scaling, all `3,679,726` base `<triangle>` lines (`shared_base_tris_v1.zbin`) and all `~2M` body `<triangle>` lines are pre-compressed once and reused across every weight/scale factor, and scale-specific streams are persisted in `.cache/blank_{cache_tag}_s{scale:.5f}.zbin`.
- **Dual-Unit EU & US Export Filename (`format_export_3mf_filename`):**
  - Every exported `.3mf` includes both European (`kg`, `mL`) and American (`lbs`, `floz`) weight and ash capacity in the filename:
    `<Breed>_<W>kg_<W>lbs_<V>mL_<V>floz_Complete_Blank_and_Lid.3mf`
    (e.g., `Scottish_Fold_4.5kg_9.9lbs_198mL_6.7floz_Complete_Blank_and_Lid.3mf`).
