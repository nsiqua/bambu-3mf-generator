# Agent Guidelines (`agent.md`)

> **Project:** Pet Urn Bambu 3MF Generator (`bambu-3mf-generator`)  
> **Stack:** Python 3.10+ (`numpy`, `trimesh`, `manifold3d`, `matplotlib`, `fonttools`), Vanilla JS + Three.js (`0.170.0`), Standard Library HTTP Server (`127.0.0.1:8002`).

---

## 1. Codebase Map
| File | Role | Key Responsibilities |
|---|---|---|
| `bambu_3mf.py` | Core 3MF & `text_shape` Engine | Scans breed Blank + Lid pairs across `models/`, `pet-urn-customizer/`, and `blank-generator/output/`; parses `BLANKv1` headers and detects facial symmetry; generates curved 3D `text_shape` meshes (`Surround surface`, `Arial`, `12.0 mm`, `2.0 mm` thickness); builds tagged 3D plate previews; and packages 100% Bambu Studio-compatible `.3mf` archives with `<text_info>` and `<part subtype="negative_part">`. |
| `server.py` | Local HTTP Server (`:8002`) | Serves `index.html`, `/api/status`, `/api/catalog`, `/api/upload`, `/api/preview`, and `/api/generate-3mf` with hot-reload of `bambu_3mf.py` while preserving cached `_ENGINE`. |
| `index.html` | Single-Page 3D Studio | Dark-mode UI with Breed Selector, Sample Text input (default `"Cleo"`), drag-and-drop Blank/Lid STL upload, live Bambu `text_shape` parameter badges, Three.js 256×256 mm Bambu Textured PEI Plate preview, and 1-Click **Generate Editable Bambu .3mf** button. |
| `tests/test_bambu_3mf.py` | Automated Test Suite | Unit and HTTP API integration tests verifying catalog discovery, curved `text_shape` generation, 3MF ZIP structure, `Metadata/model_settings.config` `<text_info>` schema, `3D/3dmodel.model` transforms, preview tagging, and security validation. |

---

## 2. Critical Technical Invariants (DO NOT BREAK)

### 2.1 Native Bambu Studio `.3mf` & `<text_info>` Schema Compatibility
- Inside `Metadata/model_settings.config`, the Lid is `<object id="2">` (`part id="1" subtype="normal_part"`) and the Blank Urn is `<object id="5">` containing:
  1. `<part id="3" subtype="normal_part">`: The untouched Complete Blank mesh.
  2. `<part id="4" subtype="negative_part">`: Named `"text_shape"`, carrying a 4x4 row-major orthonormal `matrix` positioning the text on the front base wall (`R ≈ 49.76 mm`, `Z_plate ≈ 6.038 mm`) directly under the pet's face (`face_deg`), and a `<text_info ... />` element with:
     `text`, `font_name="Arial"`, `font_version="2.8"`, `style_name="Recommend"`, `boldness="0"`, `skew="0"`, `font_index="-1"`, `font_size="12"`, `thickness="2"`, `embeded_depth="0"`, `rotate_angle="0"`, `text_gap="0"`, `horizontal="center"`, `vertical="middle"`, `bold="0"`, `italic="0"`, `surface_type="1"`, `hit_mesh="0"`, `hit_position="0 0 0"`, `hit_normal="0 0 0"`.
- Inside `3D/3dmodel.model`:
  - `<object id="5">` contains two `<component>` nodes pointing to `/3D/Objects/object_12.model`: `objectid="3"` (identity transform) and `objectid="4"` (the 3MF 3x4 column-major transform matching `<part id="4">`'s 4x4 matrix).
  - `<build>` places `<item objectid="2">` (Lid) at `(77.17834, 118.574852, H_lid/2)` and rotates `<item objectid="5">` (Urn) around Z so the pet's face and `text_shape` point straight toward the Front (`-Y`, `-90°`) of the build plate at `(168.050335, 119.667607, H_urn/2)`.

### 2.2 Centering of 3MF Object Meshes
- Bambu Studio centers each imported STL object's local coordinate frame around `(0, 0, 0)` by subtracting its bounding-box center `source_offset = (cx, cy, cz)` (typically `(128, 128, H/2)`).
- Always subtract the mesh's bounding-box center from vertices written to `3D/Objects/object_11.model` and `3D/Objects/object_12.model` (`object id="3"`), and record that center in `source_offset_x`, `source_offset_y`, `source_offset_z`.

### 2.3 Immutability, Performance & Large Binary File Hygiene
- Never mutate cached numpy arrays in place; always return new copies from transform helpers.
- Never use `np.savetxt` on millions of vertices/triangles or spawn background Python loops during `/api/preview` that contend on the GIL. Always use `_dedup_vertices_spatial`, `_get_or_build_shared_base_template`, `parallel_compress_deflate`, and `write_precompressed_zip_entry`.
- Never commit `*.stl`, `*.3mf`, or `.cache/` files. Keep `models/`, `output/`, and `.cache/` git-ignored.

---

## 3. Development & Verification Commands
```powershell
# Run unit & integration test suite
python -m unittest discover -s "c:\Users\Kasutaja\.gemini\antigravity\scratch\bambu-3mf-generator\tests" -v

# Start local Web UI on http://127.0.0.1:8002
python server.py

# CLI 1-click 3MF generation
python bambu_3mf.py --breed scottish_fold --text "Cleo" --out "Scottish_Fold_Cleo.3mf"
```
