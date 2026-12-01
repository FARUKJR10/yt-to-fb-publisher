"""Loopback file server for direct attach (v1.4.11).

Chromium in Qt WebEngine refuses the file chooser from programmatic
JS clicks ("File chooser dialog can only be shown with a user
activation") — proven on this VM: every JS-click variant scored 0
``chooseFiles`` calls, and the owner's Parts 1-13 all failed with
"file chooser never opened". So the app no longer opens a chooser at
all: it serves the part file over loopback and the page fetches it and
assigns it to the file input with a DataTransfer (proven on this VM
against a real https page — the input held the file, no dialog, no
user activation needed).

The server binds loopback only (127.0.0.1, never a LAN address),
serves ONLY files under ``root`` (any path escaping the root is
refused with 404), and answers CORS (``Access-Control-Allow-Origin:
*``) so the https Facebook page may fetch from it. It streams files
in chunks — a several-hundred-MB part is never loaded whole into
memory on the server side.
"""

from __future__ import annotations

import mimetypes
import shutil
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class LoopbackFileServer:
    """Threaded HTTP server rooted at one directory, loopback only."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int | None = None

    @property
    def base_url(self) -> str | None:
        """e.g. ``http://127.0.0.1:54321`` once started, else None."""
        if self.port is None:
            return None
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        """Bind an ephemeral loopback port and serve in a daemon thread."""
        if self._httpd is not None:
            return
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler name
                server._handle(self)

            def do_OPTIONS(self):  # noqa: N802 - BaseHTTPRequestHandler name
                server._handle_options(self)

            def log_message(self, *args):  # noqa: N802 - keep the log quiet
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop serving. Safe to call more than once, or never started."""
        httpd, self._httpd = self._httpd, None
        self.port = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()

    def url_for(self, path: str | Path) -> str | None:
        """Public loopback URL for a file under root, else None.

        None when the server is not started, or when ``path`` is not
        under the root — such files are never served, so no URL exists
        for them.
        """
        if self.base_url is None:
            return None
        try:
            rel = Path(path).resolve().relative_to(self.root)
        except (ValueError, RuntimeError):
            return None
        quoted = "/".join(urllib.parse.quote(part) for part in rel.parts)
        return f"{self.base_url}/{quoted}"

    def _resolve(self, url_path: str) -> Path | None:
        """Map a request path to a file under root, else None."""
        raw = urllib.parse.unquote(url_path.split("?", 1)[0].split("#", 1)[0])
        rel = raw.lstrip("/")
        if not rel or ".." in Path(rel).parts:
            return None
        try:
            target = (self.root / rel).resolve()
        except RuntimeError:
            return None
        if target != self.root and self.root not in target.parents:
            return None
        if not target.is_file():
            return None
        return target

    def _handle_options(self, handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(204)
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        handler.send_header("Access-Control-Allow-Headers", "*")
        handler.end_headers()

    def _handle(self, handler: BaseHTTPRequestHandler) -> None:
        target = self._resolve(handler.path)
        if target is None:
            handler.send_response(404)
            handler.send_header("Access-Control-Allow-Origin", "*")
            handler.end_headers()
            return
        mime, _ = mimetypes.guess_type(str(target))
        handler.send_response(200)
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.send_header("Content-Type", mime or "application/octet-stream")
        handler.send_header("Content-Length", str(target.stat().st_size))
        handler.end_headers()
        with target.open("rb") as fh:
            shutil.copyfileobj(fh, handler.wfile, length=1024 * 256)
