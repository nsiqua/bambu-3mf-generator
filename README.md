# Pet Urn Bambu 3MF Generator (`bambu-3mf-generator`)

Standalone local 3D web studio (`http://127.0.0.1:8002`) and CLI that creates **1-click editable Bambu Studio `.3mf` project files** (ready for MakerWorld) with a pre-positioned, curved **`text_shape`** (`Surround surface` + `Cut` / `negative_part`) on the front base of any Pet Urn Blank alongside its matching Screw-Cover Lid.

## Features
- **1-Click Editable Bambu `.3mf` Generation:** Produces a native Bambu Studio `.3mf` archive containing:
  - `<Breed>_Lid.stl` (oriented flat on the build plate beside the urn)
  - `<Breed>_Complete_Blank.stl` (oriented facing the front of the build plate)
  - Editable **`text_shape`** negative part (`Arial`, `12.0 mm`, `Thickness 2.00 mm`, `Embedded depth 0.00 mm`, `Surround surface`, `Cut`) attached to the front of the circular base directly under the pet's face.
  - Pre-configured **Bambu Lab A1** print profile (`0.08mm Extra Fine @BBL A1`, `15%` Sparse Infill, `2` Wall Loops, `Textured PEI Plate`).
- **Auto-Discovery Catalog:** Automatically finds all `<Breed>_Complete_Blank.stl` + `<Breed>_Lid.stl` pairs from `bambu-3mf-generator/models/`, `pet-urn-customizer/`, and `blank-generator/output/`, plus supports manual drag-and-drop STL uploads.
- **Connected to `blank-generator`:** One-click **"Send to 3MF Generator"** button inside `blank-generator` deploys newly hollowed blanks and lids straight into `bambu-3mf-generator/models/`.
- **Interactive 3D Build Plate Preview:** Live Three.js 256 × 256 mm Bambu Textured PEI Plate preview showing the Urn, Lid, and curved 3D `text_shape` before downloading.

## Quick Start
```powershell
# Install dependencies
pip install -r requirements.txt

# Launch the Web UI (http://localhost:8002)
python server.py

# Or generate an editable .3mf from the command line
python bambu_3mf.py --breed scottish_fold --text "Cleo" --out "./output/Scottish_Fold_Complete_Blank_and_Lid.3mf"
```

## Running Tests
```powershell
python -m unittest discover -s tests -v
```
