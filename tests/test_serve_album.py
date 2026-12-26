# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. EchoFrame; Section 7 attribution terms in ATTRIBUTION.md.
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import ProxyHandler, Request, build_opener

import numpy as np

from echoframe.serve_album import WEB, AlbumServer, Handler


class AlbumServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.photos = self.root / "photos"
        self.photos.mkdir()
        (self.photos / "sample space.jpg").write_bytes(b"test-jpeg")
        (self.photos / "secret.txt").write_text("not a photo")
        (self.root / "outside.jpg").write_bytes(b"private")
        (self.photos / "linked.jpg").symlink_to(self.root / "outside.jpg")
        self.server = AlbumServer(("127.0.0.1", 0), self.photos)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:" + str(self.server.server_port)
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def get(self, path):
        return self.opener.open(self.url + path, timeout=2)

    def post_json(self, path, payload):
        req = Request(
            self.url + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return self.opener.open(req, timeout=2)

    def test_long_poll_wakes_and_replays_only_unseen_commands(self):
        with self.get("/api/state") as response:
            state = json.load(response)
        changes = "/api/changes?session=" + state["session"] + "&revision=1&after="
        with ThreadPoolExecutor() as pool:
            waiting = pool.submit(self.get, changes + "0")
            with self.post_json("/api/control", {"action": "next"}):
                pass
            with waiting.result(timeout=2) as response:
                self.assertEqual(json.load(response)["commands"][0]["seq"], 1)
        for action in ["next", "prev", "goto", "next"]:
            with self.post_json("/api/control", {"action": action, "slide_id": "sample space.jpg"}):
                pass
        with self.get(changes + "1") as response:
            replay = json.load(response)
        self.assertEqual([cmd["action"] for cmd in replay["commands"]], ["next", "prev", "goto", "next"])
        self.assertEqual([cmd["seq"] for cmd in replay["commands"]], [2, 3, 4, 5])
        with self.get(changes + "5") as response:
            self.assertEqual(json.load(response)["commands"], [])
        with self.get("/api/changes?session=prior&revision=6&after=12") as response:
            self.assertEqual(len(json.load(response)["commands"]), 5)

    def test_closed_subscriber_ends_connection(self):
        from unittest.mock import Mock

        handler = Mock()
        handler.wfile.write.side_effect = BrokenPipeError
        Handler.send(handler, b"{}")
        self.assertIs(handler.close_connection, True)
        handler.wfile.write.side_effect = ValueError("internal error")
        with self.assertRaisesRegex(ValueError, "internal error"):
            Handler.send(handler, b"{}")

    def test_heartbeat_distinguishes_foreground_from_generic_status(self):
        with self.get("/api/state?role=display"):
            pass
        with self.get("/api/status") as response:
            self.assertNotIn("last_foreground", json.load(response)["clients"][0])
        with self.get("/api/ping?role=display&foreground=1"):
            pass
        with self.get("/api/status") as response:
            foreground = json.load(response)["clients"][0]["last_foreground"]
        with self.get("/api/ping?role=display"):
            pass
        with self.get("/api/status") as response:
            self.assertEqual(json.load(response)["clients"][0]["last_foreground"], foreground)

    def test_manifest_and_photo(self):
        with self.get("/api/photos") as r:
            data = json.load(r)
        self.assertFalse(data["demo"])
        self.assertEqual(data["photos"], [{"src": "/photos/sample%20space.jpg", "label": "sample space"}])
        with self.get(data["photos"][0]["src"]) as r:
            self.assertEqual(r.read(), b"test-jpeg")
            self.assertEqual(r.headers["Content-Type"], "image/jpeg")

    def test_no_arbitrary_file_access(self):
        for path in [
            "/photos/../outside.jpg",
            "/photos/%2e%2e%2foutside.jpg",
            "/photos/linked.jpg",
            "/photos/secret.txt",
            "/echoframe/serve_album.py",
            "/photos/%2fetc%2fpasswd",
        ]:
            with self.subTest(path=path), self.assertRaises(HTTPError) as error:
                self.get(path)
            self.assertEqual(error.exception.code, 404)

    def test_gallery_remote_navigation(self):
        evaluate_link = """
            const [page, href, script] = process.argv.slice(1);
            const location = new URL(page);
            const link = { href: new URL(href, location).href };
            const document = { getElementById: id => ({ "other-view": link })[id] };
            eval(script);
            process.stdout.write(link.href);
        """
        for page, target in [("gallery", "remote"), ("remote", "gallery")]:
            for url in [self.url + "/" + page, (WEB / (page + ".html")).as_uri()]:
                with self.subTest(url=url), self.opener.open(url) as response:
                    html = response.read().decode()
                    href = re.search(r'id="other-view" href="([^"]+)"', html)[1]
                    script = re.search(r"<script>(.*?)</script>", html, re.S)[1]
                    link = subprocess.check_output(
                        ["node", "-e", evaluate_link, url, href, script], text=True
                    )
                    expected = target + ".html" if url.endswith(".html") else target
                    self.assertEqual(link, urljoin(url, expected))
                    with self.opener.open(link) as destination:
                        self.assertEqual(destination.read(), (WEB / (target + ".html")).read_bytes())

    def test_gallery_hide_removes_only_the_selected_search_result(self):
        script = """
            const assert = require('node:assert/strict');
            const { setImmediate: nextTurn } = require('node:timers/promises');
            const nodes = {};
            const element = () => ({
                children: [], clears: 0, classList: { remove() {} }, focus() {},
                set innerHTML(value) { this.children = []; this.clears++; },
                append(...children) { this.children.push(...children); },
                appendChild(child) { this.children.push(child); },
            });
            global.document = {
                getElementById: id => nodes[id] ??= element(),
                querySelectorAll: () => [], createElement: element, addEventListener() {},
            };
            global.setTimeout = () => {};
            const slides = [{ id: 'first', label: 'First' }, { id: 'second', label: 'Second' }];
            const response = data => ({ ok: true, json: () => data });
            const requests = [];
            global.fetch = async (path, options) => {
                if (path === '/api/album') return response({ slides });
                if (path.startsWith('/api/search?')) return response({ results: slides });
                assert.equal(path, '/api/hide');
                assert.equal(options.method, 'POST');
                requests.push(JSON.parse(options.body));
                return response({});
            };
            require(process.argv[1]);
            setImmediate(async () => {
                document.getElementById('search-input').value = 'coast';
                nodes['search-form'].onsubmit({ preventDefault() {} });
                await nextTurn();
                const wall = nodes['photo-wall'];
                wall.children[0].onclick();
                const clearsBeforeHide = wall.clears;
                const hiding = nodes['lb-hide'].onclick();
                nodes['lb-close'].onclick();
                wall.children[1].onclick();
                await hiding;
                assert.deepEqual(requests, [{ id: 'first', hidden: true }]);
                assert.equal(nodes.toast.textContent, 'Hidden from ambient frame.');
                assert.equal(nodes.lightbox.hidden, true);
                assert.match(nodes['view-count'].textContent, /^1 .*“coast”$/);
                assert.equal(wall.clears, clearsBeforeHide + 1);
                assert.equal(wall.children.length, 1);
                wall.children[0].onclick();
                assert.equal(nodes['lb-title'].textContent, 'Second');
            });
        """
        subprocess.run(["node", "-e", script, str(WEB / "gallery.js")], check=True)

    def test_remote_keeps_current_slide_after_rejected_hide(self):
        script = """
            const assert = require('node:assert/strict');
            const nodes = {};
            const element = () => ({ classList: { remove() {} }, style: {}, append() {}, appendChild() {} });
            global.document = {
                getElementById: id => nodes[id] ??= element(),
                querySelectorAll: () => [],
                createElement: element,
            };
            global.setInterval = global.setTimeout = () => {};
            const slides = [{ id: 'first' }, { id: 'current' }];
            const clients = [{ role: 'display', current_slide: 'current' }];
            let status;
            let stateReads = 0;
            global.fetch = async (path, options) => {
                if (path === '/api/state') {
                    stateReads++;
                    return { ok: true, json: () => ({ slides }) };
                }
                if (path === '/api/status') return { ok: true, json: () => ({ clients }) };
                assert.equal(path, '/api/hide');
                assert.deepEqual(JSON.parse(options.body), { id: 'current', hidden: true });
                return { ok: status === 200, status };
            };
            require(process.argv[1]);
            setImmediate(async () => {
                for (status of [404, 500]) {
                    await nodes['btn-hide-current'].onclick();
                    assert.match(nodes.toast.textContent, /Failed to hide slide/);
                    assert.ok(nodes.toast.textContent.includes(String(status)));
                    assert.equal(stateReads, 1);
                }
                status = 200;
                await nodes['btn-hide-current'].onclick();
                assert.equal(stateReads, 2);
                assert.equal(nodes.toast.textContent, 'Hidden slide from ambient frame.');
            });
        """
        subprocess.run(["node", "-e", script, str(WEB / "remote.js")], check=True)

    def test_assets_and_diagnostics(self):
        with self.get("/") as r:
            self.assertIn(b"Start album", r.read())
        with self.get("/gallery") as r:
            gallery_html = r.read()
            self.assertIn(b"Home Gallery", gallery_html)
            self.assertIn(b'id="search-error"', gallery_html)
        with self.get("/remote") as r:
            remote_html = r.read()
            self.assertIn(b"Frame Remote", remote_html)
            self.assertIn(b'id="now-playing"', remote_html)
        with self.get("/gallery.js") as r:
            gallery_js = r.read()
            self.assertIn(b"Search failed for", gallery_js)
        with self.get("/remote.js") as r:
            remote_js = r.read()
            self.assertIn(b"Frame status unavailable", remote_js)
        with self.get("/app.css") as r:
            app_css = r.read()
            self.assertIn(b"minmax(min(290px, 100%), 1fr)", app_css)
            self.assertIn(b"font-size: 16px;", app_css)
        with self.get("/api/ping") as r:
            self.assertTrue(json.load(r)["ok"])
        with self.get("/api/status") as r:
            self.assertEqual(len(json.load(r)["clients"]), 1)
        with self.get("/silence.wav") as r:
            self.assertTrue(r.read().startswith(b"RIFF"))
        with self.get("/sw.js") as r:
            self.assertIn(b"PRECACHE_SLIDES", r.read())
            self.assertIn("noindex", r.headers.get("X-Robots-Tag", ""))
        with self.get("/robots.txt") as r:
            self.assertIn(b"Disallow: /", r.read())

    def test_demo_without_photos(self):
        self.server.photos = None
        with self.get("/api/photos") as r:
            self.assertEqual(json.load(r), {"demo": True, "photos": []})


class CuratedAlbumServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.album = self.root / "album"
        (self.album / "photos").mkdir(parents=True)
        (self.album / "diptychs").mkdir(parents=True)
        (self.album / "photos" / "p_001.jpg").write_bytes(b"single-jpg")
        (self.album / "diptychs" / "d_001.jpg").write_bytes(b"diptych-jpg")
        (self.root / "outside.jpg").write_bytes(b"secret")
        (self.album / "diptychs" / "sym.jpg").symlink_to(self.root / "outside.jpg")

        manifest = {
            "version": 2,
            "channels": [
                {"id": "smart_frame", "name": "Ambient Mix", "description": "Default"},
                {"id": "featured", "name": "Featured", "description": "Top"},
                {"id": "family", "name": "Family & Friends", "description": "Family"},
                {"id": "diptychs", "name": "Portrait Diptychs", "description": "Pairs"},
            ],
            "stats": {"curated_photos": 1, "diptych_slides": 1},
            "photos": [{"id": "p_001", "src": "/photos/p_001.jpg", "resolution_tier": "thumb_640"}],
            "slides": [
                {
                    "id": "d_001",
                    "kind": "diptych",
                    "member_ids": ["p_001", "p_002"],
                    "src": "/diptychs/d_001.jpg",
                    "display_caption": "Snowy alpine ski ridge",
                    "date_label": "Feb 2025",
                    "age_badge": "",
                    "accent_rgb": [40, 58, 82],
                    "channels": ["featured", "diptychs"],
                    "tags": ["ski", "snow", "mountain"],
                    "in_default_frame": True,
                    "frame_score": 9.1,
                },
                {
                    "id": "p_001",
                    "photo_id": "p_001",
                    "kind": "single",
                    "src": "/photos/p_001.jpg",
                    "display_caption": "Warm morning smile",
                    "date_label": "Oct 2026",
                    "age_badge": "6 mos",
                    "accent_rgb": [92, 74, 54],
                    "channels": ["family"],
                    "tags": ["baby", "smile"],
                    "in_default_frame": True,
                    "frame_score": 8.4,
                },
            ],
        }
        (self.album / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        vecs = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32)
        np.savez_compressed(self.album / "album_embeddings.npz", ids=np.array(["d_001", "p_001"]), vectors=vecs)

        # Point gateway to unreachable port to verify clean lexical fallback when offline
        self.server = AlbumServer(("127.0.0.1", 0), self.album, gateway_url="http://127.0.0.1:9")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:" + str(self.server.server_port)
        self.opener = build_opener(ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def get(self, path):
        return self.opener.open(self.url + path, timeout=2)

    def post_json(self, path, payload):
        req = Request(
            self.url + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return self.opener.open(req, timeout=2)

    def test_curated_state_control_hide_and_diptych_security(self):
        with self.get("/api/state?role=display&slide=d_001") as r:
            st = json.load(r)
        self.assertTrue(st["curated"])
        self.assertEqual(len(st["slides"]), 2)

        with self.get("/diptychs/d_001.jpg") as r:
            self.assertEqual(r.read(), b"diptych-jpg")

        for bad in ["/diptychs/../outside.jpg", "/diptychs/sym.jpg"]:
            with self.assertRaises(HTTPError) as err:
                self.get(bad)
            self.assertEqual(err.exception.code, 404)

        # Channel switch + interval update via /api/control
        with self.post_json("/api/control", {"channel": "family", "interval_sec": 30}) as r:
            ctrl = json.load(r)
        self.assertEqual(ctrl["state"]["active_channel"], "family")
        self.assertEqual(ctrl["state"]["interval_sec"], 30)
        self.assertEqual([s["id"] for s in ctrl["state"]["slides"]], ["p_001"])

        # Lexical fallback search works even when local OpenAI gateway is unreachable
        with self.get("/api/search?q=alpine+ski") as r:
            sres = json.load(r)
        self.assertEqual(sres["results"][0]["id"], "d_001")

        # Hiding p_001 also hides diptych d_001 because p_001 is a member of d_001
        with self.post_json("/api/hide", {"id": "p_001", "hidden": True}) as r:
            hres = json.load(r)
        self.assertEqual(hres["state"]["slides"], [])

    def test_zero_key_custom_embedding_search_and_dimension_guard(self):
        seen_models = []
        return_vec = [0.0, 1.0, 0.0]

        class EmbedStub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
                seen_models.append((body.get("model"), self.headers.get("Authorization")))
                raw = json.dumps({"data": [{"index": 0, "embedding": return_vec}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        stub = ThreadingHTTPServer(("127.0.0.1", 0), EmbedStub)
        t = threading.Thread(target=stub.serve_forever, daemon=True)
        t.start()
        try:
            manifest_path = self.album / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["embedding_model"] = "google/siglip2-so400m-patch14-384"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            srv = AlbumServer(
                ("127.0.0.1", 0),
                self.album,
                gateway_url=f"http://127.0.0.1:{stub.server_port}/v1",
                api_key="",
            )
            res = srv.semantic_search("cozy moment")
            self.assertEqual(res["mode"], "colab_embeddings")
            self.assertEqual(res["results"][0]["id"], "p_001")
            self.assertEqual(seen_models[0], ("google/siglip2-so400m-patch14-384", None))

            # Mismatched query dimension falls back cleanly to lexical search instead of raising ValueError
            return_vec = [1.0, 0.0, 0.0, 0.0, 0.0]
            srv._query_vec_cache.clear()
            fallback = srv.semantic_search("alpine ski")
            self.assertEqual(fallback["mode"], "lexical_fallback")
            self.assertEqual(fallback["results"][0]["id"], "d_001")
            srv.server_close()
        finally:
            stub.shutdown()
            stub.server_close()

    def test_api_key_isolation_and_siglip2_never_sent_to_openai(self):
        import os
        from unittest.mock import patch

        # OPENAI_API_KEY must NEVER leak to an untrusted Colab/tunnel URL when COLAB_API_KEY is unset
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-super-secret"}, clear=True):
            srv_colab = AlbumServer(
                ("127.0.0.1", 0),
                self.album,
                gateway_url="https://tunnel.trycloudflare.com/v1",
            )
            try:
                self.assertEqual(srv_colab.api_key, "")
            finally:
                srv_colab.server_close()

        # COLAB_API_KEY must NEVER be sent to https://api.openai.com/v1
        with patch.dict(os.environ, {"COLAB_API_KEY": "colab-secret"}, clear=True):
            srv_openai = AlbumServer(
                ("127.0.0.1", 0),
                self.album,
                gateway_url="https://api.openai.com/v1",
            )
            try:
                self.assertEqual(srv_openai.api_key, "")
            finally:
                srv_openai.server_close()

        # Explicit api_key is honored
        with patch.dict(os.environ, {}, clear=True):
            srv_explicit = AlbumServer(
                ("127.0.0.1", 0),
                self.album,
                gateway_url="https://tunnel.trycloudflare.com/v1",
                api_key="explicit-tunnel-key",
            )
            try:
                self.assertEqual(srv_explicit.api_key, "explicit-tunnel-key")
            finally:
                srv_explicit.server_close()

        # Colab SigLIP2 embedding_model must NOT be sent to api.openai.com/v1/embeddings
        manifest_path = self.album / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["embedding_model"] = "google/siglip2-so400m-patch14-384"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "sk-real-key"}, clear=True),
            patch("echoframe.serve_album.urllib.request.urlopen", side_effect=AssertionError("must not call OpenAI with SigLIP2")),
        ):
            srv_guard = AlbumServer(
                ("127.0.0.1", 0),
                self.album,
                gateway_url="https://api.openai.com/v1",
            )
            try:
                self.assertEqual(srv_guard.api_key, "sk-real-key")
                res = srv_guard.semantic_search("alpine ski")
                self.assertEqual(res["mode"], "lexical_fallback")
                self.assertEqual(res["results"][0]["id"], "d_001")
            finally:
                srv_guard.server_close()

        # OpenAI model on api.openai.com returns mode='openai_embeddings' and sends OPENAI_API_KEY
        manifest["embedding_model"] = "text-embedding-3-large"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        seen_headers = []

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"data": [{"index": 0, "embedding": [0.0, 1.0, 0.0]}]}).encode("utf-8")

        def fake_open(req, timeout=0):
            seen_headers.append((req.full_url, dict(req.header_items())))
            return _FakeResp()

        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "sk-real-key", "COLAB_API_KEY": "colab-wrong"}, clear=True),
            patch("echoframe.serve_album.urllib.request.urlopen", side_effect=fake_open),
        ):
            srv_oa = AlbumServer(
                ("127.0.0.1", 0),
                self.album,
                gateway_url="https://api.openai.com/v1",
            )
            try:
                res = srv_oa.semantic_search("cozy moment")
                self.assertEqual(res["mode"], "openai_embeddings")
                self.assertEqual(res["results"][0]["id"], "p_001")
                self.assertEqual(seen_headers[0][1].get("Authorization"), "Bearer sk-real-key")
            finally:
                srv_oa.server_close()


def test_player_queue_resume_replay_and_display_resolution():
    subprocess.run(["node", "tests/player.cjs"], cwd=Path(__file__).parents[1], check=True)


def test_service_worker_enforces_cache_limits():
    subprocess.run(["node", "tests/cache.cjs"], cwd=Path(__file__).parents[1], check=True)


if __name__ == "__main__":
    unittest.main()
