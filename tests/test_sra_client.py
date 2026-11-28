import hashlib
import json
import unittest

from tests.support import load_module, stub_module


class _TimeoutError(Exception):
    pass


class _RequestError(Exception):
    pass


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None, content=b"", headers=None, text=""):
        self.status_code = status_code
        self._json_data = json_data
        self.headers = headers or {}
        if json_data is not None and not content:
            self.content = json.dumps(json_data).encode("utf-8")
            self.text = self.content.decode("utf-8")
            self.headers.setdefault("content-type", "application/json")
        else:
            self.content = content
            self.text = text or (content.decode("utf-8", errors="ignore") if content else "")

    def json(self):
        if self._json_data is not None:
            return self._json_data
        return json.loads(self.text)


class SRAClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.httpx_stub = stub_module(
            "httpx",
            AsyncClient=object,
            Response=_FakeResponse,
            TimeoutException=_TimeoutError,
            RequestError=_RequestError,
        )
        self.mod = load_module("StarRailUID/starrailuid_sra/client.py", {"httpx": self.httpx_stub})

    def _make_client(self, handler, *, token="secret-token"):
        recorded = []

        class _FakeAsyncClient:
            def __init__(self, timeout=15.0):
                self.timeout = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def request(self, method, url, headers=None, json=None, params=None):
                recorded.append((method, url, headers or {}, json, params))
                return handler(method, url, headers or {}, json, params)

        client = self.mod.SRAClient(
            "http://127.0.0.1:5073/",
            access_token=token,
            timeout=10,
            client_factory=_FakeAsyncClient,
        )
        return client, recorded

    async def test_normalize_url_validation(self):
        with self.assertRaises(self.mod.SRAClientError):
            self.mod.normalize_base_url("")
        with self.assertRaises(self.mod.SRAClientError):
            self.mod.normalize_base_url("127.0.0.1:5073")
        self.assertEqual(
            self.mod.normalize_base_url("http://127.0.0.1:5073///"),
            "http://127.0.0.1:5073",
        )

    async def test_qrcode_200_and_404(self):
        png = b"\x89PNG\r\n\x1a\nfakeqr"
        responses = [
            _FakeResponse(404, {"success": False, "message": "QR code not available", "data": None}),
            _FakeResponse(200, content=png, headers={"content-type": "image/png"}),
        ]

        def handler(*_args):
            return responses.pop(0)

        client, recorded = self._make_client(handler)
        self.assertIsNone(await client.get_cloudgame_qrcode())
        qr = await client.get_cloudgame_qrcode()
        self.assertIsNotNone(qr)
        self.assertEqual(qr.image_bytes, png)
        self.assertEqual(qr.sha256, hashlib.sha256(png).hexdigest())
        self.assertEqual(recorded[0][2]["X-Access-Token"], "secret-token")

    async def test_ensure_qr_account_config_clones_template(self):
        saved = {}

        def handler(method, url, _headers, body, _params):
            if method == "GET" and url.endswith("/api/configs"):
                return _FakeResponse(200, {"success": True, "message": "success", "data": ["Default"]})
            if method == "POST" and url.endswith("/api/configs/sra_10001_main"):
                return _FakeResponse(200, {"success": True, "message": "success", "data": "sra_10001_main"})
            if method == "GET" and url.endswith("/api/configs/Default"):
                return _FakeResponse(
                    200,
                    {
                        "success": True,
                        "message": "success",
                        "data": {
                            "name": "Default",
                            "version": 4,
                            "startGame": {"enabled": True, "loginMethod": 0, "username": "enc"},
                            "receiveRewards": {"enabled": True},
                        },
                    },
                )
            if method == "PUT" and url.endswith("/api/configs/sra_10001_main"):
                saved["payload"] = body
                return _FakeResponse(200, {"success": True, "message": "updated", "data": None})
            raise AssertionError(f"Unexpected request: {method} {url}")

        client, _ = self._make_client(handler)
        await client.ensure_qr_account_config("sra_10001_main", template_name="Default", relogin=True)
        payload = saved["payload"]
        self.assertEqual(payload["name"], "sra_10001_main")
        self.assertEqual(payload["startGame"]["loginMethod"], 1)
        self.assertTrue(payload["startGame"]["relogin"])
        self.assertEqual(payload["startGame"]["username"], "")
        self.assertEqual(payload["startGame"]["password"], "")
        # New configs get default daily tasks + locked mission exit
        self.assertTrue(payload["trailblazePower"]["enabled"])
        self.assertTrue(payload["trailblazePower"]["useBuildTarget"])
        self.assertTrue(payload["trailblazePower"]["activity.enabled"])
        self.assertTrue(payload["receiveRewards"]["enabled"])
        self.assertTrue(payload["receiveRewards"]["rewards.assignments"])
        self.assertTrue(payload["receiveRewards"]["rewards.dailyTraining"])
        self.assertTrue(payload["receiveRewards"]["rewards.mail"])
        self.assertTrue(payload["receiveRewards"]["rewards.trailblazeProfile"])
        self.assertTrue(payload["missionAccomplished"]["enabled"])
        self.assertTrue(payload["missionAccomplished"]["exitGame"])

    async def test_error_mapping_for_401_409_and_timeout(self):
        client_401, _ = self._make_client(
            lambda *_a: _FakeResponse(401, {"success": False, "message": "unauthorized", "data": None})
        )
        with self.assertRaises(self.mod.SRAClientError) as ctx:
            await client_401.list_configs()
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertNotIn("secret-token", ctx.exception.message)

        client_409, _ = self._make_client(
            lambda *_a: _FakeResponse(409, {"success": False, "message": "A task is already running"})
        )
        with self.assertRaises(self.mod.SRAClientError) as ctx409:
            await client_409.run_task("Default")
        self.assertEqual(ctx409.exception.status_code, 409)

        def raise_timeout(*_a):
            raise _TimeoutError("boom")

        client_to, _ = self._make_client(raise_timeout)
        with self.assertRaises(self.mod.SRAClientError) as ctx_to:
            await client_to.get_task_status()
        self.assertIn("超时", ctx_to.exception.message)

    async def test_update_task_option_enables_parent_and_omits_credentials(self):
        saved = {}

        def handler(method, url, _headers, body, _params):
            if method == "GET" and url.endswith("/api/configs/sra_10001_main"):
                return _FakeResponse(
                    200,
                    {
                        "success": True,
                        "message": "success",
                        "data": {
                            "name": "sra_10001_main",
                            "version": 4,
                            "startGame": {"enabled": True, "username": "enc", "password": "pwd"},
                            "cosmicStrife": {"enabled": False, "currencyWars.enabled": False},
                        },
                    },
                )
            if method == "PUT" and url.endswith("/api/configs/sra_10001_main"):
                saved["payload"] = body
                return _FakeResponse(200, {"success": True, "message": "updated", "data": None})
            raise AssertionError(f"Unexpected request: {method} {url}")

        client, _ = self._make_client(handler)
        await client.update_task_option(
            "sra_10001_main",
            "cosmicStrife",
            "currencyWars.enabled",
            True,
            enable_parent=True,
        )
        payload = saved["payload"]
        self.assertTrue(payload["cosmicStrife"]["enabled"])
        self.assertTrue(payload["cosmicStrife"]["currencyWars.enabled"])
        self.assertTrue(payload["missionAccomplished"]["enabled"])
        self.assertTrue(payload["missionAccomplished"]["exitGame"])
        self.assertNotIn("username", payload["startGame"])
        self.assertNotIn("password", payload["startGame"])

        with self.assertRaises(self.mod.SRAClientError):
            await client.update_task_option("sra_10001_main", "missionAccomplished", "exitGame", False)
        with self.assertRaises(self.mod.SRAClientError):
            await client.update_task_option("sra_10001_main", "missionAccomplished", "enabled", False)

    async def test_exit_game_calls_operator_kill(self):
        resp = _FakeResponse(
            200,
            {"success": True, "message": "Method 'kill' called", "data": None},
        )
        client, recorded = self._make_client(lambda *_a: resp)
        ok, msg = await client.exit_game()
        self.assertTrue(ok)
        self.assertIn("kill", msg)
        method, url, _headers, body, _params = recorded[0]
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith("/api/operator/call"))
        self.assertEqual(body, {"method": "kill", "params": {}})
