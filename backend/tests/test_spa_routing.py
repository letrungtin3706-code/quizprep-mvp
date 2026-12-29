import asyncio
import json
import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app


def asgi_get(asgi_app, path: str) -> tuple[int, dict[str, str], bytes]:
    """Send a real HTTP GET request through the FastAPI ASGI stack without external deps."""

    async def _run():
        status_code = 500
        headers: dict[str, str] = {}
        body_chunks: list[bytes] = []

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": [(b"host", b"testserver")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }

        request_sent = False
        disconnect_event = asyncio.Event()

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnect_event.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal status_code, headers
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers = {
                    k.decode("latin1").lower(): v.decode("latin1")
                    for k, v in message.get("headers", [])
                }
            elif message["type"] == "http.response.body":
                body_chunks.append(message.get("body", b""))

        await asgi_app(scope, receive, send)
        return status_code, headers, b"".join(body_chunks)

    return asyncio.run(_run())


class TestSpaRoutingFallback(unittest.TestCase):
    def test_spa_routes_return_index_html(self):
        for path in (
            "/",
            "/exams",
            "/collections",
            "/create",
            "/mix",
            "/history",
            "/settings",
            "/exam/1",
            "/exam/12/",
            "/collection/1",
            "/collection/5/",
        ):
            status, headers, body = asgi_get(app, path)
            text = body.decode("utf-8", errors="replace")
            self.assertEqual(status, 200, f"Expected 200 for {path}, got {status}")
            self.assertIn("text/html", headers.get("content-type", ""))
            self.assertIn('id="view-home"', text)
            self.assertIn("/app.js", text)

    def test_admin_route_still_serves_admin_html(self):
        for path in ("/admin", "/admin/", "/admin.html"):
            status, headers, body = asgi_get(app, path)
            text = body.decode("utf-8", errors="replace")
            self.assertEqual(status, 200, f"Expected 200 for {path}, got {status}")
            self.assertIn("text/html", headers.get("content-type", ""))
            self.assertIn('id="admin-gate-view"', text)
            self.assertIn("/admin.js", text)

    def test_static_assets_still_served(self):
        css_status, css_headers, _ = asgi_get(app, "/styles.css")
        self.assertEqual(css_status, 200)
        self.assertIn("text/css", css_headers.get("content-type", ""))

        js_status, _, _ = asgi_get(app, "/app.js")
        self.assertEqual(js_status, 200)

    def test_non_existent_api_route_returns_json_404(self):
        status, headers, body = asgi_get(app, "/api/non-existent-route")
        self.assertEqual(status, 404)
        self.assertIn("application/json", headers.get("content-type", ""))
        self.assertEqual(json.loads(body.decode("utf-8")), {"detail": "Not Found"})


if __name__ == "__main__":
    unittest.main()
