"""Local HTTP + OpenAPI 3.1.0 + Web Studio server for layout-preserving PDF translation."""

from __future__ import annotations

import json
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from .. import __version__
from .studio_state import StudioManager
from .tool_registry import TOOL_DEFINITIONS, call_tool

STATIC_DIR = Path(__file__).resolve().parent.parent / "web" / "static"


def generate_openapi_spec(host: str = "127.0.0.1", port: int = 8765) -> Dict[str, Any]:
    """Build an OpenAPI 3.1.0 document describing every PDF tool endpoint."""
    paths: Dict[str, Any] = {}
    for tool in TOOL_DEFINITIONS:
        name = tool["name"]
        paths[f"/tools/{name}"] = {
            "post": {
                "operationId": name,
                "summary": tool["description"],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": tool["inputSchema"],
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "Tool execution result",
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    }
                },
            }
        }

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "PDF Layout Translator Local Agent Bridge",
            "version": __version__,
            "description": "Local HTTP/OpenAPI bridge and Web Studio for layout-preserving PDF translation.",
        },
        "servers": [{"url": f"http://{host}:{port}"}],
        "paths": paths,
    }


def make_bridge_handler(
    studio: Optional[StudioManager] = None,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> type:
    """Create a configured HTTP request handler bound to a StudioManager instance."""
    manager = studio or StudioManager()

    class _BridgeHandler(BaseHTTPRequestHandler):
        server_host: str = host
        server_port: int = port
        studio_manager: StudioManager = manager

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep server stdout concise during tests & studio runs
            return

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra_headers: Optional[Dict[str, str]] = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self._send_bytes(status, body, "application/json; charset=utf-8")

        def _read_json_body(self) -> Dict[str, Any]:
            content_len = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(content_len) if content_len > 0 else b"{}"
            return json.loads(raw_body.decode("utf-8"))

        def _serve_static(self, filename: str, content_type: str) -> None:
            path = (STATIC_DIR / filename).resolve()
            if not str(path).startswith(str(STATIC_DIR.resolve())) or not path.exists():
                self._send_json(404, {"error": f"Static asset not found: {filename}"})
                return
            self._send_bytes(200, path.read_bytes(), content_type)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Filename")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                self._serve_static("index.html", "text/html; charset=utf-8")
                return
            if path == "/static/styles.css":
                self._serve_static("styles.css", "text/css; charset=utf-8")
                return
            if path == "/static/app.js":
                self._serve_static("app.js", "application/javascript; charset=utf-8")
                return

            if path == "/health":
                self._send_json(200, {"status": "ok", "version": __version__})
                return
            if path == "/openapi.json":
                self._send_json(200, generate_openapi_spec(self.server_host, self.server_port))
                return
            if path == "/tools":
                self._send_json(200, {"tools": TOOL_DEFINITIONS})
                return
            if path == "/api/studio/config":
                self._send_json(200, self.studio_manager.get_config(__version__))
                return

            # Studio job GET endpoints: /api/studio/jobs/<job_id>[/<action>]
            if path.startswith("/api/studio/jobs/"):
                parts = path[len("/api/studio/jobs/") :].strip("/").split("/")
                job_id = parts[0]
                action = parts[1] if len(parts) > 1 else ""
                try:
                    if not action:
                        self._send_json(200, self.studio_manager.get_job_payload(job_id))
                        return
                    if action == "preview":
                        kind = (qs.get("kind") or ["orig"])[0]
                        page = int((qs.get("page") or ["1"])[0])
                        png = self.studio_manager.get_preview_png_bytes(job_id, kind=kind, page_one_based=page)
                        self._send_bytes(200, png, "image/png")
                        return
                    if action == "download":
                        pdf_bytes, out_name = self.studio_manager.get_output_pdf(job_id)
                        quoted = urllib.parse.quote(out_name)
                        self._send_bytes(
                            200,
                            pdf_bytes,
                            "application/pdf",
                            {"Content-Disposition": f"attachment; filename=\"translated.pdf\"; filename*=UTF-8''{quoted}"},
                        )
                        return
                    if action == "cache-export":
                        data, out_name = self.studio_manager.get_cache_bytes(job_id)
                        quoted = urllib.parse.quote(out_name)
                        self._send_bytes(
                            200,
                            data,
                            "application/json; charset=utf-8",
                            {"Content-Disposition": f"attachment; filename=\"translations_cache.json\"; filename*=UTF-8''{quoted}"},
                        )
                        return
                except KeyError as exc:
                    self._send_json(404, {"error": str(exc)})
                    return
                except FileNotFoundError as exc:
                    self._send_json(404, {"error": str(exc)})
                    return
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": str(exc)})
                    return

            self._send_json(404, {"error": f"Unknown GET endpoint: {path}"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            # Legacy OpenAPI /tools/<name>
            if path.startswith("/tools/"):
                tool_name = path[len("/tools/") :].strip("/")
                try:
                    args = self._read_json_body()
                except json.JSONDecodeError as exc:
                    self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
                    return
                try:
                    result = call_tool(tool_name, args)
                    self._send_json(200, result)
                except KeyError as exc:
                    self._send_json(404, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": str(exc)})
                return

            # Studio POST /api/studio/jobs -> create job from PDF
            if path == "/api/studio/jobs":
                try:
                    body = self._read_json_body()
                    res = self.studio_manager.create_job_from_base64(body)
                    self._send_json(200, res)
                except (json.JSONDecodeError, ValueError) as exc:
                    self._send_json(400, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": str(exc)})
                return

            # Studio job actions: /api/studio/jobs/<job_id>/<action>
            if path.startswith("/api/studio/jobs/"):
                parts = path[len("/api/studio/jobs/") :].strip("/").split("/")
                if len(parts) < 2:
                    self._send_json(404, {"error": f"Unknown POST endpoint: {path}"})
                    return
                job_id, action = parts[0], parts[1]
                try:
                    body = self._read_json_body()
                except json.JSONDecodeError as exc:
                    self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
                    return

                try:
                    if action == "cache":
                        res = self.studio_manager.update_cache_and_glossary(
                            job_id,
                            cache=body.get("cache"),
                            glossary=body.get("glossary"),
                        )
                        self._send_json(200, res)
                        return
                    if action == "bridge-prompts":
                        res = self.studio_manager.generate_bridge_prompts(
                            job_id=job_id,
                            source_lang=str(body.get("source_lang") or "Russian"),
                            target_lang=str(body.get("target_lang") or "English"),
                            dialect=body.get("dialect") or None,
                            batch_size=int(body.get("batch_size") or 30),
                            only_pending=bool(body.get("only_pending", True)),
                            glossary=body.get("glossary"),
                            protected_terms=body.get("protected_terms"),
                        )
                        self._send_json(200, res)
                        return
                    if action == "bridge-import":
                        res = self.studio_manager.import_bridge_json(
                            job_id=job_id,
                            raw_json=str(body.get("raw_json") or ""),
                            batch_keys=body.get("batch_keys"),
                        )
                        self._send_json(200, res)
                        return
                    if action == "translate-api":
                        res = self.studio_manager.start_api_translation(
                            job_id=job_id,
                            source_lang=str(body.get("source_lang") or "Russian"),
                            target_lang=str(body.get("target_lang") or "English"),
                            provider=body.get("provider") or None,
                            model=body.get("model") or None,
                            api_key=body.get("api_key") or None,
                            base_url=body.get("base_url") or None,
                            dialect=body.get("dialect") or None,
                            glossary=body.get("glossary"),
                            protected_terms=body.get("protected_terms"),
                            batch_size=int(body.get("batch_size") or 25),
                        )
                        self._send_json(200, res)
                        return
                    if action == "render":
                        res = self.studio_manager.render_job(
                            job_id=job_id,
                            target_lang=body.get("target_lang") or None,
                            mirror_layout=str(body.get("mirror_layout") or "auto"),
                            min_fontsize=float(body.get("min_fontsize") or 4.5),
                        )
                        self._send_json(200, res)
                        return
                except KeyError as exc:
                    self._send_json(404, {"error": str(exc)})
                    return
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except RuntimeError as exc:
                    self._send_json(409, {"error": str(exc)})
                    return
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": str(exc)})
                    return

            self._send_json(404, {"error": f"Unknown POST endpoint: {path}"})

    return _BridgeHandler


def run_http_bridge(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False) -> None:
    """Start blocking ThreadingHTTPServer exposing the Web Studio UI, OpenAPI, and PDF tools."""
    handler_cls = make_bridge_handler(host=host, port=port)
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    url = f"http://{host}:{port}"
    print(f"[pdf-layout-mcp] Web Studio UI:  {url}/")
    print(f"[pdf-layout-mcp] OpenAPI schema: {url}/openapi.json")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.server_close()
