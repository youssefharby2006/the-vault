"""The built UI served at `/`, and the guard that keeps other sites off the API."""

import base64
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from starlette.datastructures import Headers

import api
from orchestration.state import VaultState
from webui.request_guard import allowed_origins_from_env, is_cross_site
from webui.static_site import IMMUTABLE, content_security_policy, mount_frontend

THEME_SCRIPT = '\n  document.documentElement.setAttribute("data-theme", "dark");\n'
SHELL = (
    "<!doctype html><html><head>"
    f"<script>{THEME_SCRIPT}</script>"
    '<script type="module" crossorigin src="/assets/index-abc123.js"></script>'
    '</head><body><div id="root"></div></body></html>'
)


def sha256_source(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return f"'sha256-{base64.b64encode(digest).decode()}'"


class StaticSiteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "secret.txt").write_text("outside the build", encoding="utf-8")
        self.dist = root / "dist"
        (self.dist / "assets").mkdir(parents=True)
        # Bytes, not text: write_text would turn \n into \r\n on Windows, and
        # the policy's hash is over the exact bytes served.
        (self.dist / "index.html").write_bytes(SHELL.encode("utf-8"))
        (self.dist / "assets" / "index-abc123.js").write_text(
            "console.log(1);", encoding="utf-8"
        )
        (self.dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")

        self.app = FastAPI()

        @self.app.get("/api/ping")
        def ping() -> dict:
            return {"pong": True}

        self.mounted = mount_frontend(self.app, self.dist)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        self.tmp.cleanup()

    def assert_shell(self, response: httpx.Response) -> None:
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/html"))
        self.assertEqual(response.text, SHELL)
        self.assertEqual(response.headers["cache-control"], "no-cache")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["x-frame-options"], "DENY")

    async def test_root_serves_the_shell_with_a_policy_for_its_own_script(self):
        self.assertTrue(self.mounted)
        response = await self.client.get("/")
        self.assert_shell(response)
        policy = response.headers["content-security-policy"]
        self.assertIn(f"script-src 'self' {sha256_source(THEME_SCRIPT)}", policy)
        self.assertIn("connect-src 'self'", policy)
        self.assertIn("frame-ancestors 'none'", policy)

    async def test_client_routes_fall_back_to_the_shell(self):
        for path in ("/ask", "/ask?c=conv_1", "/documents/42", "/index.html"):
            with self.subTest(path=path):
                self.assert_shell(await self.client.get(path))

    async def test_hashed_assets_are_cached_for_good(self):
        response = await self.client.get("/assets/index-abc123.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["content-type"])
        self.assertEqual(response.headers["cache-control"], IMMUTABLE)
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    async def test_other_files_are_revalidated(self):
        response = await self.client.get("/favicon.svg")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-cache")

    async def test_a_missing_file_is_a_404_not_the_shell(self):
        for path in ("/assets/index-old999.js", "/fonts/InterVariable.woff2"):
            with self.subTest(path=path):
                response = await self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn("<div id=\"root\">", response.text)

    async def test_api_routes_win_and_unknown_api_paths_stay_json(self):
        self.assertEqual((await self.client.get("/api/ping")).json(), {"pong": True})
        for path in ("/api/missing", "/api"):
            with self.subTest(path=path):
                response = await self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), {"detail": "Not Found"})

    async def test_writes_to_the_ui_are_refused(self):
        response = await self.client.post("/ask", content=b"{}")
        self.assertEqual(response.status_code, 405)

    async def test_nothing_outside_the_build_is_served(self):
        for path in ("/..%2fsecret.txt", "/assets/..%2f..%2fsecret.txt"):
            with self.subTest(path=path):
                response = await self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn("outside the build", response.text)

    async def test_head_is_answered(self):
        self.assertEqual((await self.client.head("/")).status_code, 200)

    async def test_no_build_means_api_only(self):
        with tempfile.TemporaryDirectory() as empty:
            app = FastAPI()
            self.assertFalse(mount_frontend(app, Path(empty)))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
            ) as client:
                self.assertEqual((await client.get("/")).status_code, 404)

    def test_policy_hashes_the_script_as_the_browser_parses_it(self):
        # Found in headless Edge: a CRLF checkout hashed the raw bytes, and the
        # browser, which hashes after turning CRLF into LF, blocked the script.
        policy = content_security_policy(SHELL.replace("\n", "\r\n"))
        self.assertIn(sha256_source(THEME_SCRIPT), policy)

    def test_policy_without_inline_scripts_allows_only_this_origin(self):
        policy = content_security_policy(
            '<script type="module" src="/assets/a.js"></script>'
        )
        self.assertIn("script-src 'self';", policy)


class CrossSiteRuleTests(unittest.TestCase):
    def check(self, method="POST", allowed=frozenset(), **headers) -> bool:
        raw = {name.replace("_", "-"): value for name, value in headers.items()}
        return is_cross_site(method, Headers(raw), allowed)

    def test_reads_are_never_refused(self):
        for method in ("GET", "HEAD", "OPTIONS"):
            with self.subTest(method=method):
                self.assertFalse(
                    self.check(method, origin="https://evil.test", sec_fetch_site="cross-site")
                )

    def test_fetch_metadata_decides_when_present(self):
        for site, refused in (
            ("cross-site", True), ("same-site", True),
            ("same-origin", False), ("none", False),
        ):
            with self.subTest(site=site):
                self.assertIs(self.check(sec_fetch_site=site, host="vault.test"), refused)

    def test_non_browser_clients_pass(self):
        self.assertFalse(self.check(host="127.0.0.1:8000"))

    def test_origin_is_compared_with_the_host_for_older_browsers(self):
        self.assertTrue(self.check(origin="https://evil.test", host="vault.ts.net"))
        self.assertFalse(self.check(origin="https://vault.ts.net", host="vault.ts.net"))
        self.assertFalse(self.check(
            origin="https://vault.ts.net", host="127.0.0.1:8000",
            x_forwarded_host="vault.ts.net",
        ))
        self.assertTrue(self.check(origin="null", host="vault.ts.net"))

    def test_a_listed_origin_is_accepted_cross_site(self):
        allowed = frozenset({"https://vault-ui.vercel.app"})
        self.assertFalse(self.check(
            allowed=allowed, origin="https://vault-ui.vercel.app",
            sec_fetch_site="cross-site",
        ))

    def test_allowed_origins_are_read_from_the_environment(self):
        with patch.dict(os.environ, {"CORS_ALLOWED_ORIGINS": ""}):
            self.assertEqual(allowed_origins_from_env(), frozenset())
        with patch.dict(os.environ, {
            "CORS_ALLOWED_ORIGINS": " https://a.test/ , http://localhost:5173,,",
        }):
            self.assertEqual(
                allowed_origins_from_env(),
                frozenset({"https://a.test", "http://localhost:5173"}),
            )


class ApiGuardTests(unittest.IsolatedAsyncioTestCase):
    """The guard as wired into the real app, in front of a counting graph."""

    async def asyncSetUp(self):
        self.auth = patch.object(api.auth_config, "ENFORCE", False)
        self.auth.start()
        self.addCleanup(self.auth.stop)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app), base_url="http://vault.test",
        )
        self.calls = 0

        def answer(state):
            self.calls += 1
            writer = get_stream_writer()
            writer({"event": "token", "data": {"text": "Hello"}})
            return {"final_answer": "Hello", "sources": []}

        builder = StateGraph(VaultState)
        builder.add_node("final_stream", answer)
        builder.add_edge(START, "final_stream")
        builder.add_edge("final_stream", END)
        self.graph = builder.compile()

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_a_cross_site_question_never_reaches_the_graph(self):
        # text/plain is the case that needs no CORS preflight.
        with patch.object(api, "compiled_graph", self.graph):
            response = await self.client.post(
                "/api/ask",
                content=b'{"question": "Question"}',
                headers={
                    "content-type": "text/plain",
                    "origin": "https://evil.test",
                    "sec-fetch-site": "cross-site",
                },
            )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "cross_site_request")
        self.assertEqual(self.calls, 0)

    async def test_the_served_page_and_server_clients_are_answered_once(self):
        cases = (
            {"origin": "http://vault.test", "sec-fetch-site": "same-origin"},
            {},
        )
        for headers in cases:
            with self.subTest(headers=headers):
                self.calls = 0
                with patch.object(api, "compiled_graph", self.graph):
                    response = await self.client.post(
                        "/api/ask", json={"question": "Question"}, headers=headers,
                    )
                self.assertEqual(response.status_code, 200)
                self.assertIn("event: done\n", response.text)
                self.assertEqual(self.calls, 1)

    async def test_a_cross_site_upload_is_refused(self):
        response = await self.client.post(
            "/api/upload",
            files={"file": ("a.txt", b"text", "text/plain")},
            headers={"origin": "https://evil.test", "sec-fetch-site": "cross-site"},
        )
        self.assertEqual(response.status_code, 403)

    async def test_no_cross_origin_access_is_granted_by_default(self):
        response = await self.client.options(
            "/api/ask",
            headers={
                "origin": "https://evil.test",
                "access-control-request-method": "POST",
            },
        )
        self.assertNotIn("access-control-allow-origin", response.headers)

    async def test_health_reports_whether_the_ui_is_served(self):
        response = await self.client.get("/api/health")
        self.assertIs(response.json()["frontend"], api.frontend_mounted)


if __name__ == "__main__":
    unittest.main()
