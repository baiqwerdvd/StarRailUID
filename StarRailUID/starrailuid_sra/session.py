from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
import time
from typing import Any

from gsuid_core.logger import logger

from .bindings import BoundAccount, SRABindingStore
from .client import SRAClient, SRAClientError, SRAQRCode, SRATaskStatus

SendFunc = Callable[[Any], Awaitable[Any]]
QueueSendResolver = Callable[[str, BoundAccount], Awaitable[SendFunc | None]]

_QR_TRIGGER_KEYWORDS = (
    "使用米游社 App 扫描二维码登录",
    "打开二维码登录界面",
    "二维码已更新",
)
_QR_SCANNED_KEYWORDS = ("扫码登录成功",)
_COOKIE_SAVED_KEYWORDS = ("已保存账号", "检测到已登录状态")
_COOKIE_MISSING_KEYWORDS = ("尚未保存登录态",)
_LOGIN_FAILURE_KEYWORDS = (
    "登录失败",
    "等待扫码登录超时",
    "打开二维码登录界面失败",
    "账号或密码未设置",
    "尚未保存登录态",
)
_SESSION_TYPE_LABELS = {
    "qr_login": "扫码登录",
    "login": "账号登录",
    "task": "每日任务",
    "single": "单项任务",
}
_STATUS_LABELS = {
    "idle": "空闲",
    "running": "运行中",
    "completed": "已完成",
    "failed": "执行失败",
    "stopped": "已停止",
}
_START_GRACE_SECONDS = 8.0
_MAX_QR_DURATION_SECONDS = 300.0
_MAX_TASK_DURATION_SECONDS = 1800.0
_MAX_CONSECUTIVE_POLL_ERRORS = 5


def is_bot_owner(user_pm: int | None) -> bool:
    return isinstance(user_pm, int) and user_pm <= 1


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}小时{minutes}分{secs}秒"
    if minutes:
        return f"{minutes}分{secs}秒"
    return f"{secs}秒"


def extract_new_logs(baseline: list[str], latest: list[str]) -> list[str]:
    if not latest:
        return []
    if not baseline:
        return latest
    max_overlap = min(len(baseline), len(latest))
    for overlap in range(max_overlap, 0, -1):
        if baseline[-overlap:] == latest[:overlap]:
            return latest[overlap:]
    return latest


def format_status_text(
    status: SRATaskStatus,
    active: ActiveSession | None = None,
) -> str:
    state_label = _STATUS_LABELS.get(status.status, status.status)
    lines = [f"📊 SRA 当前状态：{state_label} ({status.status})"]
    if active is not None:
        session_label = _SESSION_TYPE_LABELS.get(active.session_type, active.session_type)
        elapsed = format_duration(time.monotonic() - active.started_at)
        auto_tag = "[自动每日]" if active.is_auto_daily else ""
        lines.append(
            f"👤 当前占用：QQ {active.user_id}（{auto_tag}{session_label} / {active.alias}，已运行 {elapsed}）"
        )
    elif status.is_running:
        lines.append("👤 当前占用：服务端外部任务运行中")
    if status.configs:
        lines.append(f"📁 运行配置：{', '.join(status.configs)}")
    if status.unit:
        lines.append(f"⚙️ 当前单元：{status.unit}")
    if len(status.progress) == 2 and status.progress[1] > 0:
        lines.append(f"📈 执行进度：{status.progress[0]}/{status.progress[1]}")
    if status.error:
        lines.append(f"❌ 错误信息：{status.error}")
    return "\n".join(lines)


@dataclass(slots=True)
class ActiveSession:
    session_type: str
    user_id: str
    alias: str
    config_name: str
    send: SendFunc
    cmd_prefix: str
    started_at: float = field(default_factory=time.monotonic)
    task_name: str = ""
    baseline_qr_hash: str | None = None
    baseline_logs: list[str] = field(default_factory=list)
    baseline_session_id: str = ""
    last_sent_qr_hash: str | None = None
    qr_notified: bool = False
    qr_scanned_notified: bool = False
    cookie_saved: bool = False
    cookie_missing: bool = False
    login_fallback_notified: bool = False
    auto_login_retried: bool = False
    needs_relogin_reset: bool = False
    is_auto_daily: bool = False
    saw_running: bool = False
    terminal_handled: bool = False
    stop_reason: str = ""
    poll_interval: float = 10.0
    qr_poll_interval: float = 3.0
    max_duration: float | None = None
    poll_task: asyncio.Task[None] | None = None

    @property
    def label(self) -> str:
        return _SESSION_TYPE_LABELS.get(self.session_type, self.session_type)


class SRASessionManager:
    """Manage single-active-user occupancy, owner interruption, and async result pushes."""

    def __init__(
        self,
        bindings: SRABindingStore,
        *,
        max_qr_duration: float = _MAX_QR_DURATION_SECONDS,
        max_task_duration: float = _MAX_TASK_DURATION_SECONDS,
    ) -> None:
        self.bindings = bindings
        self._lock = asyncio.Lock()
        self._active: ActiveSession | None = None
        self._auto_daily_running = False
        self._max_qr_duration = max_qr_duration
        self._max_task_duration = max_task_duration

    @property
    def active_session(self) -> ActiveSession | None:
        return self._active

    @property
    def is_auto_daily_running(self) -> bool:
        return self._auto_daily_running

    async def _safe_send(self, send: SendFunc | None, payload: Any) -> None:
        if send is None:
            return
        try:
            await send(payload)
        except Exception as exc:
            logger.warning(f"[SRA] 主动推送消息失败: {exc}")

    async def _reset_relogin_safely(self, client: SRAClient, session: ActiveSession) -> None:
        if not session.needs_relogin_reset or not session.config_name:
            return
        try:
            await client.set_config_relogin(session.config_name, False)
            session.needs_relogin_reset = False
        except SRAClientError as exc:
            logger.warning(f"[SRA] 恢复 relogin=False 失败({session.config_name}): {exc}")

    async def _exit_game_safely(self, client: SRAClient, *, context: str) -> bool:
        try:
            ok, msg = await client.exit_game()
            if not ok:
                logger.warning(f"[SRA] {context}退出游戏返回失败: {msg}")
            return ok
        except SRAClientError as exc:
            logger.warning(f"[SRA] {context}退出游戏失败: {exc.message}")
            return False

    async def _cleanup_stale_session_locked(
        self,
        client: SRAClient,
        status: SRATaskStatus | None,
    ) -> None:
        if self._active is None:
            return
        if self._active.poll_task is not None and self._active.poll_task.done():
            self._active = None
            return
        if self._active.terminal_handled:
            return
        if status is None:
            return
        elapsed = time.monotonic() - self._active.started_at
        if (
            self._active.baseline_session_id
            and status.session_id == self._active.baseline_session_id
            and not self._active.saw_running
            and elapsed < _START_GRACE_SECONDS
        ):
            return
        if not status.is_running and (
            status.status in {"completed", "failed", "stopped"} or elapsed > _START_GRACE_SECONDS
        ):
            stale = self._active
            self._active = None
            if stale.poll_task is not None and not stale.poll_task.done():
                stale.poll_task.cancel()
                with suppress(asyncio.CancelledError):
                    await stale.poll_task
            if not stale.terminal_handled:
                # Flush completion/failure notification instead of silently dropping it
                # when a status/logs/run command arrives before the next poll tick.
                should_continue = await self._handle_terminal_status(stale, client, status)
                if should_continue:
                    stale.poll_task = asyncio.create_task(
                        self._poll_session(
                            stale,
                            client,
                            poll_interval=stale.poll_interval,
                            qr_poll_interval=stale.qr_poll_interval,
                        )
                    )
                    self._active = stale

    async def _check_occupancy_locked(
        self,
        client: SRAClient,
        user_id: str,
        user_pm: int | None,
        *,
        allow_self: bool,
        allow_owner_interrupt: bool,
    ) -> tuple[bool, str, SRATaskStatus]:
        status = await client.get_task_status()
        await self._cleanup_stale_session_locked(client, status)
        owner = is_bot_owner(user_pm)
        active = self._active

        if active is not None:
            if active.user_id == str(user_id):
                if allow_self:
                    return True, "", status
                return (
                    False,
                    f"⏳ 你当前已有进行中的 SRA {active.label}（{active.alias}），请等待完成或先发送 {active.cmd_prefix}停止 后再试。",
                    status,
                )
            if owner and allow_owner_interrupt:
                return True, "", status
            return (
                False,
                f"⏳ 当前已有其他用户正在使用 SRA（{active.label}），请等待完成后再试。",
                status,
            )

        if status.is_running:
            if owner and allow_owner_interrupt:
                return True, "", status
            return (
                False,
                "⏳ SRA 服务端当前正在执行任务，请等待完成后再试。",
                status,
            )
        return True, "", status

    async def _interrupt_existing_locked(
        self,
        client: SRAClient,
        *,
        reason: str,
        notify_text: str | None = None,
    ) -> ActiveSession | None:
        previous = self._active
        if previous is not None:
            previous.stop_reason = reason
            previous.terminal_handled = True
            self._active = None
            if previous.poll_task is not None and not previous.poll_task.done():
                previous.poll_task.cancel()
                with suppress(asyncio.CancelledError):
                    await previous.poll_task
            await self._sync_cookie_state_from_logs(previous, client)
            await self._reset_relogin_safely(client, previous)

        try:
            await client.stop_task()
        except SRAClientError as exc:
            logger.warning(f"[SRA] 发送停止信号异常: {exc}")

        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            try:
                status = await client.get_task_status()
            except SRAClientError:
                break
            if not status.is_running:
                break
            await asyncio.sleep(0.5)

        await self._exit_game_safely(client, context="停止任务")

        if previous is not None and notify_text:
            await self._safe_send(previous.send, notify_text)
        return previous

    async def _capture_baseline(self, client: SRAClient) -> tuple[str | None, list[str]]:
        qr_hash: str | None = None
        logs: list[str] = []
        try:
            qr = await client.get_cloudgame_qrcode()
            if qr is not None:
                qr_hash = qr.sha256
        except SRAClientError:
            pass
        try:
            logs = await client.get_logs(20)
        except SRAClientError:
            pass
        return qr_hash, logs

    async def check_readonly_access(
        self,
        client: SRAClient,
        user_id: str,
        user_pm: int | None,
    ) -> tuple[bool, str, SRATaskStatus]:
        async with self._lock:
            return await self._check_occupancy_locked(
                client,
                user_id,
                user_pm,
                allow_self=True,
                allow_owner_interrupt=True,
            )

    async def start_qr_login(
        self,
        client: SRAClient,
        *,
        user_id: str,
        user_pm: int | None,
        requested_alias: str | None,
        template_config: str,
        send: SendFunc,
        cmd_prefix: str,
        qr_poll_interval: float,
    ) -> str:
        async with self._lock:
            allowed, deny_msg, status = await self._check_occupancy_locked(
                client,
                user_id,
                user_pm,
                allow_self=False,
                allow_owner_interrupt=True,
            )
            if not allowed:
                return deny_msg

            interrupted_note = ""
            if self._active is not None or status.is_running:
                prev = await self._interrupt_existing_locked(
                    client,
                    reason="admin_interrupt",
                    notify_text=(
                        f"⚠️ 你的 SRA {self._active.label}（{self._active.alias}）已被管理员强制中断。"
                        if self._active is not None
                        else None
                    ),
                )
                interrupted_note = (
                    f"⚡ 已强制中断原任务（QQ {prev.user_id} / {prev.alias}）。\n"
                    if prev is not None
                    else "⚡ 已强制中断服务端当前任务。\n"
                )

            alias, config_name = self.bindings.allocate_alias_and_config(user_id, requested_alias)
            await client.ensure_qr_account_config(
                config_name,
                template_name=template_config,
                relogin=True,
            )
            qr_hash, baseline_logs = await self._capture_baseline(client)
            ok, msg = await client.run_single_task("StartGameTask", config_name)
            if not ok:
                with suppress(SRAClientError):
                    await client.set_config_relogin(config_name, False)
                return f"❌ 启动云游戏扫码登录失败：{msg or '未知错误'}"

            session = ActiveSession(
                session_type="qr_login",
                user_id=str(user_id),
                alias=alias,
                config_name=config_name,
                send=send,
                cmd_prefix=cmd_prefix,
                task_name="StartGameTask",
                baseline_qr_hash=qr_hash,
                baseline_logs=baseline_logs,
                baseline_session_id=status.session_id,
                needs_relogin_reset=True,
                poll_interval=qr_poll_interval,
                qr_poll_interval=qr_poll_interval,
            )
            session.poll_task = asyncio.create_task(
                self._poll_session(
                    session,
                    client,
                    poll_interval=qr_poll_interval,
                    qr_poll_interval=qr_poll_interval,
                )
            )
            self._active = session
            return (
                f"{interrupted_note}🚀 已为账号【{alias}】发起云游戏扫码登录，正在获取二维码...\n"
                "扫码后请等待 SRA 完成登录态 Cookie 保存与自动进入游戏（完成前请勿停止）。"
            )

    async def start_account_login(
        self,
        client: SRAClient,
        *,
        user_id: str,
        user_pm: int | None,
        selector: str | None,
        template_config: str,
        send: SendFunc,
        cmd_prefix: str,
        qr_poll_interval: float,
    ) -> str:
        account = self.bindings.resolve_account(user_id, selector)
        if account is None:
            if selector:
                return f"❌ 未找到已绑定的账号「{selector}」，请先发送 {cmd_prefix}用户列表 查看。"
            return f"❌ 你还没有扫码绑定过账号，请先发送 {cmd_prefix}扫码登录。"

        async with self._lock:
            allowed, deny_msg, status = await self._check_occupancy_locked(
                client,
                user_id,
                user_pm,
                allow_self=False,
                allow_owner_interrupt=True,
            )
            if not allowed:
                return deny_msg

            interrupted_note = ""
            if self._active is not None or status.is_running:
                prev = await self._interrupt_existing_locked(
                    client,
                    reason="admin_interrupt",
                    notify_text=(
                        f"⚠️ 你的 SRA {self._active.label}（{self._active.alias}）已被管理员强制中断。"
                        if self._active is not None
                        else None
                    ),
                )
                interrupted_note = (
                    f"⚡ 已强制中断原任务（QQ {prev.user_id} / {prev.alias}）。\n"
                    if prev is not None
                    else "⚡ 已强制中断服务端当前任务。\n"
                )

            await client.ensure_qr_account_config(
                account.config_name,
                template_name=template_config,
                relogin=False,
            )
            qr_hash, baseline_logs = await self._capture_baseline(client)
            ok, msg = await client.run_single_task("StartGameTask", account.config_name)
            if not ok:
                return (
                    f"❌ 账号【{account.alias}】登录启动失败：{msg or '未知错误'}\n"
                    f"如登录态异常，可发送 {cmd_prefix}扫码登录{account.alias} 重新扫码。"
                )

            session = ActiveSession(
                session_type="login",
                user_id=str(user_id),
                alias=account.alias,
                config_name=account.config_name,
                send=send,
                cmd_prefix=cmd_prefix,
                task_name="StartGameTask",
                baseline_qr_hash=qr_hash,
                baseline_logs=baseline_logs,
                baseline_session_id=status.session_id,
                poll_interval=qr_poll_interval,
                qr_poll_interval=qr_poll_interval,
            )
            session.poll_task = asyncio.create_task(
                self._poll_session(
                    session,
                    client,
                    poll_interval=qr_poll_interval,
                    qr_poll_interval=qr_poll_interval,
                )
            )
            self._active = session
            return (
                f"{interrupted_note}🔑 正在使用已保存登录态登录账号【{account.alias}】...\n"
                "完成后将自动推送结果；若登录态失效会主动提醒并发送续期二维码。"
            )

    async def start_task(
        self,
        client: SRAClient,
        *,
        user_id: str,
        user_pm: int | None,
        selector: str | None,
        template_config: str,
        send: SendFunc,
        cmd_prefix: str,
        poll_interval: float,
        qr_poll_interval: float,
        single_task_name: str | None = None,
        task_timeout: float | None = None,
    ) -> str:
        account, config_name, display_alias, err = await self._resolve_target_config(
            client,
            user_id=user_id,
            user_pm=user_pm,
            selector=selector,
            cmd_prefix=cmd_prefix,
        )
        if err:
            return err

        async with self._lock:
            allowed, deny_msg, status = await self._check_occupancy_locked(
                client,
                user_id,
                user_pm,
                allow_self=False,
                allow_owner_interrupt=True,
            )
            if not allowed:
                return deny_msg

            interrupted_note = ""
            if self._active is not None or status.is_running:
                prev = await self._interrupt_existing_locked(
                    client,
                    reason="admin_interrupt",
                    notify_text=(
                        f"⚠️ 你的 SRA {self._active.label}（{self._active.alias}）已被管理员强制中断。"
                        if self._active is not None
                        else None
                    ),
                )
                interrupted_note = (
                    f"⚡ 已强制中断原任务（QQ {prev.user_id} / {prev.alias}）。\n"
                    if prev is not None
                    else "⚡ 已强制中断服务端当前任务。\n"
                )

            if account is not None and config_name:
                await client.ensure_qr_account_config(
                    config_name,
                    template_name=template_config,
                    relogin=False,
                )
            elif config_name:
                with suppress(SRAClientError):
                    await client.ensure_relogin_disabled_if_qr(config_name)

            qr_hash, baseline_logs = await self._capture_baseline(client)
            if single_task_name:
                ok, msg = await client.run_single_task(single_task_name, config_name)
                session_type = "single"
                desc = f"单任务【{single_task_name}】"
            else:
                ok, msg = await client.run_task(config_name)
                session_type = "task"
                desc = "每日任务"

            if not ok:
                return f"❌ 启动 SRA {desc}失败：{msg or '未知错误'}"

            session = ActiveSession(
                session_type=session_type,
                user_id=str(user_id),
                alias=display_alias,
                config_name=config_name or "",
                send=send,
                cmd_prefix=cmd_prefix,
                task_name=single_task_name or "",
                baseline_qr_hash=qr_hash,
                baseline_logs=baseline_logs,
                baseline_session_id=status.session_id,
                poll_interval=poll_interval,
                qr_poll_interval=qr_poll_interval,
                max_duration=task_timeout,
            )
            session.poll_task = asyncio.create_task(
                self._poll_session(
                    session,
                    client,
                    poll_interval=poll_interval,
                    qr_poll_interval=qr_poll_interval,
                )
            )
            self._active = session
            timeout_limit = task_timeout if task_timeout is not None else self._max_task_duration
            return (
                f"{interrupted_note}🚀 已启动 SRA {desc}（账号/配置：{display_alias}）。\n"
                f"执行完成或登录失效时将主动通知你（单次上限 {format_duration(timeout_limit)}，超时自动结束并退出游戏）。"
            )

    async def run_auto_daily_queue(
        self,
        client: SRAClient,
        *,
        template_config: str,
        cmd_prefix: str,
        poll_interval: float,
        qr_poll_interval: float,
        send_resolver: QueueSendResolver,
        task_timeout: float | None = None,
    ) -> list[str]:
        if self._auto_daily_running:
            return ["ℹ️ 自动每日队列已在执行中，跳过重复触发。"]

        queue = self.bindings.list_auto_daily_queue(only_valid_cookie=True)
        if not queue:
            return ["ℹ️ 当前没有已开启自动每日且 Cookie 可用的账号。"]

        self._auto_daily_running = True
        summaries: list[str] = []
        try:
            try:
                server_configs = set(await client.list_configs())
            except SRAClientError as exc:
                return [f"❌ 自动每日队列启动失败：无法连接 SRA 服务端（{exc.message}）"]

            total = len(queue)
            for idx, (user_id, account) in enumerate(queue, start=1):
                send = await send_resolver(user_id, account)
                if account.config_name not in server_configs:
                    self.bindings.set_cookie_valid(user_id, account.config_name, False)
                    msg = (
                        f"⚠️ [自动每日 {idx}/{total}] 账号【{account.alias}】在 SRA 服务端配置缺失，"
                        f"已跳过，请重新发送 {cmd_prefix}扫码登录{account.alias}。"
                    )
                    await self._safe_send(send, msg)
                    summaries.append(msg)
                    continue

                # Wait briefly if a previous task is finishing up
                wait_deadline = time.monotonic() + 30.0
                while time.monotonic() < wait_deadline:
                    try:
                        st = await client.get_task_status()
                    except SRAClientError:
                        break
                    if not st.is_running and self._active is None:
                        break
                    await asyncio.sleep(1.0)

                async with self._lock:
                    status = await client.get_task_status()
                    await self._cleanup_stale_session_locked(client, status)
                    if self._active is not None or status.is_running:
                        msg = (
                            f"⏳ [自动每日 {idx}/{total}] 账号【{account.alias}】执行时 SRA 正忙，已跳过本次执行。"
                        )
                        await self._safe_send(send, msg)
                        summaries.append(msg)
                        continue

                    await client.ensure_qr_account_config(
                        account.config_name,
                        template_name=template_config,
                        relogin=False,
                    )
                    qr_hash, baseline_logs = await self._capture_baseline(client)
                    ok, start_msg = await client.run_task(account.config_name)
                    if not ok:
                        msg = (
                            f"❌ [自动每日 {idx}/{total}] 账号【{account.alias}】启动失败："
                            f"{start_msg or '未知错误'}"
                        )
                        await self._safe_send(send, msg)
                        summaries.append(msg)
                        continue

                    session = ActiveSession(
                        session_type="task",
                        user_id=user_id,
                        alias=account.alias,
                        config_name=account.config_name,
                        send=send or self._noop_send,
                        cmd_prefix=cmd_prefix,
                        baseline_qr_hash=qr_hash,
                        baseline_logs=baseline_logs,
                        baseline_session_id=status.session_id,
                        is_auto_daily=True,
                        poll_interval=poll_interval,
                        qr_poll_interval=qr_poll_interval,
                        max_duration=task_timeout,
                    )
                    await self._safe_send(
                        send,
                        f"🌅 [自动每日 {idx}/{total}] 已开始执行账号【{account.alias}】的每日任务...",
                    )
                    session.poll_task = asyncio.create_task(
                        self._poll_session(
                            session,
                            client,
                            poll_interval=poll_interval,
                            qr_poll_interval=qr_poll_interval,
                        )
                    )
                    self._active = session

                with suppress(asyncio.CancelledError):
                    await session.poll_task
                summaries.append(f"账号【{account.alias}】(QQ {user_id}) 已处理完毕")
        finally:
            self._auto_daily_running = False
        return summaries

    @staticmethod
    async def _noop_send(_payload: Any) -> None:
        return None

    async def _resolve_target_config(
        self,
        client: SRAClient,
        *,
        user_id: str,
        user_pm: int | None,
        selector: str | None,
        cmd_prefix: str,
    ) -> tuple[BoundAccount | None, str | None, str, str]:
        owner = is_bot_owner(user_pm)
        if selector and selector.strip():
            account = self.bindings.resolve_account(user_id, selector)
            if account is not None:
                return account, account.config_name, account.alias, ""
            if owner:
                server_configs = await client.list_configs()
                if selector.strip() in server_configs:
                    return None, selector.strip(), selector.strip(), ""
                return None, None, "", f"❌ 未找到绑定账号或服务端配置「{selector.strip()}」。"
            return (
                None,
                None,
                "",
                f"❌ 未找到你绑定的账号「{selector.strip()}」，请先发送 {cmd_prefix}用户列表 查看。",
            )

        active_account = self.bindings.get_active_account(user_id)
        if active_account is not None:
            return active_account, active_account.config_name, active_account.alias, ""
        if owner:
            return None, None, "全部默认配置", ""
        return (
            None,
            None,
            "",
            f"❌ 你还没有扫码绑定过账号，请先发送 {cmd_prefix}扫码登录 进行绑定。",
        )

    async def stop_current(
        self,
        client: SRAClient,
        *,
        user_id: str,
        user_pm: int | None,
    ) -> str:
        async with self._lock:
            status = await client.get_task_status()
            await self._cleanup_stale_session_locked(client, status)
            active = self._active
            owner = is_bot_owner(user_pm)

            if active is not None and active.user_id != str(user_id) and not owner:
                return f"⏳ 当前由其他用户正在使用 SRA（{active.label}），仅本人或 Bot 主人可停止。"

            if active is None and not status.is_running:
                return "ℹ️ 当前没有正在运行的 SRA 任务。"

            if active is None and status.is_running and not owner:
                return "⏳ SRA 服务端当前正在执行外部任务，仅 Bot 主人可强制停止。"

            is_admin_interrupt = active is not None and active.user_id != str(user_id)
            reason = "admin_interrupt" if is_admin_interrupt else "owner_stop"
            notify_text = (
                f"⚠️ 你的 SRA {active.label}（{active.alias}）已被管理员强制中断。"
                if is_admin_interrupt and active is not None
                else None
            )
            prev = await self._interrupt_existing_locked(
                client,
                reason=reason,
                notify_text=notify_text,
            )
            if is_admin_interrupt and prev is not None:
                return f"⚡ 已强制中断 QQ {prev.user_id} 的 SRA {prev.label}（{prev.alias}）。"
            if prev is not None:
                extra = ""
                if prev.session_type == "qr_login":
                    if prev.cookie_saved:
                        extra = "\n✅ 本次登录态 Cookie 已保存并绑定，后续可直接复用。"
                    else:
                        extra = (
                            f"\n⚠️ 停止时 SRA 尚未完成 Cookie 保存，下次仍需重新发送 {prev.cmd_prefix}扫码登录{prev.alias}。"
                        )
                return f"⏹️ 已发送停止信号，正在停止你的 SRA {prev.label}（{prev.alias}）。{extra}"
            return "⏹️ 已向 SRA 服务端发送停止信号。"

    async def _poll_session(
        self,
        session: ActiveSession,
        client: SRAClient,
        *,
        poll_interval: float,
        qr_poll_interval: float,
    ) -> None:
        max_duration = (
            session.max_duration
            if session.max_duration is not None
            else (
                self._max_qr_duration
                if session.session_type in {"qr_login", "login"}
                else self._max_task_duration
            )
        )
        consecutive_errors = 0
        last_unit = ""
        try:
            while True:
                in_login_stage = (
                    session.session_type in {"qr_login", "login"}
                    or not session.saw_running
                    or ("startgame" in last_unit.lower() or "启动游戏" in last_unit)
                )
                interval = qr_poll_interval if in_login_stage else poll_interval
                await asyncio.sleep(interval)

                if time.monotonic() - session.started_at > max_duration:
                    await self._handle_timeout(session, client, max_duration)
                    return

                try:
                    status = await client.get_task_status()
                    consecutive_errors = 0
                except SRAClientError as exc:
                    consecutive_errors += 1
                    logger.warning(f"[SRA] 轮询状态失败({consecutive_errors}): {exc}")
                    if consecutive_errors >= _MAX_CONSECUTIVE_POLL_ERRORS:
                        await self._reset_relogin_safely(client, session)
                        await self._safe_send(
                            session.send,
                            f"❌ 连续多次无法连接 SRA 服务端（{exc.message}），已停止本次监控并释放占用。",
                        )
                        return
                    continue

                if status.is_running:
                    session.saw_running = True
                    last_unit = status.unit
                    await self._inspect_runtime_progress(session, client)
                    continue

                elapsed = time.monotonic() - session.started_at
                is_stale_prev = (
                    bool(session.baseline_session_id)
                    and status.session_id == session.baseline_session_id
                    and not session.saw_running
                )
                if (status.status == "idle" or is_stale_prev) and not session.saw_running and elapsed < _START_GRACE_SECONDS:
                    continue

                should_continue = await self._handle_terminal_status(session, client, status)
                if should_continue:
                    last_unit = "StartGameTask"
                    continue
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(f"[SRA] 后台轮询异常: {exc}")
            await self._reset_relogin_safely(client, session)
            await self._safe_send(
                session.send,
                f"❌ SRA {session.label}（{session.alias}）监控发生异常，已自动释放占用。",
            )
        finally:
            await self._reset_relogin_safely(client, session)
            if self._active is session:
                self._active = None

    async def _handle_timeout(
        self,
        session: ActiveSession,
        client: SRAClient,
        max_duration: float,
    ) -> None:
        session.stop_reason = "timeout"
        session.terminal_handled = True
        logger.warning(
            f"[SRA] 会话超时({max_duration:.0f}s)，自动停止任务并退出游戏: "
            f"type={session.session_type}, alias={session.alias}"
        )
        await self._sync_cookie_state_from_logs(session, client)
        await self._reset_relogin_safely(client, session)

        with suppress(SRAClientError):
            await client.stop_task()
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            try:
                status = await client.get_task_status()
            except SRAClientError:
                break
            if not status.is_running:
                break
            await asyncio.sleep(0.5)

        exited_game = await self._exit_game_safely(client, context="超时")

        prefix_tag = "[自动每日] " if session.is_auto_daily else ""
        exit_note = "并已退出游戏" if exited_game else "（退出游戏指令已尝试）"
        await self._safe_send(
            session.send,
            f"⏰ {prefix_tag}SRA {session.label}（{session.alias}）已超过最长运行时间"
            f"（{format_duration(max_duration)}），已自动停止任务{exit_note}并释放占用。",
        )

    async def _sync_cookie_state_from_logs(
        self,
        session: ActiveSession,
        client: SRAClient,
    ) -> list[str]:
        logs: list[str] = []
        try:
            logs = await client.get_logs(25)
        except SRAClientError:
            return []
        new_logs = extract_new_logs(session.baseline_logs, logs)
        if any(any(kw in line for kw in _COOKIE_SAVED_KEYWORDS) for line in new_logs):
            if not session.cookie_saved:
                session.cookie_saved = True
                await self._reset_relogin_safely(client, session)
                if session.config_name:
                    if session.session_type == "qr_login":
                        self.bindings.bind_account(
                            session.user_id,
                            session.alias,
                            session.config_name,
                            set_active=True,
                            cookie_valid=True,
                        )
                    else:
                        self.bindings.touch_login(
                            session.user_id,
                            session.config_name,
                            cookie_valid=True,
                        )
        if any(any(kw in line for kw in _COOKIE_MISSING_KEYWORDS) for line in new_logs):
            session.cookie_missing = True
        return new_logs

    async def _inspect_runtime_progress(
        self,
        session: ActiveSession,
        client: SRAClient,
    ) -> None:
        new_logs = await self._sync_cookie_state_from_logs(session, client)

        if (
            session.session_type == "qr_login"
            and not session.qr_scanned_notified
            and any(any(kw in line for kw in _QR_SCANNED_KEYWORDS) for line in new_logs)
        ):
            session.qr_scanned_notified = True
            await self._safe_send(
                session.send,
                f"📲 账号【{session.alias}】已扫码确认！SRA 正在进入云游戏并保存登录态 Cookie，请稍候（完成前请勿停止）...",
            )

        qr_logged = any(
            any(keyword in line for keyword in _QR_TRIGGER_KEYWORDS)
            for line in new_logs
        )

        qr: SRAQRCode | None = None
        try:
            qr = await client.get_cloudgame_qrcode()
        except SRAClientError:
            return

        if qr is None:
            return
        if qr.sha256 == session.last_sent_qr_hash:
            return
        if qr.sha256 == session.baseline_qr_hash and not qr_logged:
            return

        is_refresh = session.qr_notified
        session.last_sent_qr_hash = qr.sha256
        session.qr_notified = True

        if session.session_type == "qr_login":
            if is_refresh:
                header = f"🔄 登录二维码已刷新，请扫描最新二维码（账号：{session.alias}）："
            else:
                header = f"📱 请使用米游社 App 扫描下方二维码登录（账号：{session.alias}）："
            await self._safe_send(session.send, header)
            await self._safe_send(session.send, qr.image_bytes)
            return

        # Option A: for login/task, proactively warn on expired session and send fresh QR code.
        if not session.login_fallback_notified:
            session.login_fallback_notified = True
            header = (
                f"⚠️ 账号【{session.alias}】已保存的登录态已失效（自动登录失败），"
                f"已自动为你获取续期二维码，请使用米游社 App 扫描继续；"
                f"如需取消请发送 {session.cmd_prefix}停止："
            )
        else:
            header = f"🔄 账号【{session.alias}】续期二维码已刷新，请扫描最新二维码："
        await self._safe_send(session.send, header)
        await self._safe_send(session.send, qr.image_bytes)

    async def _handle_terminal_status(
        self,
        session: ActiveSession,
        client: SRAClient,
        status: SRATaskStatus,
    ) -> bool:
        if session.terminal_handled:
            return False
        session.terminal_handled = True
        logger.info(
            f"[SRA] 会话结束: type={session.session_type}, alias={session.alias}, status={status.status}"
        )
        await self._sync_cookie_state_from_logs(session, client)
        await self._reset_relogin_safely(client, session)
        elapsed_text = format_duration(time.monotonic() - session.started_at)

        if status.status == "stopped":
            if session.stop_reason in {"admin_interrupt", "owner_stop"}:
                return False
            await self._safe_send(
                session.send,
                f"⚠️ SRA {session.label}（{session.alias}）已在服务端停止（耗时 {elapsed_text}）。",
            )
            if session.session_type == "task":
                await self._exit_game_safely(client, context="每日任务停止")
            return False

        if status.status == "failed":
            # If QR scan succeeded and saved cookies, but StartGameTask stayed on game login screen
            # and timed out/failed before entering world, auto-trigger one cookie-based login pass.
            if (
                session.session_type == "qr_login"
                and session.cookie_saved
                and not session.auto_login_retried
                and session.config_name
            ):
                session.auto_login_retried = True
                qr_hash, baseline_logs = await self._capture_baseline(client)
                ok, _ = await client.run_single_task("StartGameTask", session.config_name)
                if ok:
                    session.session_type = "login"
                    session.baseline_qr_hash = qr_hash
                    session.baseline_logs = baseline_logs
                    session.baseline_session_id = status.session_id
                    session.saw_running = False
                    session.terminal_handled = False
                    await self._safe_send(
                        session.send,
                        f"🔄 账号【{session.alias}】扫码已成功并保存 Cookie，检测到停留在游戏登录界面，正在自动执行一次登录...",
                    )
                    return True

            recent_logs = await self._fetch_recent_log_tail(client, session.baseline_logs, limit=6)
            login_failed = (
                session.session_type in {"qr_login", "login"}
                or session.login_fallback_notified
                or session.cookie_missing
                or any(any(kw in line for kw in _LOGIN_FAILURE_KEYWORDS) for line in recent_logs)
            )
            if login_failed and session.config_name and not session.cookie_saved:
                self.bindings.set_cookie_valid(session.user_id, session.config_name, False)

            reason = status.error or (recent_logs[-1] if recent_logs else "未知原因")
            prefix_tag = "[自动每日] " if session.is_auto_daily else ""
            lines = [
                f"❌ {prefix_tag}SRA {session.label}失败（账号/配置：{session.alias}，耗时 {elapsed_text}）",
                f"📝 失败原因：{reason}",
            ]
            if login_failed:
                lines.append(
                    f"🔑 提示：登录失败或登录态已过期，请发送 {session.cmd_prefix}扫码登录{session.alias} 重新扫码。"
                )
            if recent_logs:
                lines.append("📋 最近日志：\n" + "\n".join(recent_logs[-5:]))
            await self._safe_send(session.send, "\n".join(lines))
            if session.session_type in {"task", "qr_login", "login"}:
                await self._exit_game_safely(client, context=f"{session.label}失败")
            return False

        # Completed (or idle after running)
        if session.session_type == "qr_login":
            self.bindings.bind_account(
                session.user_id,
                session.alias,
                session.config_name,
                set_active=True,
                cookie_valid=True,
            )
            await self._safe_send(
                session.send,
                f"✅ 扫码登录成功并已进入游戏！已绑定账号【{session.alias}】并设为当前账号（耗时 {elapsed_text}）。\n"
                f"后续可直接发送 {session.cmd_prefix}登录、{session.cmd_prefix}运行 或 {session.cmd_prefix}开启自动每日。",
            )
            return False

        if session.session_type == "login":
            if session.login_fallback_notified:
                with suppress(SRAClientError):
                    await client.set_config_relogin(session.config_name, False)
            self.bindings.touch_login(session.user_id, session.config_name, cookie_valid=True)
            await self._safe_send(
                session.send,
                f"✅ 账号【{session.alias}】登录成功！（Cookie 已就绪，耗时 {elapsed_text}）\n"
                f"可继续发送 {session.cmd_prefix}运行 或 {session.cmd_prefix}开启自动每日。",
            )
            return False

        if session.config_name:
            self.bindings.touch_login(session.user_id, session.config_name, cookie_valid=True)
        prefix_tag = "[自动每日] " if session.is_auto_daily else ""
        desc = f"单任务【{session.task_name}】" if session.task_name else "每日任务"
        await self._safe_send(
            session.send,
            f"✅ {prefix_tag}SRA {desc}执行完成！\n📌 账号/配置：{session.alias}\n⏱️ 耗时：{elapsed_text}",
        )
        if session.session_type == "task":
            await self._exit_game_safely(client, context="每日任务完成")
        return False

    async def _fetch_recent_log_tail(
        self,
        client: SRAClient,
        baseline_logs: list[str],
        *,
        limit: int = 6,
    ) -> list[str]:
        try:
            latest = await client.get_logs(20)
        except SRAClientError:
            return []
        new_logs = extract_new_logs(baseline_logs, latest)
        return (new_logs or latest)[-limit:]
