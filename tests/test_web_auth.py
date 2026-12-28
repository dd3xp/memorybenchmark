from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.parse import urlencode

from memorybenchmark.server import make_server
from memorybenchmark.web_auth import PinAuth, SESSION_SECONDS, save_pin


class WebAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "web-auth.json"
        self.pin = "031479"
        save_pin(self.config, self.pin)
        self.server = make_server(port=0, log_root=self.root / "logs", auth_file=self.config)
        self.clock = time.time()
        self.server.auth.clock = lambda: self.clock
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = ""

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def restart_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.server = make_server(port=0, log_root=self.root / "logs", auth_file=self.config)
        self.server.auth.clock = lambda: self.clock
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def request(self, path, method="GET", data=None, headers=None, cookie=None):
        values = dict(headers or {})
        if cookie is not None:
            values["Cookie"] = cookie
        body = None
        if data is not None:
            values.setdefault("Content-Type", "application/json")
            body = json.dumps(data) if values["Content-Type"] == "application/json" else data
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.request(method, path, body=body, headers=values)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def login(self):
        status, headers, body = self.request("/login", "POST", {"pin": self.pin})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        return headers

    def test_versioned_geography_is_authenticated_compressed_and_privately_cached(self):
        import gzip
        metadata=json.loads((Path(__file__).resolve().parents[1]/'memorybenchmark/static/world-gpu.json').read_bytes())
        url=metadata['regions']['capulin-easy']['context']['url']
        self.assertEqual(self.request(url)[0],303)
        self.login()
        status,plain_headers,plain=self.request(url,cookie=self.cookie)
        self.assertEqual(status,200)
        status,headers,encoded=self.request(url,headers={'Accept-Encoding':'gzip'},cookie=self.cookie)
        self.assertEqual(status,200)
        self.assertEqual(headers['Content-Encoding'],'gzip')
        self.assertEqual(gzip.decompress(encoded),plain)
        self.assertEqual(headers['Cache-Control'],'private, max-age=31536000, immutable')
        self.assertEqual(headers['Vary'],'Accept-Encoding')
        self.assertEqual(headers['Content-Security-Policy'],plain_headers['Content-Security-Policy'])
        self.assertEqual(self.request('/world-atlas.js',cookie=self.cookie)[1]['Cache-Control'],'no-store')

    def test_unauthenticated_requests_cannot_read_or_change_games(self):
        for path in ("/", "/watch", "/play", "/easy20", "/field.js", "/field.css", "/field-terrain.svg", "/design", "/design.js", "/design.css", "/watch.js", "/app.js", "/watch.css", "/style.css", "/play.css", "/scene.js", "/terrain-ground.png", "/maps.js", "/lake.svg"):
            status, headers, body = self.request(path)
            self.assertEqual(status, 303, path)
            self.assertTrue(headers["Location"].startswith("/login"))
            self.assertEqual(body, b"")
        for path in ("/api/field/observation?instance_id=anything", "/api/field/design?instance_id=anything", "/health", "/api/watch/runs", "/api/watch/run?id=anything", "/api/tasks", "/api/design?scenario=lake-easy", "/api/observation", "/api/atlas?instance_id=anything"):
            status, _, body = self.request(path)
            self.assertEqual(status, 401, path)
            self.assertEqual(json.loads(body)["error"], "authentication_required")
        for path in ("/api/start", "/api/action", "/api/field/start", "/api/field/action", "/api/field/next"):
            status, _, _ = self.request(path, "POST", {"task_id": "T1"})
            self.assertEqual(status, 401)
        self.assertEqual(self.server.service.games, {})
        status, headers, body = self.request("/login?next=//untrusted.example/")
        self.assertEqual(status, 200)
        self.assertNotIn(b"untrusted.example", body)
        self.assertIn("no-store", headers["Cache-Control"])
        self.assertNotIn(self.pin, self.config.read_text(encoding="utf-8"))

    def test_login_loading_helper_is_public_but_experiment_data_stays_private(self):
        status, headers, body = self.request("/ui-state.js")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/javascript"))
        self.assertIn(b"setAppLoading", body)
        self.assertEqual(self.request("/api/experiments/managed")[0], 401)
        self.assertEqual(self.request("/api/experiments/create", "POST", {})[0], 401)
        status, _, body = self.request("/login")
        self.assertEqual(status, 200)
        self.assertIn(b'data-loading-submit', body)
        self.assertIn(b'src="/ui-state.js"', body)

    def test_login_allows_real_game_requests_and_logout_revokes_cookie(self):
        headers = self.login()
        for attribute in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/"):
            self.assertIn(attribute, headers["Set-Cookie"])
        self.assertIn("Max-Age=15552000", headers["Set-Cookie"])
        for path in ("/", "/watch", "/play", "/easy20", "/field.js", "/field.css", "/volcanic-cone-terrain.svg", "/maps", "/api/design?scenario=lake-easy", "/watch.js", "/api/watch/runs", "/health"):
            self.assertEqual(self.request(path, cookie=self.cookie)[0], 200, path)
        status,headers,_=self.request('/design',cookie=self.cookie)
        self.assertEqual((status,headers.get('Location')),(303,'/maps'))
        status, _, body = self.request("/api/start", "POST", {"task_id": "T1"}, cookie=self.cookie)
        self.assertEqual(status, 200)
        initial = json.loads(body)
        instance = initial["instance_id"]
        status, _, body = self.request("/api/action", "POST", {
            "instance_id": instance, "request_id": "authenticated-move",
            "expected_revision": initial["observation"]["revision"],
            "action": {"type": "move", "target": "J"}
        }, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["observation"]["location"]["id"], "J")
        status, headers, _ = self.request("/logout", "POST", cookie=self.cookie)
        self.assertEqual(status, 303)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertEqual(self.request("/api/watch/runs", cookie=self.cookie)[0], 401)

    def test_easy20_authenticated_current_task_and_explicit_design_view(self):
        self.login()
        status, _, body = self.request("/api/field/start", "POST", {}, cookie=self.cookie)
        self.assertEqual(status, 200)
        first = json.loads(body)
        self.assertEqual(first["task_count"], 12)
        self.assertEqual(first["movement_mode"], "route")
        self.assertNotIn("private_worlds", body.decode())
        token = first["instance_id"]
        self.assertEqual(self.request(f"/api/field/design?instance_id={token}", cookie=self.cookie)[0], 200)
        location=first["observation"]["location"]
        target=next(b if a==location else a for a,b,w in first["observation"]["environment"]["edges"] if location in (a,b))
        request = {"instance_id": token, "task_run_id": first["task_run_id"], "request_id": "human-move", "expected_revision": 0, "action": {"type":"move", "target":target}}
        status, _, body = self.request("/api/field/action", "POST", request, cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["observation"]["location"], target)
        request["task_run_id"] = "old-task"
        self.assertEqual(self.request("/api/field/action", "POST", request, cookie=self.cookie)[0], 400)
        self.assertEqual(self.request("/api/field/start", "POST", {"world":"omega_0000"}, cookie=self.cookie)[0], 400)
        self.assertEqual(self.request("/api/field/observation?instance_id=missing", cookie=self.cookie)[0], 400)
        status, headers, _ = self.request("/login", "POST", urlencode({"pin":self.pin,"next":"/easy20"}), {"Content-Type":"application/x-www-form-urlencoded"})
        self.assertEqual((status, headers["Location"]), (303, "/easy20"))

    def test_wrong_pin_is_rate_limited_globally_and_success_preserves_leading_zero(self):
        for _ in range(4):
            self.assertEqual(self.request("/login", "POST", {"pin": "111111"})[0], 401)
        status, headers, _ = self.request("/login", "POST", {"pin": "111111"})
        self.assertEqual(status, 429)
        self.assertIn("Retry-After", headers)
        status, _, _ = self.request("/login", "POST", {"pin": self.pin}, headers={"X-Forwarded-For": "new-client"})
        self.assertEqual(status, 429)
        self.clock += 61
        self.login()

    def test_expired_and_forged_sessions_are_rejected(self):
        self.login()
        self.assertEqual(self.request("/health", cookie=self.cookie + "forged")[0], 401)
        self.clock += SESSION_SECONDS
        self.assertEqual(self.request("/health", cookie=self.cookie)[0], 401)

    def test_sessions_survive_restart_until_180_days_and_logout_stays_revoked(self):
        self.assertEqual(SESSION_SECONDS, 180 * 24 * 60 * 60)
        self.login()
        token = self.cookie.split("=", 1)[1]
        saved = self.server.auth.session_path.read_text(encoding="utf-8")
        self.assertNotIn(token, saved)
        self.assertNotIn(self.pin, saved)
        self.clock += 179 * 24 * 60 * 60
        self.restart_server()
        self.assertEqual(self.request("/health", cookie=self.cookie)[0], 200)
        self.assertEqual(self.request("/logout", "POST", cookie=self.cookie)[0], 303)
        self.restart_server()
        self.assertEqual(self.request("/health", cookie=self.cookie)[0], 401)

    def test_restart_does_not_extend_expiry_and_changing_pin_revokes_old_sessions(self):
        self.login()
        self.clock += SESSION_SECONDS - 1
        self.assertTrue(PinAuth(self.config, clock=lambda: self.clock).authorized(self.cookie))
        self.clock += 1
        self.assertFalse(PinAuth(self.config, clock=lambda: self.clock).authorized(self.cookie))
        self.login()
        save_pin(self.config, "274901", replace=True)
        self.assertFalse(PinAuth(self.config, clock=lambda: self.clock).authorized(self.cookie))

    def test_corrupt_session_cache_requires_login_without_disabling_auth(self):
        self.login()
        self.server.auth.session_path.write_text('{"scheme":"broken"}', encoding="utf-8")
        restarted = PinAuth(self.config, clock=lambda: self.clock)
        self.assertFalse(restarted.authorized(self.cookie))
        self.login()
        self.assertTrue(PinAuth(self.config, clock=lambda: self.clock).authorized(self.cookie))

    def test_cross_site_login_actions_and_logout_are_rejected(self):
        self.login()
        hostile = {"Origin": "https://untrusted.example"}
        for path, data in (("/login", {"pin": self.pin}), ("/api/start", {"task_id": "T1"}), ("/logout", {}), ("/api/field/start", {}), ("/api/field/action", {}), ("/api/field/next", {})):
            self.assertEqual(self.request(path, "POST", data, hostile, self.cookie)[0], 403)
        self.assertEqual(self.request("/health", cookie=self.cookie)[0], 200)
        self.assertEqual(self.server.service.games, {})
        origin = f"https://127.0.0.1:{self.server.server_port}"
        body = urlencode({"pin": self.pin, "next": "/play"})
        status, headers, _ = self.request("/login", "POST", body, {
            "Origin": origin, "Content-Type": "application/x-www-form-urlencoded"
        })
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/play")

    def test_opaque_origin_needs_browser_same_origin_metadata(self):
        for metadata in ({}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
            headers = {"Origin": "null", **metadata}
            self.assertEqual(self.request("/login", "POST", {"pin": self.pin}, headers)[0], 403)
        status, _, _ = self.request("/login", "POST", {"pin": self.pin}, {
            "Origin": "null", "Sec-Fetch-Site": "same-origin"
        })
        self.assertEqual(status, 200)

    def test_missing_or_invalid_auth_configuration_fails_closed(self):
        with self.assertRaises(FileNotFoundError):
            make_server(port=0, auth_file=self.root / "missing.json")
        self.config.write_text('{"scheme":"unknown"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            make_server(port=0, auth_file=self.config)


if __name__ == "__main__":
    unittest.main()
