"""OAuth 2.1 authentication for Robinhood MCP.

Handles the browser-based OAuth flow, token storage (persisted to disk),
and automatic token refresh. On first run, opens your browser to
Robinhood for authorization. Subsequent runs reuse the stored token.
"""

from __future__ import annotations

import json
import socketserver
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken


TOKEN_FILE = Path(".robin_tokens.json")
CALLBACK_PORT = 3030


# ---------------------------------------------------------------------------
# Persistent token storage (survives restarts)
# ---------------------------------------------------------------------------

class FileTokenStorage(TokenStorage):
    """Token storage backed by a local JSON file."""

    def __init__(self, path: Path = TOKEN_FILE):
        self._path = path
        self._data = self._load()

    def _load(self) -> dict:
        if self._path.exists():
            try:
                return json.loads(self._path.read_text())
            except (json.JSONDecodeError, OSError):
                return {}
        return {}

    def _save(self) -> None:
        self._path.write_text(json.dumps(self._data, indent=2))

    async def get_tokens(self) -> OAuthToken | None:
        raw = self._data.get("tokens")
        if raw:
            return OAuthToken.model_validate(raw)
        return None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._data["tokens"] = tokens.model_dump()
        self._save()

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._data.get("client_info")
        if raw:
            return OAuthClientInformationFull.model_validate(raw)
        return None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._data["client_info"] = client_info.model_dump()
        self._save()


# ---------------------------------------------------------------------------
# OAuth callback server (captures browser redirect)
# ---------------------------------------------------------------------------

class _CallbackHandler(BaseHTTPRequestHandler):
    """HTTP handler that captures the OAuth authorization code."""

    callback_data: dict[str, Any] = {}

    def do_GET(self):
        parsed = urlparse(self.path)
        query_params = parse_qs(parsed.query)

        if "code" in query_params:
            self.callback_data["authorization_code"] = query_params["code"][0]
            self.callback_data["state"] = query_params.get("state", [None])[0]
            self.callback_data["iss"] = query_params.get("iss", [None])[0]
            self.send_response(200)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            body = (
                "<html><body>"
                "<h1>Robin — Authorization Successful</h1>"
                "<p>You can close this window and return to your terminal.</p>"
                "<script>setTimeout(() => window.close(), 3000);</script>"
                "</body></html>"
            )
            self.wfile.write(body.encode())
        elif "error" in query_params:
            self.callback_data["error"] = query_params["error"][0]
            self.send_response(400)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            error_msg = query_params["error"][0]
            body = (
                "<html><body>"
                "<h1>Authorization Failed</h1>"
                "<p>Error: " + error_msg + "</p>"
                "</body></html>"
            )
            self.wfile.write(body.encode())
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args: Any):
        pass  # suppress logs


class CallbackServer:
    """Runs a temporary local HTTP server to capture the OAuth redirect."""

    def __init__(self, port: int = CALLBACK_PORT):
        self.port = port
        self._server: HTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._data: dict[str, Any] = {
            "authorization_code": None,
            "state": None,
            "iss": None,
            "error": None,
        }

    def start(self) -> None:
        data = self._data

        class Handler(_CallbackHandler):
            callback_data = data

        self._server = HTTPServer(("localhost", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self._thread:
            self._thread.join(timeout=2)

    def wait_for_callback(self, timeout: int = 300) -> str:
        start = time.time()
        while time.time() - start < timeout:
            if self._data["authorization_code"]:
                return self._data["authorization_code"]
            if self._data["error"]:
                raise RuntimeError(f"OAuth error: {self._data['error']}")
            time.sleep(0.1)
        raise TimeoutError("Timed out waiting for Robinhood authorization (5 min)")

    @property
    def state(self) -> str | None:
        return self._data["state"]

    @property
    def iss(self) -> str | None:
        return self._data["iss"]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def create_oauth_provider(server_url: str) -> OAuthClientProvider:
    """Create an OAuthClientProvider for Robinhood MCP.

    On first use, opens a browser for Robinhood login.
    On subsequent uses, reuses the stored token (auto-refreshes if needed).
    """
    callback_server = CallbackServer(port=CALLBACK_PORT)

    async def redirect_handler(authorization_url: str) -> None:
        print(f"[auth] Opening browser for Robinhood authorization...")
        webbrowser.open(authorization_url)

    async def callback_handler() -> tuple[str, str | None]:
        callback_server.start()
        print(f"[auth] Waiting for authorization (callback on localhost:{CALLBACK_PORT})...")
        try:
            auth_code = callback_server.wait_for_callback(timeout=300)
            return (auth_code, callback_server.state)
        finally:
            callback_server.stop()

    # Strip /mcp path for the server_url base
    base_url = server_url.replace("/mcp/trading", "").replace("/mcp", "")

    return OAuthClientProvider(
        server_url=base_url,
        client_metadata=OAuthClientMetadata.model_validate({
            "client_name": "Robin Trading Agent",
            "redirect_uris": [f"http://localhost:{CALLBACK_PORT}/callback"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }),
        storage=FileTokenStorage(),
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
    )
