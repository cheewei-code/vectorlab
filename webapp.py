"""Serve the local VectorLab workspace."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore, Lock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
import xml.etree.ElementTree as ET

from jsonschema import ValidationError
from PIL import Image, ImageOps, UnidentifiedImageError

from providers import ProviderError, generate_scene, load_connections, validate_connections
from scene import render_scene
from vectorlab import smart, trace

ROOT = Path(__file__).resolve().parent
MAX_UPLOAD = 16 * 1024 * 1024
MAX_PIXELS = 8_000_000
MAX_SETTINGS = 8192
EDITABLE_TYPES = {"codex", "anthropic", "openai-compatible"}
STATIC = {
    "/": ("web/index.html", "text/html; charset=utf-8"),
    "/style.css": ("web/style.css", "text/css; charset=utf-8"),
    "/app.js": ("web/app.js", "text/javascript; charset=utf-8"),
    "/example.png": ("benchmarks/benchmark-01.png", "image/png"),
    "/example.svg": ("benchmarks/benchmark-01-trace.svg", "image/svg+xml"),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "img-src 'self' blob:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")


class Handler(BaseHTTPRequestHandler):
    def send_data(self, status, mime, data):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, status, data):
        self.send_data(status, "application/json; charset=utf-8", json.dumps(data).encode())

    def local_request(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in hosts or (origin and origin not in {f"http://{host}" for host in hosts}):
            self.send_json(403, {"error": "Open VectorLab directly on its local address."})
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        path = urlsplit(self.path).path
        if path == "/api/connections":
            self.send_json(200, [
                {"id": "trace", "label": "Standard Trace", "detail": "Local tracing"},
                {"id": "smart", "label": "Smart Geometry", "detail": "Local geometry fitting"},
                *({"id": identifier, "label": config["label"], "detail": "AI reconstruction"}
                  for identifier, config in self.server.connections.items()),
            ])
        elif path == "/api/settings":
            self.send_json(200, self.connection_settings())
        elif path in STATIC:
            filename, mime = STATIC[path]
            self.send_data(200, mime, (ROOT / filename).read_bytes())
        else:
            self.send_json(404, {"error": "Page not found."})

    def do_POST(self):
        if not self.local_request():
            return
        target = urlsplit(self.path)
        if target.path == "/api/settings":
            self.update_settings()
            return
        if target.path != "/api/generate":
            self.send_json(404, {"error": "Page not found."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_UPLOAD:
            self.send_json(413, {"error": "Choose an image up to 16 MB."})
            return
        connection = parse_qs(target.query).get("connection", [""])[0]
        config = self.server.connections.get(connection)
        if connection not in {"trace", "smart"} and config is None:
            self.send_json(400, {"error": "Choose a configured connection."})
            return
        if not self.server.slots.acquire(blocking=False):
            self.send_json(429, {"error": "VectorLab is busy. Try again shortly."})
            return
        try:
            self.generate(connection, config, self.rfile.read(length))
        finally:
            self.server.slots.release()

    def connection_settings(self):
        return [
            {"id": identifier, **{
                key: config[key] for key in ("type", "label", "url", "model", "key_env")
                if key in config
            }}
            for identifier, config in self.server.connections.items()
        ]

    def update_settings(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < length <= MAX_SETTINGS:
                raise ValueError("Invalid connection settings request.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict) or data.get("action") not in ("save", "remove"):
                raise ValueError("Choose to save or remove a connection.")
            identifier = data.get("id")
            if identifier is not None and not isinstance(identifier, str):
                raise ValueError("Invalid connection ID.")
            with self.server.settings_lock:
                updated = self.server.connections.copy()
                if identifier is not None and (identifier not in updated or updated[identifier]["type"] == "command"):
                    raise ValueError("This connection cannot be changed here.")
                if data["action"] == "remove":
                    if identifier is None:
                        raise ValueError("Choose a connection to remove.")
                    del updated[identifier]
                else:
                    identifier = identifier or uuid4().hex
                    incoming = data.get("connection")
                    if not isinstance(incoming, dict) or incoming.get("type") not in EDITABLE_TYPES:
                        raise ValueError("Choose a supported connection type.")
                    if not all(isinstance(value, str) for value in incoming.values()):
                        raise ValueError("Settings fields must be text.")
                    fields = ("type", "label", "model") if incoming["type"] == "codex" else (
                        "type", "label", "url", "model", "key_env")
                    updated[identifier] = {key: incoming[key].strip() for key in fields if incoming.get(key, "").strip()}
                    validate_connections(updated)
                save_connections(self.server.connections_path, updated)
                self.server.connections = updated
        except (ValueError, TypeError, RecursionError) as error:
            self.send_json(400, {"error": str(error)})
            return
        except OSError:
            self.send_json(500, {"error": "VectorLab could not write the local connections file."})
            return
        self.send_json(200, {"id": identifier, "connections": self.connection_settings()})

    def generate(self, connection, config, data):
        try:
            with Image.open(BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as source:
                if source.width * source.height > MAX_PIXELS:
                    self.send_json(413, {"error": "Choose an image with at most 8 million pixels."})
                    return
                image = ImageOps.exif_transpose(source).convert("RGBA")
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            self.send_json(400, {"error": "Choose a readable PNG, JPEG, or WebP image."})
            return

        try:
            if connection in {"trace", "smart"}:
                root = trace(image) if connection == "trace" else smart(image, 4, 1.0)
                svg = ET.tostring(root, encoding="unicode") + "\n"
            else:
                normalized = BytesIO()
                image.save(normalized, "PNG")
                scene = generate_scene(config, normalized.getvalue(), *image.size)
                svg = render_scene(scene)
        except ProviderError as error:
            self.send_json(502, {"error": str(error)})
            return
        except (ValidationError, ValueError, RecursionError):
            self.send_json(502, {"error": "The generated drawing could not be rendered as a valid VectorLab scene."})
            return
        self.send_data(200, "image/svg+xml", svg.encode())


def save_connections(path, connections):
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(connections, file, indent=2)
            file.write("\n")
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--connections", type=Path, help="Trusted local JSON connection configuration")
    args = parser.parse_args()
    try:
        connections_path = args.connections or ROOT / "connections.json"
        connections = load_connections(connections_path) if args.connections or connections_path.exists() else {}
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))
    server.connections = connections
    server.connections_path = connections_path
    server.settings_lock = Lock()
    server.slots = BoundedSemaphore(2)
    with server:
        print(f"VectorLab is running at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
