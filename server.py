"""Local HTTP server for the Pet Urn Bambu 3MF Generator (`http://127.0.0.1:8002`).

Run:
    python server.py
Then open http://localhost:8002
"""
from __future__ import annotations

import importlib
import json
import threading
import types
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import bambu_3mf

HOST, PORT = "127.0.0.1", 8002
INDEX = Path(__file__).with_name("index.html")
CORE_FILE = Path(__file__).with_name("bambu_3mf.py")
MAX_UPLOAD_BYTES = 512 * 1024 * 1024
_core_mtime = CORE_FILE.stat().st_mtime
_RELOAD_LOCK = threading.Lock()


def _current_core() -> types.ModuleType:
    """Hot-reload `bambu_3mf.py` if modified on disk, preserving cached `_ENGINE`."""
    global _core_mtime
    with _RELOAD_LOCK:
        mtime = CORE_FILE.stat().st_mtime
        if mtime != _core_mtime:
            cached = bambu_3mf._ENGINE
            importlib.reload(bambu_3mf)
            if cached is not None:
                cached.__class__ = bambu_3mf.Bambu3mfEngine
                if hasattr(cached, "_ensure_state"):
                    cached._ensure_state()
            bambu_3mf._ENGINE = cached
            _core_mtime = mtime
        return bambu_3mf


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: dict[str, Any]) -> None:
        self._send(code, json.dumps(data).encode("utf-8"), "application/json")

    def _error(self, code: int, msg: str) -> None:
        self._json(code, {"error": msg})

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        core = _current_core()

        if parsed.path in ("/", "/index.html"):
            if not INDEX.exists():
                return self._error(404, "index.html not found")
            return self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")

        if parsed.path == "/api/status":
            eng = core.get_engine()
            cat = eng.scan_catalog()
            return self._json(
                200,
                {
                    "ready": True,
                    "catalogCount": len(cat),
                    "uploadedBlank": eng.uploaded_blank[0] if eng.uploaded_blank else None,
                    "uploadedLid": eng.uploaded_lid[0] if eng.uploaded_lid else None,
                    "defaults": {
                        "sampleText": core.DEFAULT_SAMPLE_TEXT,
                        "maxTextChars": core.MAX_TEXT_CHARS,
                        "fontName": core.DEFAULT_FONT_NAME,
                        "fontSizeMm": core.DEFAULT_FONT_SIZE_MM,
                        "thicknessMm": core.DEFAULT_THICKNESS_MM,
                        "embedDepthMm": core.DEFAULT_EMBED_DEPTH_MM,
                        "mode": "Surround surface",
                        "operation": "Cut (Negative Part)",
                    },
                },
            )

        if parsed.path == "/api/catalog":
            eng = core.get_engine()
            return self._json(200, {"items": eng.scan_catalog()})

        return self._error(404, "Not found")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        core = _current_core()

        if parsed.path == "/api/upload":
            return self._handle_upload(core, parsed)

        if parsed.path not in ("/api/preview", "/api/generate-3mf"):
            rem = int(self.headers.get("Content-Length", 0) or 0)
            if 0 < rem <= 65536:
                self.rfile.read(rem)
            return self._error(404, "Not found")

        try:
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                return self._error(400, "Invalid Content-Length header.")
            if length < 0 or length > 2 * 1024 * 1024:
                return self._error(400, "Invalid request body size.")
            payload = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(payload, dict):
                return self._error(400, "JSON request body must be an object.")

            raw_text = payload.get("sampleText", core.DEFAULT_SAMPLE_TEXT)
            if raw_text is None or not isinstance(raw_text, str):
                return self._error(400, "sampleText must be a string.")
            breed_id = str(payload.get("breedId") or "scottish_fold").strip()
            sample_text = raw_text
            font_size = float(payload.get("fontSizeMm", core.DEFAULT_FONT_SIZE_MM))
            thickness = float(payload.get("thicknessMm", core.DEFAULT_THICKNESS_MM))
            embed_depth = float(payload.get("embedDepthMm", core.DEFAULT_EMBED_DEPTH_MM))
            raw_weight = payload.get("targetWeightKg")
            target_weight_kg: float | None = None
            if raw_weight is not None and raw_weight != "":
                target_weight_kg = float(raw_weight)
                if target_weight_kg <= 0:
                    target_weight_kg = None

            eng = core.get_engine()
            if parsed.path == "/api/preview":
                stl_bytes, meta = eng.build_preview(
                    breed_id=breed_id,
                    sample_text=sample_text,
                    font_size_mm=font_size,
                    thickness_mm=thickness,
                    embed_depth_mm=embed_depth,
                    target_weight_kg=target_weight_kg,
                )
                headers = {
                    "X-Sample-Text": urllib.parse.quote(meta["sample_text"]),
                    "X-Face-Deg": str(meta["face_deg"]),
                    "X-Urn-Height-Mm": str(meta["urn_height_mm"]),
                    "X-Lid-Height-Mm": str(meta["lid_height_mm"]),
                    "X-Blank-Filename": urllib.parse.quote(meta["blank_filename"]),
                    "X-Lid-Filename": urllib.parse.quote(meta["lid_filename"]),
                    "X-Output-Filename": urllib.parse.quote(meta["output_filename"]),
                    "X-Breed-Label": urllib.parse.quote(str(meta.get("breed_label", ""))),
                    "X-Typical-Weight-Kg": str(meta["typical_weight_kg"]),
                    "X-Typical-Weight-Lbs": str(meta["typical_weight_lbs"]),
                    "X-Weight-Kg": str(meta["weight_kg"]),
                    "X-Weight-Lbs": str(meta["weight_lbs"]),
                    "X-Capacity-Ml": str(meta["capacity_ml"]),
                    "X-Capacity-Oz": str(meta["capacity_oz"]),
                    "X-Unscaled-Capacity-Ml": str(meta["unscaled_capacity_ml"]),
                    "X-Unscaled-Capacity-Oz": str(meta["unscaled_capacity_oz"]),
                    "X-Scale-Factor": str(meta["scale_factor"]),
                    "X-Scale-Percent": str(meta["scale_percent"]),
                    "X-Font-Size-Mm": str(meta["font_size_mm"]),
                    "X-Text-Tris": str(meta["text_tris"]),
                }
                return self._send(200, stl_bytes, "model/stl", headers)

            archive_bytes, out_filename, meta = eng.generate_3mf(
                breed_id=breed_id,
                sample_text=sample_text,
                font_size_mm=font_size,
                thickness_mm=thickness,
                embed_depth_mm=embed_depth,
                target_weight_kg=target_weight_kg,
            )
            headers = {
                "Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote(out_filename),
                "X-Output-Filename": urllib.parse.quote(out_filename),
                "X-Sample-Text": urllib.parse.quote(meta["sample_text"]),
                "X-Face-Deg": str(meta["face_deg"]),
                "X-Weight-Kg": str(meta["weight_kg"]),
                "X-Weight-Lbs": str(meta["weight_lbs"]),
                "X-Capacity-Ml": str(meta["capacity_ml"]),
                "X-Capacity-Oz": str(meta["capacity_oz"]),
                "X-Scale-Percent": str(meta["scale_percent"]),
            }
            return self._send(
                200,
                archive_bytes,
                "application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
                headers,
            )
        except (core.Bambu3mfError, ValueError, TypeError, json.JSONDecodeError) as exc:
            return self._error(400, str(exc))
        except Exception:
            return self._error(500, "3MF generation failed due to an internal server error.")

    def _handle_upload(self, core: types.ModuleType, parsed: urllib.parse.ParseResult) -> None:
        try:
            qs = urllib.parse.parse_qs(parsed.query)
            role = (qs.get("role") or ["blank"])[0]
            if role not in ("blank", "lid"):
                return self._error(400, "Upload role must be 'blank' or 'lid'.")

            length = int(self.headers.get("Content-Length", 0))
            if length <= 84 or length > MAX_UPLOAD_BYTES:
                return self._error(400, "STL file size out of allowed bounds.")

            raw_name = urllib.parse.unquote(self.headers.get("X-Filename", f"{role}.stl"))
            data = self.rfile.read(length)
            eng = core.get_engine()
            info = eng.set_uploaded(role, raw_name, data)
            return self._json(200, info)
        except core.Bambu3mfError as exc:
            return self._error(400, str(exc))
        except Exception as exc:
            return self._error(400, f"Invalid STL upload: {exc}")

    def log_message(self, fmt: str, *args: Any) -> None:
        pass


if __name__ == "__main__":
    threading.Thread(target=bambu_3mf.get_engine, daemon=True).start()
    print(f"Bambu 3MF Generator running at http://localhost:{PORT}  (Ctrl+C to stop)")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
