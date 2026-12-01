"""Serve the local VectorLab workspace."""
import argparse
import base64
import binascii
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore, Lock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
import xml.etree.ElementTree as ET

from jsonschema import ValidationError
from PIL import Image, ImageOps, UnidentifiedImageError

from providers import (REVIEW_TIMEOUT, ProviderError, generate_scene, label_parts, load_connections,
                       refine_prompt, refine_scene, review_prompt, review_rounds, review_scene,
                       supports_refine, uses_outlines, validate_connections)
import outlines
import refine
from scene import remove_backgrounds, render_scene
from vectorlab import smart, trace

ROOT = Path(__file__).resolve().parent
MAX_UPLOAD = 16 * 1024 * 1024
MAX_PIXELS = 8_000_000
MAX_SETTINGS = 8192
# A refinement carries the source file, a PNG render, and the scene as JSON.
MAX_REFINE_BODY = 96 * 1024 * 1024
MAX_RENDER = 48 * 1024 * 1024
MAX_SCENE = 2_000_000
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
                {"id": "trace", "label": "Standard Trace", "detail": "Local tracing", "refine": False, "review": 0},
                {"id": "smart", "label": "Smart Geometry", "detail": "Local geometry fitting", "refine": False,
                 "review": 0},
                *({"id": identifier, "label": config["label"], "detail": "AI reconstruction",
                   "refine": supports_refine(config), "review": review_rounds(config)}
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
        if target.path in {"/api/refine", "/api/review"}:
            self.refine(parse_qs(target.query).get("connection", [""])[0], target.path == "/api/review")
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
            image = open_image(data)
        except ImageTooLarge as error:
            self.send_json(413, {"error": str(error)})
            return
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return

        scene = None
        model = None
        notes = []
        try:
            if connection in {"trace", "smart"}:
                root = trace(image) if connection == "trace" else smart(image, 4, 1.0)
                svg = ET.tostring(root, encoding="unicode") + "\n"
            else:
                normalized = BytesIO()
                image.save(normalized, "PNG")
                if uses_outlines(config):
                    # VectorLab traces and fits the geometry; the model only names the parts.
                    measured = outlines.measure(image)
                    plan, model = label_parts(config, normalized.getvalue(), *image.size,
                                              outlines.describe(measured))
                    try:
                        scene, notes = outlines.assemble(measured, plan, plan.get("title"))
                    except ValueError as error:
                        raise ProviderError(f"The agent's part names could not be used: {error}") from error
                else:
                    scene, model = generate_scene(config, normalized.getvalue(), *image.size)
                svg = render_scene(scene)
                notes = notes + clean_background(scene, image)
                if notes:
                    svg = render_scene(scene)
        except ProviderError as error:
            self.send_json(502, {"error": str(error)})
            return
        except (ValidationError, ValueError, RecursionError) as error:
            log_invalid_scene(error)
            self.send_json(502, {"error": "The generated drawing could not be rendered as a valid VectorLab scene."})
            return
        # The scene is returned so the browser can send it back for refinement.
        self.send_json(200, {"svg": svg, "scene": scene, "notes": notes, "model": model})

    def refine(self, connection, review=False):
        """Refine a selected area, or with `review`, run one self-review round after generation."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_REFINE_BODY:
            self.close_connection = True
            self.send_json(413, {"error": "The refinement request is too large."})
            return
        # Read the body before any other rejection so the browser receives the
        # error instead of a reset connection.
        body = self.rfile.read(length)
        config = self.server.connections.get(connection)
        if config is None:
            self.send_json(400, {"error": "Choose a configured AI connection to refine with."})
            return
        if not supports_refine(config):
            self.send_json(400, {"error": f"{config['label']} cannot refine selected areas."})
            return
        if review and not review_rounds(config):
            self.send_json(400, {"error": f"{config['label']} is not set up to review its own output."})
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(400, {"error": "Invalid refinement request."})
            return
        if not self.server.slots.acquire(blocking=False):
            self.send_json(429, {"error": "VectorLab is busy. Try again shortly."})
            return
        try:
            self.run_refinement(config, body, review)
        finally:
            self.server.slots.release()

    def run_refinement(self, config, body, review):
        try:
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError("Invalid refinement request.")
            source = open_image(decode_base64(data.get("source"), MAX_UPLOAD, "source image"))
            render = open_render(decode_base64(data.get("render"), MAX_RENDER, "render"), source.size)
            scene = data.get("scene")
            if not isinstance(scene, dict) or len(json.dumps(scene)) > MAX_SCENE:
                raise ValueError("The current scene is missing or too large.")
            if (scene.get("width"), scene.get("height")) != source.size:
                raise ValueError("The current scene does not match the source image size.")
            try:
                render_scene(scene)
            except (ValidationError, ValueError, RecursionError) as error:
                raise ValueError("The current scene is not a valid VectorLab scene.") from error
            if review:
                regions = refine.clean_regions(data.get("regions"), *source.size)
                rounds = review_rounds(config)
                round_number = data.get("round")
                if not isinstance(round_number, int) or not 1 <= round_number <= rounds:
                    raise ValueError(f"The review round must be 1 to {rounds}.")
                timeout = data.get("timeout", REVIEW_TIMEOUT)
                if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                    raise ValueError("The review timeout must be a number of seconds.")
                timeout = min(max(timeout, 30), REVIEW_TIMEOUT)
            else:
                selection = refine.clean_selection(data.get("selection"), *source.size)
                instruction = refine.clean_instruction(data.get("instruction"))
        except ImageTooLarge as error:
            self.send_json(413, {"error": str(error)})
            return
        except (ValueError, TypeError, RecursionError) as error:
            self.send_json(400, {"error": str(error) or "Invalid refinement request."})
            return

        measured = outlines.measure(source) if uses_outlines(config) else None
        try:
            if review:
                images, layout = refine.prepare_review(source, render, regions)
                prompt = review_prompt(*source.size, scene, layout, round_number, rounds,
                                       measured and outlines.describe(measured))
                revised, model = review_scene(config, prompt, images, *source.size, timeout)
            else:
                images, layout = refine.prepare(source, render, selection)
                prompt = refine_prompt(*source.size, scene, refine.prompt_points(selection),
                                       refine.bounds(selection), instruction, layout,
                                       measured and outlines.describe(measured, layout["crop"]))
                revised, model = refine_scene(config, prompt, images, *source.size)
            svg = render_scene(revised)
            notes = clean_background(revised, source)
            if notes:
                svg = render_scene(revised)
        except ProviderError as error:
            self.send_json(502, {"error": str(error)})
            return
        except (ValidationError, ValueError, RecursionError) as error:
            log_invalid_scene(error)
            self.send_json(502, {"error": "The revised drawing could not be rendered as a valid VectorLab scene."})
            return
        self.send_json(200, {"svg": svg, "scene": revised, "changes": refine.scene_changes(scene, revised),
                             "notes": notes, "model": model})


def clean_background(scene, image):
    """Drop a canvas-filling background a model added over a transparent source."""
    alpha = image.getchannel("A").histogram()
    if sum(alpha[:128]) < 0.1 * image.width * image.height:
        return []
    removed = remove_backgrounds(scene)
    if not removed:
        return []
    return ["Removed a canvas-sized background the model added, because the original is transparent."]


def log_invalid_scene(error):
    """Print why a provider's scene was rejected, for the terminal running the app."""
    if isinstance(error, ValidationError):
        where = "/".join(map(str, error.absolute_path)) or "scene"
        detail = f"{where}: {error.message[:300]}"
    else:
        detail = str(error)[:300]
    print(f"VectorLab: invalid scene: {detail}", file=sys.stderr, flush=True)


class ImageTooLarge(ValueError):
    pass


def open_image(data):
    """Open an uploaded PNG, JPEG, or WebP the same way for generation and refinement."""
    try:
        with Image.open(BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as source:
            if source.width * source.height > MAX_PIXELS:
                raise ImageTooLarge("Choose an image with at most 8 million pixels.")
            return ImageOps.exif_transpose(source).convert("RGBA")
    except ImageTooLarge:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as error:
        raise ValueError("Choose a readable PNG, JPEG, or WebP image.") from error


def open_render(data, size):
    """Open the browser's PNG render of the current SVG at the source size."""
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as render:
            if render.width * render.height > MAX_PIXELS:
                raise ImageTooLarge("The current render is too large.")
            render = render.convert("RGBA")
    except ImageTooLarge:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as error:
        raise ValueError("The current render could not be read.") from error
    return render if render.size == size else render.resize(size, Image.LANCZOS)


def decode_base64(value, limit, name):
    if not isinstance(value, str) or not value or len(value) > (limit + 2) // 3 * 4:
        raise ValueError(f"The {name} is missing or too large.")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"The {name} is not valid base64 data.") from error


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
