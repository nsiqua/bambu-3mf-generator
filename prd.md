# Product Requirements Document (`prd.md`)

> **Product Name:** Pet Urn Bambu 3MF Generator (`bambu-3mf-generator`)  
> **Document Version:** 1.0 (MVP)  
> **Date:** 2026-11-21  
> **Status:** Active MVP

---

## 1. Overview & Vision
**Pet Urn Bambu 3MF Generator** is a standalone local web studio and CLI that produces **1-click editable Bambu Studio `.3mf` project files** (ready for uploading to MakerWorld) from any `<Breed>_Complete_Blank.stl` and `<Breed>_Lid.stl` pair.

Instead of manually importing the Blank and Lid STLs into Bambu Studio, rotating the urn to face the front of the plate, positioning the lid beside it, opening the **`Ta` (Text Shape)** tool, setting `Arial`, `12.0 mm`, `Thickness 2.00 mm`, `Embedded depth 0.00 mm`, `Surround surface`, and `Cut` (`negative_part`), and waiting for Bambu Studio to export the `.3mf`, this application generates a 100% native, editable Bambu Studio `.3mf` file in a single click.

When opened in Bambu Studio (or downloaded by a MakerWorld user):
- **Plate 1** contains `<Breed>_Lid.stl` and `<Breed>_Complete_Blank.stl` side-by-side on a **Bambu Textured PEI Plate** with `15%` Sparse Infill and `2` Wall Loops (`0.08mm Extra Fine @BBL A1`).
- Under `<Breed>_Complete_Blank.stl` in the **Objects** tree, a child **`text_shape`** negative part (`Cut`) is attached at the predefined front-of-base position directly under the pet's face.
- Selecting `text_shape` and clicking **`Ta`** opens Bambu Studio's native Text Shape gizmo with the sample text (e.g., `"Cleo"`), `Arial`, `12.0 mm`, `Surround surface`, and `Cut` pre-populated and ready for live editing.

---

## 2. Target Users & Workflow Integration
- **MakerWorld Publisher (Primary User):** Selects any breed blank from the auto-discovered catalog (or sends a newly created blank directly from `blank-generator` via **"Send to 3MF Generator"**), types the sample text (e.g., `"Cleo"`), previews the plate in 3D, and downloads the editable `.3mf` file with a single click.
- **Upstream Producer (`blank-generator` on `:8001`):** Includes a **"Send to 3MF Generator"** button (`/api/deploy-to-3mf-generator`) that exports both `<Breed>_Complete_Blank.stl` and `<Breed>_Lid.stl` into `bambu-3mf-generator/models/` and links to `http://localhost:8002`.
- **Sibling Catalog (`pet-urn-customizer` & `blank-generator/output`):** Automatically scanned so all existing breed blanks and lids are immediately available without duplicating files.

---

## 3. Core Functional Requirements

### 3.1 Auto-Discovery Catalog & Drag-and-Drop Upload
- Automatically discovers `<Breed>_Complete_Blank.stl` and matching `<Breed>_Lid.stl` pairs across:
  1. `bambu-3mf-generator/models/` (files deployed from `blank-generator` or uploaded locally)
  2. `pet-urn-customizer/` (all existing cat breed blanks and lids)
  3. `blank-generator/output/`
- Supports manual drag-and-drop upload of custom Blank `.stl` and Lid `.stl` files via the browser UI.

### 3.2 Predefined Front-of-Base `text_shape` Placement & Golden `.3mf` Schema
- Reads `face_deg` from the `BLANKv1` STL header (or detects facial symmetry from ear tips and muzzle protrusion) so the urn is automatically rotated on Plate 1 to face the front (`-Y`) of the Bambu build plate.
- Places the Urn at `(168.05, 119.67, H/2)` and the Lid at `(77.18, 118.57, H_lid/2)` matching the golden Scottish Fold reference `.3mf`.
- Generates the curved 3D `text_shape` mesh for the sample text (`font_name="Arial"`, `font_size="12"`, `thickness="2"`, `embeded_depth="0"`, `surface_type="1"` / `Surround surface`) wrapped to the outer base radius (`R ≈ 49.76 mm`) at the vertical center of the base wall (`Z ≈ 6.04 mm` above the plate).
- Populates `Metadata/model_settings.config` with `<part id="4" subtype="negative_part">` and the exact `<text_info ... />` attributes required by `bbs_3mf.cpp` and `GLGizmoText.cpp`.

### 3.3 Interactive 3D Build Plate Preview (`index.html`)
- Z-up Three.js viewport rendering the 256 × 256 mm Bambu Textured PEI Plate grid, the front-facing Urn, the Lid beside it, and the highlighted curved 3D `text_shape` object on the front of the base.
- Live update of the 3D `text_shape` preview whenever the sample text or breed selection changes.

### 3.4 Fast 1-Click `.3mf` Packaging
- Vectorized vertex deduplication and XML mesh serialization (`3D/Objects/object_11.model` and `3D/Objects/object_12.model`), plus in-memory caching of serialized blank mesh XML chunks so repeated `.3mf` exports with different sample text complete in **< 2 seconds**.

---

## 4. HTTP API Contract (`server.py` on `:8002`)
| Endpoint | Method | Description |
|---|---|---|
| `/` | `GET` | Serves `index.html`. |
| `/api/status` | `GET` | Server readiness, catalog count, defaults, and active model info. |
| `/api/catalog` | `GET` | Lists all discovered `<Breed>_Complete_Blank.stl` + `<Breed>_Lid.stl` pairs. |
| `/api/upload?role=blank\|lid` | `POST` | Binary STL upload (`application/octet-stream`, `X-Filename` header). |
| `/api/preview` | `POST` | Returns fast tagged binary STL preview (`TAG_URN=1`, `TAG_LID=2`, `TAG_TEXT=3`) + placement metadata headers. |
| `/api/generate-3mf` | `POST` | Generates and streams the editable Bambu Studio `.3mf` archive (`application/vnd.ms-package.3dmanufacturing-3dmodel+xml`). |
