# ruff: noqa: RUF001
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock

from tests.support import ROOT, load_module, stub_module


class _DummyErr(Exception):
    pass


class _FakeSRAClient:
    def __init__(self, client_mod):
        self.client_mod = client_mod
        self.status_queue = []
        self.current_status = client_mod.SRATaskStatus(status="idle")
        self.qr = None
        self.logs = []
        self.configs = ["Default"]
        self.relogin_updates = []
        self.stop_calls = 0
        self.single_calls = []
        self.run_calls = []

    async def list_configs(self):
        return list(self.configs)

    async def ensure_qr_account_config(self, config_name, template_name="Default", *, relogin):
        if config_name not in self.configs:
            self.configs.append(config_name)
        self.relogin_updates.append((config_name, relogin))

    async def set_config_relogin(self, config_name, relogin):
        self.relogin_updates.append((config_name, relogin))

    async def get_cloudgame_qrcode(self):
        return self.qr

    async def get_logs(self, count=20):
        return list(self.logs[-count:])

    async def get_task_status(self):
        if self.status_queue:
            self.current_status = self.status_queue.pop(0)
        return self.current_status

    async def run_single_task(self, task_name, config_name=None):
        self.single_calls.append((task_name, config_name))
        self.current_status = self.client_mod.SRATaskStatus(
            status="running",
            mode="single",
            configs=[config_name] if config_name else [],
            unit=task_name,
        )
        return True, "Single task started"

    async def run_task(self, config_name=None):
        self.run_calls.append(config_name)
        self.current_status = self.client_mod.SRATaskStatus(
            status="running",
            mode="run",
            configs=[config_name] if config_name else [],
            unit="StartGameTask",
        )
        return True, "Task started"

    async def stop_task(self):
        self.stop_calls += 1
        self.current_status = self.client_mod.SRATaskStatus(status="stopped")
        return True, "Stop signal sent"


class SRASessionAndCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

        httpx_stub = stub_module(
            "httpx",
            AsyncClient=object,
            Response=object,
            TimeoutException=_DummyErr,
            RequestError=_DummyErr,
        )
        self.client_mod = load_module("StarRailUID/starrailuid_sra/client.py", {"httpx": httpx_stub})
        self.bindings_mod = load_module("StarRailUID/starrailuid_sra/bindings.py")

        logger_stub = stub_module("gsuid_core.logger", logger=Mock())
        self.session_mod = load_module(
            "StarRailUID/starrailuid_sra/session.py",
            {
                "gsuid_core.logger": logger_stub,
                "httpx": httpx_stub,
                "StarRailUID.starrailuid_sra.bindings": self.bindings_mod,
                "StarRailUID.starrailuid_sra.client": self.client_mod,
            },
        )
        self.store = self.bindings_mod.SRABindingStore(self.root / "sra_bindings.json")
        self.manager = self.session_mod.SRASessionManager(self.store)

        service = Mock()
        service.on_regex.side_effect = lambda *_a, **_kw: lambda fn: fn
        self.trigger_value = "sra"
        self.init_mod = load_module(
            "StarRailUID/starrailuid_sra/__init__.py",
            {
                "httpx": httpx_stub,
                "gsuid_core.bot": stub_module("gsuid_core.bot", Bot=object),
                "gsuid_core.logger": logger_stub,
                "gsuid_core.models": stub_module("gsuid_core.models", Event=object),
                "gsuid_core.sv": stub_module("gsuid_core.sv", SV=Mock(return_value=service)),
                "StarRailUID.starrailuid_config.sr_config": stub_module(
                    "StarRailUID.starrailuid_config.sr_config",
                    get_sra_server_url=lambda: "http://127.0.0.1:5073",
                    get_sra_access_token=lambda: "",
                    get_sra_trigger=lambda: self.trigger_value,
                    get_sra_template_config=lambda: "Default",
                    get_sra_poll_interval=lambda: 0.01,
                    get_sra_qr_poll_interval=lambda: 0.01,
                    get_sra_request_timeout=lambda: 5.0,
                ),
                "StarRailUID.utils.error_reply": stub_module("StarRailUID.utils.error_reply", prefix="sr"),
                "StarRailUID.utils.resource.RESOURCE_PATH": stub_module(
                    "StarRailUID.utils.resource.RESOURCE_PATH", MAIN_PATH=self.root
                ),
                "StarRailUID.starrailuid_sra.bindings": self.bindings_mod,
                "StarRailUID.starrailuid_sra.client": self.client_mod,
                "StarRailUID.starrailuid_sra.session": self.session_mod,
            },
        )

    def _qr(self, data: bytes):
        return self.client_mod.SRAQRCode(image_bytes=data, sha256=hashlib.sha256(data).hexdigest())

    async def _wait_until(self, predicate, timeout: float = 1.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.005)
        self.fail("Condition was not met before timeout")

    async def test_qr_login_ignores_stale_qr_sends_new_and_binds_on_complete(self):
        fake = _FakeSRAClient(self.client_mod)
        stale_png = b"OLD_QR"
        fresh_png = b"NEW_QR"
        fake.qr = self._qr(stale_png)
        sent = []

        async def send(msg):
            sent.append(msg)

        reply = await self.manager.start_qr_login(
            fake,
            user_id="10001",
            user_pm=6,
            requested_alias="大号",
            template_config="Default",
            send=send,
            cmd_prefix="srsra",
            qr_poll_interval=0.005,
        )
        self.assertIn("已为账号【大号】发起云游戏扫码登录", reply)

        # Poll 1: still stale QR -> must NOT send stale image
        await asyncio.sleep(0.02)
        self.assertNotIn(stale_png, sent)

        # Poll 2: fresh QR generated -> must send fresh PNG
        fake.qr = self._qr(fresh_png)
        await self._wait_until(lambda: fresh_png in sent)
        self.assertIn(fresh_png, sent)

        # Complete login
        fake.current_status = self.client_mod.SRATaskStatus(status="completed")
        await asyncio.wait_for(self.manager.active_session.poll_task, timeout=1.0)

        self.assertIsNone(self.manager.active_session)
        self.assertTrue(any(isinstance(m, str) and "扫码登录成功" in m for m in sent))
        self.assertEqual(self.store.get_active_account("10001").alias, "大号")
        self.assertEqual(fake.relogin_updates[-1], ("sra_10001_大号", False))

    async def test_occupancy_blocks_other_users_and_owner_can_force_interrupt(self):
        fake = _FakeSRAClient(self.client_mod)
        self.store.bind_account("10001", "大号", "sra_10001_大号")
        self.store.bind_account("20002", "小号", "sra_20002_小号")
        user_a_msgs = []
        owner_msgs = []

        await self.manager.start_task(
            fake,
            user_id="10001",
            user_pm=6,
            selector=None,
            template_config="Default",
            send=AsyncMock(side_effect=user_a_msgs.append),
            cmd_prefix="srsra",
            poll_interval=0.5,
            qr_poll_interval=0.5,
        )

        # Another normal user cannot start or stop or inspect
        deny_run = await self.manager.start_task(
            fake,
            user_id="20002",
            user_pm=6,
            selector=None,
            template_config="Default",
            send=AsyncMock(),
            cmd_prefix="srsra",
            poll_interval=0.5,
            qr_poll_interval=0.5,
        )
        self.assertIn("已有其他用户正在使用", deny_run)

        deny_stop = await self.manager.stop_current(fake, user_id="20002", user_pm=6)
        self.assertIn("仅本人或 Bot 主人可停止", deny_stop)

        allowed, _, _ = await self.manager.check_readonly_access(fake, "20002", 6)
        self.assertFalse(allowed)

        # Bot owner (pm=0) force interrupts and starts own task
        owner_reply = await self.manager.start_task(
            fake,
            user_id="99999",
            user_pm=0,
            selector="Default",
            template_config="Default",
            send=AsyncMock(side_effect=owner_msgs.append),
            cmd_prefix="srsra",
            poll_interval=0.01,
            qr_poll_interval=0.01,
        )
        self.assertIn("已强制中断原任务", owner_reply)
        self.assertTrue(any("已被管理员强制中断" in m for m in user_a_msgs))
        self.assertGreaterEqual(fake.stop_calls, 1)

        fake.current_status = self.client_mod.SRATaskStatus(status="completed")
        await asyncio.wait_for(self.manager.active_session.poll_task, timeout=1.0)
        self.assertTrue(any("执行完成" in m for m in owner_msgs))

    async def test_option_a_expired_login_warns_and_sends_qr_and_notifies_failure(self):
        fake = _FakeSRAClient(self.client_mod)
        self.store.bind_account("10001", "大号", "sra_10001_大号")
        sent = []

        async def send(msg):
            sent.append(msg)

        await self.manager.start_account_login(
            fake,
            user_id="10001",
            user_pm=6,
            selector=None,
            template_config="Default",
            send=send,
            cmd_prefix="srsra",
            qr_poll_interval=0.01,
        )

        # Simulate expired cookie falling back to QR page
        renewal_png = b"RENEWAL_QR"
        fake.logs.append("15:00:01 | INFO | 打开二维码登录界面...")
        fake.qr = self._qr(renewal_png)
        await self._wait_until(lambda: renewal_png in sent)

        self.assertTrue(any(isinstance(m, str) and "登录态已失效" in m for m in sent))
        self.assertIn(renewal_png, sent)

        # Simulate login timeout failure
        fake.logs.append("15:03:01 | ERROR | 等待扫码登录超时")
        fake.current_status = self.client_mod.SRATaskStatus(status="failed", error="login timeout")
        await asyncio.wait_for(self.manager.active_session.poll_task, timeout=1.0)
        self.assertTrue(
            any(isinstance(m, str) and "账号登录失败" in m and "重新扫码" in m for m in sent)
        )

    def test_dynamic_trigger_parsing_and_help_json(self):
        parse = self.init_mod.parse_sra_command
        self.assertEqual(parse("sra 扫码登录 大号", "sra"), (True, "qr_login", "大号"))
        self.assertEqual(parse("SRA状态", "sra"), (True, "status", ""))
        self.assertEqual(parse("sra", "sra"), (True, "help", ""))
        self.assertEqual(parse("查询希儿", "sra"), (False, "", ""))
        self.assertEqual(parse("sraxyz", "sra"), (False, "", ""))
        self.assertEqual(parse("助手 运行 1", "助手"), (True, "run", "1"))

        help_path = ROOT / "StarRailUID/starrailuid_help/help.json"
        help_data = json.loads(help_path.read_text(encoding="utf-8"))
        self.assertIn("SRA助手", help_data)
        names = [item["name"] for item in help_data["SRA助手"]["data"]]
        expected_names = (
            "sra扫码登录",
            "sra用户列表",
            "sra切换",
            "sra登录",
            "sra运行",
            "sra停止",
            "sra截图",
            "sra日志",
        )
        for expected in expected_names:
            self.assertIn(expected, names)
