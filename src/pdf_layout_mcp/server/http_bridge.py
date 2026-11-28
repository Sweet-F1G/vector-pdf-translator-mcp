"""Local HTTP + OpenAPI 3.1.0 server exposing PDF tools to REST/ChatGPT/OpenWebUI agents."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

from .. import __version__
from .tool_registry import TOOL_DEFINITIONS, call_tool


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
            "description": "Local HTTP/OpenAPI bridge for layout-preserving PDF translation.",
        },
        "servers": [{"url": f"http://{host}:{port}"}],
        "paths": paths,
    }


class _BridgeHandler(BaseHTTPRequestHandler):
    server_host: str = "127.0.0.1"
    server_port: int = 8765

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "version": __version__})
        elif self.path == "/openapi.json":
            self._send_json(200, generate_openapi_spec(self.server_host, self.server_port))
        elif self.path == "/tools":
            self._send_json(200, {"tools": TOOL_DEFINITIONS})
        else:
            self._send_json(404, {"error": f"Unknown GET endpoint: {self.path}"})

    def do_POST(self) -> None:  # noqa: N802
        if not self.path.startswith("/tools/"):
            self._send_json(404, {"error": f"Unknown POST endpoint: {self.path}"})
            return

        tool_name = self.path[len("/tools/") :].strip("/")
        content_len = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_len) if content_len > 0 else b"{}"

        try:
            args = json.loads(raw_body.decode("utf-8"))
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


def run_http_bridge(host: str = "127.0.0.1", port: int = 8765) -> None:
    """Start blocking ThreadingHTTPServer exposing OpenAPI and PDF tools."""
    _BridgeHandler.server_host = host
    _BridgeHandler.server_port = port
    httpd = ThreadingHTTPServer((host, port), _BridgeHandler)
    print(f"[pdf-layout-mcp] HTTP/OpenAPI bridge listening on http://{host}:{port}")
    print(f"[pdf-layout-mcp] OpenAPI schema: http://{host}:{port}/openapi.json")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.server_close()
