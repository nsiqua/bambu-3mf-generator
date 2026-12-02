"""Unit and HTTP API integration tests for Pet Urn Bambu 3MF Generator (`bambu-3mf-generator`)."""
from __future__ import annotations

import http.client
import io
import json
import math
import struct
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import manifold3d as m3d
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bambu_3mf
import server


def _make_synthetic_blank_and_lid() -> tuple[np.ndarray, np.ndarray, bytes, bytes]:
    """Create lightweight manifold synthetic Blank (with BLANKv1 header) and Lid STL records."""
    # Base cylinder R=49.76, Z=0..11.8 centered at (128, 128)
    base_m = m3d.Manifold.cylinder(height=11.8, radius_low=49.76, radius_high=49.76, circular_segments=32).translate(
        [128.0, 128.0, 0.0]
    )
    # Body sphere + two ears pointing toward azimuth -40 deg
    body_m = m3d.Manifold.sphere(radius=35.0, circular_segments=24).translate([128.0, 128.0, 45.0])
    az = math.radians(-40.0)
    nx, ny = math.cos(az), math.sin(az)
    tx, ty = -ny, nx
    ear_l = m3d.Manifold.cylinder(height=18.0, radius_low=6.0, radius_high=1.5, circular_segments=12).translate(
        [128.0 + 14.0 * tx + 5.0 * nx, 128.0 + 14.0 * ty + 5.0 * ny, 70.0]
    )
    ear_r = m3d.Manifold.cylinder(height=18.0, radius_low=6.0, radius_high=1.5, circular_segments=12).translate(
        [128.0 - 14.0 * tx + 5.0 * nx, 128.0 - 14.0 * ty + 5.0 * ny, 70.0]
    )
    nose = m3d.Manifold.sphere(radius=8.0, circular_segments=12).translate(
        [128.0 + 28.0 * nx, 128.0 + 28.0 * ny, 62.0]
    )
    sculp_m = body_m + ear_l + ear_r + nose

    body_rec = bambu_3mf.manifold_to_records(sculp_m)
    base_rec = bambu_3mf.manifold_to_records(base_m)
    blank_rec = np.concatenate([body_rec, base_rec])

    hdr = bambu_3mf.format_blank_header(
        capacity_ml=507.7,
        face_deg=-40.8,
        body_tris=len(body_rec),
        base_tris=len(base_rec),
    )
    blank_bytes = bambu_3mf.records_to_stl_bytes(blank_rec, hdr)

    lid_m = m3d.Manifold.cylinder(height=8.78, radius_low=32.306, radius_high=32.306, circular_segments=24).translate(
        [128.0, 128.0, 0.0]
    )
    lid_rec = bambu_3mf.manifold_to_records(lid_m)
    lid_bytes = bambu_3mf.records_to_stl_bytes(lid_rec, "LIDv1|scale=1.0000")
    return blank_rec, lid_rec, blank_bytes, lid_bytes


class TestBambu3mfCore(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.blank_rec, cls.lid_rec, cls.blank_bytes, cls.lid_bytes = _make_synthetic_blank_and_lid()

    def test_parse_blank_header_roundtrip(self) -> None:
        hdr = bambu_3mf.format_blank_header(507.7, -48.9, 2095392, 3679726)
        parsed = bambu_3mf.parse_blank_header(hdr)
        self.assertEqual(parsed["format"], "BLANKv1")
        self.assertAlmostEqual(parsed["cap_ml"], 507.7, places=1)
        self.assertAlmostEqual(parsed["face_deg"], -48.9, places=1)
        self.assertEqual(parsed["body_tris"], 2095392)
        self.assertEqual(parsed["base_tris"], 3679726)

    def test_text_normalization_and_validation(self) -> None:
        self.assertEqual(bambu_3mf.MAX_TEXT_CHARS, 30)
        self.assertEqual(bambu_3mf.normalize_sample_text("  Cleo  "), "Cleo")
        self.assertEqual(bambu_3mf.normalize_sample_text("A" * 30), "A" * 30)
        with self.assertRaises(bambu_3mf.Bambu3mfError):
            bambu_3mf.normalize_sample_text("   ")
        with self.assertRaises(bambu_3mf.Bambu3mfError):
            bambu_3mf.normalize_sample_text("A" * 31)

    def test_thirty_char_curved_text_autofits_front_arc_at_all_scales(self) -> None:
        long_text = "Forever In Our Hearts Charlie!"  # 30 chars
        verts, tris = bambu_3mf.build_curved_text_shape_mesh(
            text="W" * 30,
            font_size_mm=12.0,
            thickness_mm=2.0,
            embed_depth_mm=0.0,
            base_radius_mm=22.0,
        )
        self.assertGreater(len(verts), 100)
        self.assertGreater(len(tris), 200)
        # Radial wrapping around cylinder center (0, -22.0) in XZ plane
        angles = np.arctan2(verts[:, 0], verts[:, 2] + 22.0)
        self.assertLessEqual(float(np.max(np.abs(angles))), math.radians(150.0) * 0.5 + 0.05)
        radii = np.hypot(verts[:, 0], verts[:, 2] + 22.0)
        self.assertGreaterEqual(float(radii.min()), 22.0 - 2.05)
        self.assertLessEqual(float(radii.max()), 22.0 + 0.25)

        for sc in (0.45, 1.0):
            archive_bytes, meta = bambu_3mf.generate_bambu_3mf_from_records(
                blank_records=self.blank_rec,
                lid_records=self.lid_rec,
                blank_filename="TestCat_Complete_Blank.stl",
                lid_filename="TestCat_Lid.stl",
                sample_text=long_text,
                face_deg=-38.848,
                scale_factor=sc,
            )
            self.assertLess(meta["font_size_mm"], 12.0)
            self.assertGreater(meta["font_size_mm"], 0.5)
            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
                ms_root = ET.fromstring(zf.read("Metadata/model_settings.config").decode("utf-8"))
                ti = ms_root.find(".//part[@id='4']/text_info")
                self.assertIsNotNone(ti)
                assert ti is not None
                self.assertEqual(ti.attrib.get("text"), long_text)
                self.assertEqual(ti.attrib.get("font_size"), f"{meta['font_size_mm']:g}")

            prev_bytes, prev_meta = bambu_3mf.build_preview_stl_from_records(
                blank_records=self.blank_rec,
                lid_records=self.lid_rec,
                sample_text=long_text,
                face_deg=-38.848,
                scale_factor=sc,
            )
            self.assertGreater(len(prev_bytes), 84)
            self.assertEqual(prev_meta["font_size_mm"], meta["font_size_mm"])

    def test_curved_text_shape_geometry_matches_golden_cleo_reference(self) -> None:
        verts, tris = bambu_3mf.build_curved_text_shape_mesh(
            text="Cleo",
            font_size_mm=12.0,
            thickness_mm=2.0,
            embed_depth_mm=0.0,
            base_radius_mm=49.7609,
        )
        self.assertGreater(len(verts), 200)
        self.assertGreater(len(tris), 400)
        vmin = verts.min(axis=0)
        vmax = verts.max(axis=0)
        span = vmax - vmin

        # Vertical height (Y in local text_shape space) for "Cleo" at 12.0mm Arial is 1516/2048 * 12 = 8.8828 mm
        self.assertAlmostEqual(float(span[1]), 8.8828, delta=0.15)
        # Centered horizontally (X) and vertically (Y) around 0
        self.assertAlmostEqual(float(0.5 * (vmin[0] + vmax[0])), 0.0, delta=0.5)
        self.assertAlmostEqual(float(0.5 * (vmin[1] + vmax[1])), 0.0, delta=0.2)

        # At x ~ 0, outer z is ~ +0.10 mm and inner z is ~ -1.90 mm (thickness 2.0 mm)
        mid_mask = np.abs(verts[:, 0]) < 1.5
        self.assertTrue(np.any(mid_mask))
        z_mid = verts[mid_mask, 2]
        self.assertAlmostEqual(float(z_mid.max() - z_mid.min()), 2.0, delta=0.15)

        # At the outer edges (|x| > 9 mm), z curves backward (< -2.5 mm on inner face)
        edge_mask = np.abs(verts[:, 0]) > 9.0
        self.assertTrue(np.any(edge_mask))
        self.assertLess(float(verts[edge_mask, 2].min()), -2.5)

    def test_transforms_orient_urn_and_text_toward_plate_front(self) -> None:
        tf = bambu_3mf.compute_text_and_plate_transforms(
            text_azimuth_deg=-38.731618,
            urn_height_mm=149.47609,
            lid_height_mm=8.78,
            base_radius_mm=49.679435,
            base_mid_z_mm=6.037605,
        )
        # Verify 4x4 matrix in model_settings.config is right-handed orthonormal
        mat4 = np.array([float(x) for x in tf["part_matrix_str"].split()], dtype=np.float64).reshape(4, 4)
        rot = mat4[:3, :3]
        np.testing.assert_allclose(rot.T @ rot, np.eye(3), atol=1e-6)
        self.assertAlmostEqual(float(np.linalg.det(rot)), 1.0, places=5)

        # Compare translation against golden Scottish Fold reference: (38.754, -31.083, -68.7004)
        self.assertAlmostEqual(float(mat4[0, 3]), 38.7542, delta=0.05)
        self.assertAlmostEqual(float(mat4[1, 3]), -31.0830, delta=0.05)
        self.assertAlmostEqual(float(mat4[2, 3]), -68.7004, delta=0.01)

        # Verify that after applying build item transform, the text outward normal (+Z of text_shape)
        # points straight toward -Y (0, -1, 0), the Front of the Bambu build plate
        item_vals = [float(x) for x in tf["urn_build_transform_str"].split()]
        item_rot = np.array(
            [
                [item_vals[0], item_vals[3], item_vals[6]],
                [item_vals[1], item_vals[4], item_vals[7]],
                [item_vals[2], item_vals[5], item_vals[8]],
            ],
            dtype=np.float64,
        )
        world_normal = item_rot @ rot[:, 2]
        np.testing.assert_allclose(world_normal, np.array([0.0, -1.0, 0.0]), atol=1e-5)

    def test_build_bambu_3mf_archive_structure_and_xml_schema(self) -> None:
        archive_bytes, meta = bambu_3mf.generate_bambu_3mf_from_records(
            blank_records=self.blank_rec,
            lid_records=self.lid_rec,
            blank_filename="Scottish_Fold_Complete_Blank.stl",
            lid_filename="Scottish_Fold_Lid.stl",
            sample_text="Cleo",
            face_deg=-38.848,
        )
        self.assertGreater(len(archive_bytes), 10_000)
        self.assertEqual(meta["sample_text"], "Cleo")

        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            names = set(zf.namelist())
            required = {
                "[Content_Types].xml",
                "_rels/.rels",
                "3D/3dmodel.model",
                "3D/_rels/3dmodel.model.rels",
                "3D/Objects/object_11.model",
                "3D/Objects/object_12.model",
                "Metadata/model_settings.config",
                "Metadata/project_settings.config",
                "Metadata/cut_information.xml",
                "Metadata/slice_info.config",
                "Metadata/filament_sequence.json",
                "Metadata/plate_1.json",
            }
            self.assertTrue(required.issubset(names), f"Missing entries: {required - names}")

            # Validate Metadata/model_settings.config XML
            ms_xml = zf.read("Metadata/model_settings.config").decode("utf-8")
            ms_root = ET.fromstring(ms_xml)
            parts = ms_root.findall(".//part")
            subtypes = {p.attrib.get("id"): p.attrib.get("subtype") for p in parts}
            self.assertEqual(subtypes.get("1"), "normal_part")
            self.assertEqual(subtypes.get("3"), "normal_part")
            self.assertEqual(subtypes.get("4"), "negative_part")

            text_info = ms_root.find(".//part[@id='4']/text_info")
            self.assertIsNotNone(text_info)
            assert text_info is not None
            self.assertEqual(text_info.attrib.get("text"), "Cleo")
            self.assertEqual(text_info.attrib.get("font_name"), "Arial")
            self.assertEqual(text_info.attrib.get("font_size"), "12")
            self.assertEqual(text_info.attrib.get("thickness"), "2")
            self.assertEqual(text_info.attrib.get("embeded_depth"), "0")
            self.assertEqual(text_info.attrib.get("surface_type"), "1")

            # Validate 3D/3dmodel.model XML
            m3d_xml = zf.read("3D/3dmodel.model").decode("utf-8")
            ET.fromstring(m3d_xml)
            self.assertIn('objectid="3"', m3d_xml)
            self.assertIn('objectid="4"', m3d_xml)

            # Validate 3D/Objects/object_12.model contains both object id="3" and object id="4" (type="other")
            obj12_xml = zf.read("3D/Objects/object_12.model").decode("utf-8")
            ET.fromstring(obj12_xml)
            self.assertIn('<object id="3"', obj12_xml)
            self.assertIn('<object id="4"', obj12_xml)
            self.assertIn('type="other"', obj12_xml)

            # Validate Metadata/project_settings.config has 15% sparse infill & 2 wall loops
            proj_cfg = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
            self.assertEqual(proj_cfg.get("sparse_infill_density"), "15%")
            self.assertEqual(proj_cfg.get("wall_loops"), "2")

    def test_build_preview_stl_tags_urn_lid_and_text(self) -> None:
        stl_bytes, meta = bambu_3mf.build_preview_stl_from_records(
            blank_records=self.blank_rec,
            lid_records=self.lid_rec,
            sample_text="Cleo",
            face_deg=-38.848,
        )
        n_tris = struct.unpack("<I", stl_bytes[80:84])[0]
        rec = np.frombuffer(stl_bytes, dtype=bambu_3mf.STL_DTYPE, count=n_tris, offset=84)
        tags = set(np.unique(rec["a"]).tolist())
        self.assertEqual(tags, {bambu_3mf.TAG_URN, bambu_3mf.TAG_LID, bambu_3mf.TAG_TEXT})
        self.assertEqual(meta["sample_text"], "Cleo")

    def test_breed_typical_weight_and_ash_capacity_and_filename_format(self) -> None:
        sf = bambu_3mf.lookup_breed_typical_weight("Scottish_Fold_Complete_Blank.stl")
        self.assertAlmostEqual(sf["typical_weight_kg"], 4.5)
        self.assertAlmostEqual(sf["typical_weight_lbs"], 9.9, places=1)
        self.assertAlmostEqual(sf["typical_capacity_ml"], 198.0, places=1)
        self.assertAlmostEqual(sf["typical_capacity_oz"], 6.7, places=1)

        mc = bambu_3mf.lookup_breed_typical_weight("maine_coon")
        self.assertAlmostEqual(mc["typical_weight_kg"], 7.5)
        self.assertAlmostEqual(mc["typical_weight_lbs"], 16.5, places=1)
        self.assertAlmostEqual(mc["typical_capacity_ml"], 330.0, places=1)

        rott = bambu_3mf.lookup_breed_typical_weight("rottweiler")
        self.assertAlmostEqual(rott["typical_weight_kg"], 48.0)
        dach = bambu_3mf.lookup_breed_typical_weight("dachshund")
        self.assertAlmostEqual(dach["typical_weight_kg"], 9.5)
        poodle = bambu_3mf.lookup_breed_typical_weight("poodle")
        self.assertAlmostEqual(poodle["typical_weight_kg"], 23.0)
        mini_poodle = bambu_3mf.lookup_breed_typical_weight("miniature_poodle")
        self.assertAlmostEqual(mini_poodle["typical_weight_kg"], 6.8)

        # Verify large-dog 75 kg upper bound succeeds in compute_breed_sizing
        sizing_big = bambu_3mf.compute_breed_sizing(150.0, "rottweiler", target_weight_kg=75.0)
        self.assertAlmostEqual(sizing_big["capacity_ml"], 75.0 * 44.0, places=1)

        # Verify _detect_blank_base_tris respects explicit header and legacy/upgraded counts
        self.assertEqual(
            bambu_3mf._detect_blank_base_tris(self.blank_rec, {"body_tris": 100, "base_tris": 50}),
            50,
        )

        sizing = bambu_3mf.compute_breed_sizing(507.7, "scottish_fold")
        expected_scale = (198.0 / 507.7) ** (1.0 / 3.0)
        self.assertAlmostEqual(sizing["scale_factor"], expected_scale, places=4)
        self.assertAlmostEqual(sizing["capacity_ml"], 198.0, places=1)
        self.assertAlmostEqual(sizing["capacity_oz"], 6.7, places=1)

        fname = bambu_3mf.format_export_3mf_filename(
            "Scottish_Fold_Complete_Blank.stl",
            sizing["weight_kg"],
            sizing["capacity_ml"],
        )
        self.assertEqual(fname, "Scottish_Fold_4.5kg_9.9lbs_198mL_6.7floz_Complete_Blank_and_Lid.3mf")

        # Verify 3D mesh cavity volume measurement on a hollowed sphere-minus-inner-sphere shell
        outer_s = m3d.Manifold.sphere(radius=30.0, circular_segments=32).translate([128.0, 128.0, 40.0])
        inner_s = m3d.Manifold.sphere(radius=24.0, circular_segments=32).translate([128.0, 128.0, 40.0])
        outer_rec = bambu_3mf.manifold_to_records(outer_s)
        inner_rec = bambu_3mf.manifold_to_records(inner_s)
        inner_rec["v"] = inner_rec["v"][:, [0, 2, 1], :]  # Invert normals for inner cavity
        inner_rec = bambu_3mf.recompute_normals(inner_rec)
        hollow_rec = np.concatenate([outer_rec, inner_rec])
        expected_cav_ml = float(inner_s.volume()) / 1000.0
        measured_ml = bambu_3mf.measure_useful_ash_capacity_ml(hollow_rec)
        self.assertAlmostEqual(measured_ml, expected_cav_ml, delta=1.5)


class TestBambu3mfServerApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.models_dir = Path(cls.tmp_dir.name)
        _, _, blank_bytes, lid_bytes = _make_synthetic_blank_and_lid()
        (cls.models_dir / "TestCat_Complete_Blank.stl").write_bytes(blank_bytes)
        (cls.models_dir / "TestCat_Lid.stl").write_bytes(lid_bytes)

        cls.engine = bambu_3mf.Bambu3mfEngine(search_dirs=[cls.models_dir])
        bambu_3mf._ENGINE = cls.engine

        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        bambu_3mf._ENGINE = None
        cls.tmp_dir.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        body: bytes | dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        req_headers = dict(headers or {})
        payload: bytes | None = None
        if isinstance(body, dict):
            payload = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        elif isinstance(body, (bytes, bytearray)):
            payload = bytes(body)
        conn.request(method, path, body=payload, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, resp_headers, data

    def test_get_index_and_status_and_catalog(self) -> None:
        code, _, html = self._request("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b"Bambu 3MF Generator", html)

        code, _, raw = self._request("GET", "/api/status")
        self.assertEqual(code, 200)
        st = json.loads(raw.decode("utf-8"))
        self.assertTrue(st["ready"])
        self.assertEqual(st["defaults"]["maxTextChars"], 30)

        code, _, raw_cat = self._request("GET", "/api/catalog")
        self.assertEqual(code, 200)
        cat = json.loads(raw_cat.decode("utf-8"))
        self.assertGreaterEqual(len(cat["items"]), 1)
        ids = [item["id"] for item in cat["items"]]
        self.assertIn("testcat", ids)

    def test_post_preview_and_generate_3mf(self) -> None:
        code, hdrs, stl_data = self._request(
            "POST",
            "/api/preview",
            {"breedId": "testcat", "sampleText": "Cleo"},
        )
        self.assertEqual(code, 200)
        self.assertGreater(len(stl_data), 84)
        self.assertEqual(hdrs.get("x-sample-text"), "Cleo")
        self.assertIn("x-weight-kg", hdrs)
        self.assertIn("x-weight-lbs", hdrs)
        self.assertIn("x-capacity-ml", hdrs)
        self.assertIn("x-capacity-oz", hdrs)
        self.assertIn("x-scale-percent", hdrs)

        code, hdrs, z_data = self._request(
            "POST",
            "/api/generate-3mf",
            {"breedId": "testcat", "sampleText": "Cleo"},
        )
        self.assertEqual(code, 200)
        disp = hdrs.get("content-disposition", "")
        self.assertIn(".3mf", disp)
        self.assertIn("4.5kg_9.9lbs_198mL_6.7floz", disp)
        with zipfile.ZipFile(io.BytesIO(z_data)) as zf:
            self.assertIn("Metadata/model_settings.config", zf.namelist())
            ms = zf.read("Metadata/model_settings.config").decode("utf-8")
            self.assertIn('text="Cleo"', ms)

    def test_upload_and_validation_errors(self) -> None:
        _, _, blank_bytes, lid_bytes = _make_synthetic_blank_and_lid()
        code, _, raw = self._request(
            "POST",
            "/api/upload?role=blank",
            blank_bytes,
            {"X-Filename": "Uploaded_Complete_Blank.stl"},
        )
        self.assertEqual(code, 200)
        up = json.loads(raw.decode("utf-8"))
        self.assertEqual(up["role"], "blank")

        code, _, raw_lid = self._request(
            "POST",
            "/api/upload?role=lid",
            lid_bytes,
            {"X-Filename": "Uploaded_Lid.stl"},
        )
        self.assertEqual(code, 200)

        # Invalid empty sample text returns 400
        code, _, _ = self._request(
            "POST",
            "/api/generate-3mf",
            {"breedId": "uploaded", "sampleText": "   "},
        )
        self.assertEqual(code, 400)

        # Generate 3MF from uploaded Blank + Lid
        code, hdrs, z_up = self._request(
            "POST",
            "/api/generate-3mf",
            {"breedId": "uploaded", "sampleText": "Charlie"},
        )
        self.assertEqual(code, 200)
        self.assertGreater(len(z_up), 10_000)

        # Error routes (404, bad role, tiny upload, missing breed)
        code, _, _ = self._request("GET", "/api/unknown")
        self.assertEqual(code, 404)
        code, _, _ = self._request("POST", "/api/unknown", {})
        self.assertEqual(code, 404)
        code, _, _ = self._request("POST", "/api/upload?role=invalid", blank_bytes)
        self.assertEqual(code, 400)
        code, _, _ = self._request("POST", "/api/upload?role=blank", b"short")
        self.assertEqual(code, 400)
        code, _, _ = self._request("POST", "/api/preview", {"breedId": "nonexistent_breed", "sampleText": "Cleo"})
        self.assertEqual(code, 400)
        code, _, _ = self._request("POST", "/api/preview", {"breedId": "testcat", "sampleText": None})
        self.assertEqual(code, 400)
        code, _, _ = self._request("POST", "/api/preview", [1, 2, 3])  # type: ignore[arg-type]
        self.assertEqual(code, 400)

        # Verify measure_base_geometry adapts to scaled blanks (e.g., 1.25x scale)
        scaled_rec = TestBambu3mfCore.blank_rec.copy()
        scaled_rec["v"] = (scaled_rec["v"] - 128.0) * 1.25 + 128.0
        r_scaled, mid_z_scaled, _ = bambu_3mf.measure_base_geometry(scaled_rec)
        self.assertAlmostEqual(r_scaled, 49.76 * 1.25, delta=0.25)
        self.assertAlmostEqual(mid_z_scaled, bambu_3mf.DEFAULT_BASE_MID_Z_MM * 1.25, delta=0.15)

    def test_cli_main_and_ascii_fallback_and_real_catalog(self) -> None:
        # Test ASCII STL fallback loader
        ascii_stl = (
            b"solid tri\n"
            b"  facet normal 0 0 1\n"
            b"    outer loop\n"
            b"      vertex 0 0 0\n"
            b"      vertex 1 0 0\n"
            b"      vertex 0 1 0\n"
            b"    endloop\n"
            b"  endfacet\n"
            b"endsolid tri\n" + b" " * 40
        )
        _, rec = bambu_3mf.load_stl_records(ascii_stl)
        self.assertEqual(len(rec), 1)

        with self.assertRaises(bambu_3mf.Bambu3mfError):
            bambu_3mf.build_curved_text_shape_mesh("Cleo", font_size_mm=0.2)
        with self.assertRaises(bambu_3mf.Bambu3mfError):
            bambu_3mf.build_curved_text_shape_mesh("Cleo", thickness_mm=0.01)

        # Test CLI main() writing a .3mf file to disk
        out_3mf = self.models_dir / "cli_out.3mf"
        orig_argv = sys.argv
        try:
            sys.argv = ["bambu_3mf.py", "--breed", "testcat", "--text", "Luna", "--out", str(out_3mf)]
            bambu_3mf.main()
        finally:
            sys.argv = orig_argv
        self.assertTrue(out_3mf.is_file())
        with zipfile.ZipFile(out_3mf) as zf:
            ms = zf.read("Metadata/model_settings.config").decode("utf-8")
            self.assertIn('text="Luna"', ms)

        # Verify default engine discovers real breeds from pet-urn-customizer if present
        real_eng = bambu_3mf.Bambu3mfEngine()
        real_cat = real_eng.scan_catalog()
        if bambu_3mf.PET_URN_CUSTOMIZER_DIR.exists():
            self.assertGreaterEqual(len(real_cat), 1)


if __name__ == "__main__":
    unittest.main()
