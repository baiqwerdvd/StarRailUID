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
        self.exit_game_calls = 0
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

    async def ensure_relogin_disabled_if_qr(self, config_name):
        self.relogin_updates.append((config_name, False))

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

    async def exit_game(self):
        self.exit_game_calls += 1
        return True, "Method 'kill' called"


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
        scheduler_mock = Mock()
        scheduler_mock.scheduled_job.side_effect = lambda *_a, **_kw: lambda fn: fn
        subscribe_cls = Mock(update_data_by_data=AsyncMock())
        gs_subscribe_mock = Mock(
            get_subscribe=AsyncMock(return_value=[]),
            add_subscribe=AsyncMock(),
            delete_subscribe=AsyncMock(),
        )
        self.trigger_value = "sra"
        self.init_mod = load_module(
            "StarRailUID/starrailuid_sra/__init__.py",
            {
                "httpx": httpx_stub,
                "gsuid_core.aps": stub_module("gsuid_core.aps", scheduler=scheduler_mock),
                "gsuid_core.bot": stub_module("gsuid_core.bot", Bot=object),
                "gsuid_core.logger": logger_stub,
                "gsuid_core.models": stub_module("gsuid_core.models", Event=object),
                "gsuid_core.subscribe": stub_module(
                    "gsuid_core.subscribe",
                    Subscribe=subscribe_cls,
                    gs_subscribe=gs_subscribe_mock,
                ),
                "gsuid_core.sv": stub_module("gsuid_core.sv", SV=Mock(return_value=service)),
                "StarRailUID.starrailuid_config.sr_config": stub_module(
                    "StarRailUID.starrailuid_config.sr_config",
                    get_sra_server_url=lambda: "http://127.0.0.1:5073",
                    get_sra_access_token=lambda: "",
                    get_sra_auto_daily_time=lambda: (6, 0),
                    get_sra_trigger=lambda: self.trigger_value,
                    get_sra_template_config=lambda: "Default",
                    get_sra_poll_interval=lambda: 0.01,
                    get_sra_qr_poll_interval=lambda: 0.01,
                    get_sra_request_timeout=lambda: 5.0,
                    get_sra_task_timeout_seconds=lambda: 1800.0,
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

        await asyncio.sleep(0.02)
        self.assertNotIn(stale_png, sent)

        fake.qr = self._qr(fresh_png)
        await self._wait_until(lambda: fresh_png in sent)
        self.assertIn(fresh_png, sent)

        fake.current_status = self.client_mod.SRATaskStatus(status="completed")
        await asyncio.wait_for(self.manager.active_session.poll_task, timeout=1.0)

        self.assertIsNone(self.manager.active_session)
        self.assertTrue(any(isinstance(m, str) and "扫码登录成功" in m for m in sent))
        active = self.store.get_active_account("10001")
        self.assertEqual(active.alias, "大号")
        self.assertTrue(active.cookie_valid)
        self.assertEqual(fake.relogin_updates[-1], ("sra_10001_大号", False))

    async def test_stop_resets_relogin_and_preserves_saved_cookie(self):
        fake = _FakeSRAClient(self.client_mod)
        sent = []

        await self.manager.start_qr_login(
            fake,
            user_id="10001",
            user_pm=6,
            requested_alias="大号",
            template_config="Default",
            send=AsyncMock(side_effect=sent.append),
            cmd_prefix="srsra",
            qr_poll_interval=0.005,
        )
        fake.logs.append("22:00:01 | INFO | 扫码登录成功")
        fake.logs.append("22:00:05 | INFO | 已保存账号 sra_10001_大号 的登录态")
        await self._wait_until(lambda: any(isinstance(m, str) and "已扫码确认" in m for m in sent))

        stop_msg = await self.manager.stop_current(fake, user_id="10001", user_pm=6)
        self.assertIn("登录态 Cookie 已保存", stop_msg)
        self.assertEqual(fake.relogin_updates[-1], ("sra_10001_大号", False))
        self.assertEqual(fake.exit_game_calls, 1)
        self.assertTrue(self.store.get_active_account("10001").cookie_valid)

    async def test_post_qr_cookie_saved_auto_retries_login_if_stuck(self):
        fake = _FakeSRAClient(self.client_mod)
        sent = []

        await self.manager.start_qr_login(
            fake,
            user_id="10001",
            user_pm=6,
            requested_alias="大号",
            template_config="Default",
            send=AsyncMock(side_effect=sent.append),
            cmd_prefix="srsra",
            qr_poll_interval=0.005,
        )
        fake.logs.append("22:01:00 | INFO | 已保存账号 sra_10001_大号 的登录态")
        fake.current_status = self.client_mod.SRATaskStatus(status="failed", error="stuck on login")
        await self._wait_until(lambda: len(fake.single_calls) == 2)

        self.assertTrue(any(isinstance(m, str) and "正在自动执行一次登录" in m for m in sent))
        fake.current_status = self.client_mod.SRATaskStatus(status="completed")
        await asyncio.wait_for(self.manager.active_session.poll_task, timeout=1.0)
        self.assertTrue(any(isinstance(m, str) and "登录成功" in m for m in sent))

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
        self.assertEqual(fake.exit_game_calls, 2)

    async def test_option_a_expired_login_warns_and_sends_qr_and_notifies_failure(self):
        fake = _FakeSRAClient(self.client_mod)
        self.store.bind_account("10001", "大号", "sra_10001_大号", cookie_valid=True)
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
            qr_poll_interval=0.005,
        )

        renewal_png = b"RENEWAL_QR"
        fake.logs.append("15:00:01 | INFO | 打开二维码登录界面...")
        fake.qr = self._qr(renewal_png)
        await self._wait_until(lambda: renewal_png in sent)

        self.assertTrue(any(isinstance(m, str) and "登录态已失效" in m for m in sent))
        self.assertIn(renewal_png, sent)

        fake.logs.append("15:03:01 | ERROR | 等待扫码登录超时")
        fake.current_status = self.client_mod.SRATaskStatus(status="failed", error="login timeout")
        await asyncio.wait_for(self.manager.active_session.poll_task, timeout=1.0)
        self.assertTrue(
            any(isinstance(m, str) and "账号登录失败" in m and "重新扫码" in m for m in sent)
        )
        self.assertEqual(fake.exit_game_calls, 1)
        self.assertFalse(self.store.get_active_account("10001").cookie_valid)

    async def test_auto_daily_queue_runs_accounts_in_order(self):
        fake = _FakeSRAClient(self.client_mod)
        fake.configs = ["Default", "sra_10001_大号", "sra_20002_小号"]
        self.store.bind_account("10001", "大号", "sra_10001_大号", cookie_valid=True)
        self.store.bind_account("20002", "小号", "sra_20002_小号", cookie_valid=True)
        self.store.set_auto_daily("20002", "小号", enabled=True)
        self.store.set_auto_daily("10001", "大号", enabled=True)

        notices = {"10001": [], "20002": []}

        async def resolver(uid, _acc):
            async def _send(msg):
                notices[uid].append(msg)

            return _send

        async def run_task_fast(config_name=None):
            fake.run_calls.append(config_name)
            fake.status_queue = [
                self.client_mod.SRATaskStatus(status="running", configs=[config_name]),
                self.client_mod.SRATaskStatus(status="completed", configs=[config_name]),
            ]
            fake.current_status = fake.status_queue[0]
            return True, "Task started"

        fake.run_task = run_task_fast
        summaries = await self.manager.run_auto_daily_queue(
            fake,
            template_config="Default",
            cmd_prefix="srsra",
            poll_interval=0.005,
            qr_poll_interval=0.005,
            send_resolver=resolver,
        )
        self.assertEqual(fake.run_calls, ["sra_20002_小号", "sra_10001_大号"])
        self.assertEqual(len(summaries), 2)
        self.assertEqual(fake.exit_game_calls, 2)
        self.assertTrue(any("执行完成" in m for m in notices["20002"]))
        self.assertTrue(any("执行完成" in m for m in notices["10001"]))

    async def test_status_check_after_completion_flushes_notification_once(self):
        fake = _FakeSRAClient(self.client_mod)
        self.store.bind_account("10001", "大号", "sra_10001_大号", cookie_valid=True)
        sent = []

        await self.manager.start_task(
            fake,
            user_id="10001",
            user_pm=6,
            selector=None,
            template_config="Default",
            send=AsyncMock(side_effect=sent.append),
            cmd_prefix="srsra",
            poll_interval=60.0,
            qr_poll_interval=60.0,
        )

        # Task finishes before the 60s poll wakes up, and someone checks status
        fake.current_status = self.client_mod.SRATaskStatus(status="completed", session_id="new-sess")
        allowed, _, status = await self.manager.check_readonly_access(fake, "10001", 6)
        self.assertTrue(allowed)
        self.assertEqual(status.status, "completed")
        self.assertIsNone(self.manager.active_session)
        self.assertEqual(fake.exit_game_calls, 1)
        done_msgs = [m for m in sent if isinstance(m, str) and "执行完成" in m]
        self.assertEqual(len(done_msgs), 1)

    async def test_daily_task_failure_exits_game_and_notifies(self):
        fake = _FakeSRAClient(self.client_mod)
        self.store.bind_account("10001", "大号", "sra_10001_大号", cookie_valid=True)
        sent = []

        await self.manager.start_task(
            fake,
            user_id="10001",
            user_pm=6,
            selector=None,
            template_config="Default",
            send=AsyncMock(side_effect=sent.append),
            cmd_prefix="srsra",
            poll_interval=0.005,
            qr_poll_interval=0.005,
        )
        fake.current_status = self.client_mod.SRATaskStatus(status="failed", error="combat stuck")
        await asyncio.wait_for(self.manager.active_session.poll_task, timeout=1.0)

        self.assertIsNone(self.manager.active_session)
        self.assertEqual(fake.exit_game_calls, 1)
        self.assertTrue(any(isinstance(m, str) and "每日任务失败" in m for m in sent))

    async def test_task_timeout_stops_task_exits_game_and_releases_occupancy(self):
        fake = _FakeSRAClient(self.client_mod)
        self.store.bind_account("10001", "大号", "sra_10001_大号", cookie_valid=True)
        sent = []

        reply = await self.manager.start_task(
            fake,
            user_id="10001",
            user_pm=6,
            selector=None,
            template_config="Default",
            send=AsyncMock(side_effect=sent.append),
            cmd_prefix="srsra",
            poll_interval=0.01,
            qr_poll_interval=0.01,
            task_timeout=0.02,
        )
        self.assertIn("超时自动结束并退出游戏", reply)
        await asyncio.wait_for(self.manager.active_session.poll_task, timeout=1.0)

        self.assertIsNone(self.manager.active_session)
        self.assertGreaterEqual(fake.stop_calls, 1)
        self.assertEqual(fake.exit_game_calls, 1)
        self.assertTrue(
            any(isinstance(m, str) and "已自动停止任务并已退出游戏" in m for m in sent)
        )

    async def test_unbind_deletes_server_config_and_legacy_delete_config_works(self):
        fake = _FakeSRAClient(self.client_mod)
        fake.configs = ["Default", "sra_10001_大号", "sra_10001_旧号", "sra_20002_他号"]
        deleted_configs = []

        async def fake_delete(name):
            if name in fake.configs:
                fake.configs.remove(name)
                deleted_configs.append(name)
                return True
            return False

        fake.delete_config = fake_delete
        self.init_mod._BINDING_STORE.bind_account("10001", "大号", "sra_10001_大号")  # noqa: SLF001
        self.init_mod._build_client = lambda: fake  # noqa: SLF001

        bot = Mock(send=AsyncMock())
        ev_user = Mock(
            user_id="10001",
            user_pm=6,
            bot_id="b",
            group_id="g",
            bot_self_id="s",
            user_type="group",
        )

        # Unbind syncs server config deletion
        await self.init_mod.handle_sra_command(bot, ev_user, "unbind", "大号")
        self.assertIn("sra_10001_大号", deleted_configs)
        self.assertIn("同步删除 SRA 服务端配置", bot.send.call_args.args[0])

        # Legacy user (unbound locally) deletes own leftover config by alias
        await self.init_mod.handle_sra_command(bot, ev_user, "delete_config", "旧号")
        self.assertIn("sra_10001_旧号", deleted_configs)
        self.assertIn("已删除 SRA 服务端每日任务配置", bot.send.call_args.args[0])

        # Normal user cannot delete another user's config or Default
        await self.init_mod.handle_sra_command(bot, ev_user, "delete_config", "sra_20002_他号")
        self.assertNotIn("sra_20002_他号", deleted_configs)
        self.assertIn("不可删除他人或公共配置", bot.send.call_args.args[0])

        # Locked option cannot be toggled via command
        await self.init_mod.handle_sra_command(bot, ev_user, "task_config_off", "完成后退出")
        self.assertIn("不可更改", bot.send.call_args.args[0])

        # Bot owner can delete arbitrary server config
        ev_owner = Mock(
            user_id="99999",
            user_pm=0,
            bot_id="b",
            group_id="g",
            bot_self_id="s",
            user_type="group",
        )
        await self.init_mod.handle_sra_command(bot, ev_owner, "delete_config", "sra_20002_他号")
        self.assertIn("sra_20002_他号", deleted_configs)

    def test_spaceless_command_parsing_and_help_json(self):
        parse = self.init_mod.parse_sra_command
        parse_single = self.init_mod.parse_single_task_args
        parse_opt = self.init_mod.parse_task_option_args

        self.assertEqual(parse("sra扫码登录大号", "sra"), (True, "qr_login", "大号"))
        self.assertEqual(parse("sra切换1", "sra"), (True, "switch", "1"))
        self.assertEqual(parse("sra开启自动每日1", "sra"), (True, "auto_daily_on", "1"))
        self.assertEqual(parse("sra关闭自动每日", "sra"), (True, "auto_daily_off", ""))
        self.assertEqual(parse("sra自动每日列表", "sra"), (True, "auto_daily_list", ""))
        self.assertEqual(parse("sra任务配置1", "sra"), (True, "task_config", "1"))
        self.assertEqual(parse("sra删除配置大号", "sra"), (True, "delete_config", "大号"))
        self.assertEqual(parse("sra开启清体力", "sra"), (True, "task_config_on", "清体力"))
        self.assertEqual(parse("sra关闭货币战争大号", "sra"), (True, "task_config_off", "货币战争大号"))
        self.assertEqual(parse("sra日志20", "sra"), (True, "logs", "20"))
        self.assertEqual(parse("sra单任务清体力1", "sra"), (True, "single", "清体力1"))
        self.assertEqual(parse_single("清体力1"), ("TrailblazePowerTask", "1"))
        self.assertEqual(parse_single("货币战争大号"), ("CosmicStrifeTask", "大号"))
        self.assertEqual(parse_single("清体力"), ("TrailblazePowerTask", None))
        spec, sel = parse_opt("货币战争大号")
        self.assertEqual(spec, ("cosmicStrife", "currencyWars.enabled", "货币战争", True))
        self.assertEqual(sel, "大号")
        spec2, sel2 = parse_opt("清体力")
        self.assertEqual(spec2, ("trailblazePower", "enabled", "清体力", False))
        self.assertIsNone(sel2)
        summary = self.init_mod.format_task_config_text(
            "大号",
            {
                "startGame": {"enabled": True, "loginMethod": 1},
                "trailblazePower": {"enabled": True, "useBuildTarget": True, "tasklist": [{}]},
                "receiveRewards": {"enabled": True, "rewards.assignments": True},
                "cosmicStrife": {"enabled": False, "currencyWars.enabled": False},
                "missionAccomplished": {"enabled": True, "exitGame": True},
            },
            "srsra",
        )
        self.assertIn("SRA 每日任务配置【大号】", summary)
        self.assertIn("副本数:1", summary)
        self.assertEqual(parse("SRA状态", "sra"), (True, "status", ""))
        self.assertEqual(parse("查询希儿", "sra"), (False, "", ""))
        self.assertEqual(parse("sraxyz", "sra"), (False, "", ""))
        self.assertEqual(parse("助手运行1", "助手"), (True, "run", "1"))

        help_path = ROOT / "StarRailUID/starrailuid_help/help.json"
        help_data = json.loads(help_path.read_text(encoding="utf-8"))
        self.assertIn("SRA助手", help_data)
        items = help_data["SRA助手"]["data"]
        names = [item["name"] for item in items]
        for expected in (
            "sra扫码登录",
            "sra用户列表",
            "sra切换",
            "sra登录",
            "sra运行",
            "sra任务配置",
            "sra开启任务",
            "sra关闭任务",
            "sra删除配置",
            "sra开启自动每日",
            "sra关闭自动每日",
            "sra自动每日列表",
            "sra停止",
            "sra截图",
            "sra日志",
        ):
            self.assertIn(expected, names)
        for item in items:
            self.assertNotIn(" ", item["eg"])
