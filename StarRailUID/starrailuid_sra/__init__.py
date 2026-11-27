from __future__ import annotations

from gsuid_core.bot import Bot
from gsuid_core.logger import logger
from gsuid_core.models import Event
from gsuid_core.sv import SV

from ..starrailuid_config.sr_config import (
    get_sra_access_token,
    get_sra_poll_interval,
    get_sra_qr_poll_interval,
    get_sra_request_timeout,
    get_sra_server_url,
    get_sra_template_config,
    get_sra_trigger,
)
from ..utils.error_reply import prefix as P
from ..utils.resource.RESOURCE_PATH import MAIN_PATH
from .bindings import SRABindingStore
from .client import SRAClient, SRAClientError
from .session import SRASessionManager, format_status_text, is_bot_owner

sv_sra = SV("星铁SRA助手", priority=5)

_BINDING_STORE = SRABindingStore(MAIN_PATH / "sra_bindings.json")
_SESSION_MANAGER = SRASessionManager(_BINDING_STORE)

SINGLE_TASK_ALIASES: dict[str, str] = {
    "启动游戏": "StartGameTask",
    "启动": "StartGameTask",
    "start": "StartGameTask",
    "清体力": "TrailblazePowerTask",
    "体力": "TrailblazePowerTask",
    "开拓力": "TrailblazePowerTask",
    "power": "TrailblazePowerTask",
    "领奖励": "ReceiveRewardsTask",
    "奖励": "ReceiveRewardsTask",
    "日常奖励": "ReceiveRewardsTask",
    "rewards": "ReceiveRewardsTask",
    "旷宇纷争": "CosmicStrifeTask",
    "货币战争": "CosmicStrifeTask",
    "差分宇宙": "CosmicStrifeTask",
    "strife": "CosmicStrifeTask",
    "任务完成": "MissionAccomplishTask",
    "收尾": "MissionAccomplishTask",
    "退出": "MissionAccomplishTask",
    "finish": "MissionAccomplishTask",
}

_SUBCOMMAND_ALIASES: dict[str, str] = {
    "": "help",
    "帮助": "help",
    "help": "help",
    "扫码登录": "qr_login",
    "扫码": "qr_login",
    "qr": "qr_login",
    "用户列表": "users",
    "已登录": "users",
    "账号": "users",
    "账号列表": "users",
    "users": "users",
    "切换": "switch",
    "切换用户": "switch",
    "切换账号": "switch",
    "switch": "switch",
    "解绑": "unbind",
    "删除账号": "unbind",
    "unbind": "unbind",
    "登录": "login",
    "login": "login",
    "运行": "run",
    "日常": "run",
    "执行": "run",
    "run": "run",
    "单任务": "single",
    "single": "single",
    "状态": "status",
    "status": "status",
    "停止": "stop",
    "强停": "stop",
    "中断": "stop",
    "stop": "stop",
    "配置": "configs",
    "配置列表": "configs",
    "configs": "configs",
    "截图": "screenshot",
    "screenshot": "screenshot",
    "日志": "logs",
    "logs": "logs",
    "测试": "test",
    "ping": "test",
    "test": "test",
}


def parse_sra_command(raw_text: str, trigger: str) -> tuple[bool, str, str]:
    """Match configured trigger (case-insensitive) and split into (matched, subcommand, rest)."""
    text = raw_text.strip()
    trig = trigger.strip()
    if not text or not trig:
        return False, "", ""
    if not text.lower().startswith(trig.lower()):
        return False, "", ""

    remainder = text[len(trig) :]
    if remainder and remainder[0].isascii() and remainder[0].isalnum():
        return False, "", ""

    body = remainder.strip()
    if not body:
        return True, "help", ""

    parts = body.split(maxsplit=1)
    first = parts[0]
    rest = parts[1].strip() if len(parts) > 1 else ""
    action = _SUBCOMMAND_ALIASES.get(first.lower()) or _SUBCOMMAND_ALIASES.get(first)
    if action is not None:
        return True, action, rest

    # Support compact commands without space like `srsra扫码登录大号` or `srsra切换2`
    for alias in sorted(_SUBCOMMAND_ALIASES, key=len, reverse=True):
        if not alias:
            continue
        if body.lower().startswith(alias.lower()):
            tail = body[len(alias) :]
            if alias.isascii() and tail and tail[0].isascii() and tail[0].isalnum():
                continue
            return True, _SUBCOMMAND_ALIASES[alias], tail.strip()

    return True, "unknown", body


def resolve_single_task_name(raw_name: str) -> str:
    key = raw_name.strip()
    return SINGLE_TASK_ALIASES.get(key) or SINGLE_TASK_ALIASES.get(key.lower()) or key


def _build_client() -> SRAClient:
    return SRAClient(
        base_url=get_sra_server_url(),
        access_token=get_sra_access_token(),
        timeout=get_sra_request_timeout(),
    )


def _cmd_prefix() -> str:
    return f"{P}{get_sra_trigger()}"


def _format_help(cmd: str) -> str:
    return "\n".join(
        [
            f"🤖 StarRailAssistant (SRA) 助手指令（前缀：{cmd}）",
            f"• {cmd} 扫码登录 [别名]：获取云游戏二维码，扫码后自动绑定当前 QQ",
            f"• {cmd} 用户列表 [全部]：查看已绑定的扫码登录用户（主人可查全部）",
            f"• {cmd} 切换 <序号/别名>：切换当前 QQ 使用的绑定账号",
            f"• {cmd} 解绑 <序号/别名>：解除当前 QQ 与指定账号的绑定",
            f"• {cmd} 登录 [序号/别名]：直接登录当前/指定绑定账号（失效主动提醒并重发二维码）",
            f"• {cmd} 运行 [序号/别名]：执行每日任务，完成后主动推送结果",
            f"• {cmd} 单任务 <任务名> [序号/别名]：执行单项任务（启动游戏/清体力/领奖励/货币战争/任务完成）",
            f"• {cmd} 状态：查看当前任务状态与占用情况",
            f"• {cmd} 停止：停止当前任务/扫码（本人可停自己的，主人可强制中断）",
            f"• {cmd} 截图 / {cmd} 日志 [条数]：获取当前游戏截图或最近日志",
            f"• {cmd} 配置 / {cmd} 测试：查看服务端配置列表或测试连通性",
        ]
    )


async def _handle_users(
    bot: Bot,
    ev: Event,
    client: SRAClient,
    rest: str,
    cmd: str,
) -> None:
    show_all = rest.strip().lower() in {"全部", "all"}
    server_configs: set[str] = set()
    server_error = ""
    try:
        server_configs = set(await client.list_configs())
    except SRAClientError as exc:
        server_error = exc.message

    if show_all:
        if not is_bot_owner(ev.user_pm):
            await bot.send("❌ 仅 Bot 主人可查看全部用户列表。")
            return
        all_bindings = _BINDING_STORE.all_bindings()
        lines = ["👥 SRA 服务端已登录/绑定用户（全部）："]
        if all_bindings:
            for qq, (accounts, active_alias) in all_bindings.items():
                for acc in accounts:
                    active_tag = " [当前]" if acc.alias == active_alias else ""
                    state = (
                        "服务端正常"
                        if (not server_error and acc.config_name in server_configs)
                        else ("状态未知" if server_error else "服务端配置缺失")
                    )
                    lines.append(
                        f"• QQ {qq} | {acc.alias}{active_tag} ({acc.config_name}) - {state}"
                    )
        else:
            lines.append("（暂无 QQ 扫码绑定记录）")
        if server_configs:
            bound_configs = {
                acc.config_name
                for accounts, _ in all_bindings.values()
                for acc in accounts
            }
            unbound = sorted(server_configs - bound_configs)
            if unbound:
                lines.append(f"📁 服务端未绑定配置：{', '.join(unbound)}")
        if server_error:
            lines.append(f"⚠️ 服务端状态校验失败：{server_error}")
        await bot.send("\n".join(lines))
        return

    accounts, active_alias = _BINDING_STORE.list_accounts(ev.user_id)
    if not accounts:
        await bot.send(f"📭 你还没有扫码绑定过账号，请先发送 {cmd} 扫码登录。")
        return

    lines = ["👥 你已绑定的 SRA 用户列表："]
    for idx, acc in enumerate(accounts, start=1):
        active_tag = " ⭐[当前]" if acc.alias == active_alias else ""
        if server_error:
            state = "服务端状态未知"
        elif acc.config_name in server_configs:
            state = "已就绪"
        else:
            state = "服务端配置缺失(需重扫)"
        last_time = acc.last_login_at or acc.bound_at or "未知"
        lines.append(f"{idx}. {acc.alias}{active_tag} | {state} | 最近登录：{last_time}")
    lines.append(f"💡 使用 {cmd} 切换 <序号/别名> 切换账号，或 {cmd} 登录 / {cmd} 运行。")
    if server_error:
        lines.append(f"⚠️ 无法校验服务端配置列表：{server_error}")
    await bot.send("\n".join(lines))


async def handle_sra_command(bot: Bot, ev: Event, action: str, rest: str) -> None:
    cmd = _cmd_prefix()
    user_id = str(ev.user_id)
    user_pm = getattr(ev, "user_pm", 6)

    if action == "help":
        await bot.send(_format_help(cmd))
        return

    if action == "unknown":
        await bot.send(f"❓ 未识别的 SRA 子命令「{rest}」，发送 {cmd} 帮助 查看可用指令。")
        return

    if action == "switch":
        if not rest:
            await bot.send(f"用法：{cmd} 切换 <序号/别名>")
            return
        switched = _BINDING_STORE.switch_account(user_id, rest)
        if switched is None:
            await bot.send(f"❌ 未找到已绑定账号「{rest}」，请先使用 {cmd} 用户列表 查看。")
            return
        await bot.send(f"✅ 已切换当前 SRA 账号为【{switched.alias}】（配置：{switched.config_name}）。")
        return

    if action == "unbind":
        if not rest:
            await bot.send(f"用法：{cmd} 解绑 <序号/别名>")
            return
        removed = _BINDING_STORE.unbind_account(user_id, rest)
        if removed is None:
            await bot.send(f"❌ 未找到已绑定账号「{rest}」，请先使用 {cmd} 用户列表 查看。")
            return
        await bot.send(f"✅ 已解绑账号【{removed.alias}】。")
        return

    try:
        client = _build_client()
    except SRAClientError as exc:
        await bot.send(f"❌ {exc.message}")
        return

    try:
        if action == "test":
            ok, auth_msg = await client.check_auth()
            if not ok:
                await bot.send(f"❌ SRA 鉴权失败：{auth_msg}")
                return
            info = await client.get_system_info()
            version = info.get("version") or "未知"
            os_ver = info.get("osVersion") or "未知"
            await bot.send(
                f"✅ SRA 服务端连接正常！\n"
                f"🌐 地址：{client.base_url}\n"
                f"📦 版本：{version}\n"
                f"💻 系统：{os_ver}"
            )
            return

        if action == "users":
            await _handle_users(bot, ev, client, rest, cmd)
            return

        if action == "configs":
            allowed, deny_msg, _ = await _SESSION_MANAGER.check_readonly_access(
                client, user_id, user_pm
            )
            if not allowed:
                await bot.send(deny_msg)
                return
            configs = await client.list_configs()
            if not configs:
                await bot.send("📁 SRA 服务端暂无配置。")
                return
            await bot.send("📁 SRA 服务端配置列表：\n" + "\n".join(f"• {name}" for name in configs))
            return

        if action == "status":
            allowed, deny_msg, status = await _SESSION_MANAGER.check_readonly_access(
                client, user_id, user_pm
            )
            if not allowed:
                await bot.send(deny_msg)
                return
            await bot.send(format_status_text(status, _SESSION_MANAGER.active_session))
            return

        if action == "stop":
            reply = await _SESSION_MANAGER.stop_current(
                client,
                user_id=user_id,
                user_pm=user_pm,
            )
            await bot.send(reply)
            return

        if action == "screenshot":
            allowed, deny_msg, _ = await _SESSION_MANAGER.check_readonly_access(
                client, user_id, user_pm
            )
            if not allowed:
                await bot.send(deny_msg)
                return
            image_bytes = await client.get_screenshot()
            await bot.send(image_bytes)
            return

        if action == "logs":
            allowed, deny_msg, _ = await _SESSION_MANAGER.check_readonly_access(
                client, user_id, user_pm
            )
            if not allowed:
                await bot.send(deny_msg)
                return
            count = 15
            if rest:
                if rest.isdigit():
                    count = max(1, min(int(rest), 50))
                else:
                    await bot.send(f"用法：{cmd} 日志 [条数(1-50)]")
                    return
            logs = await client.get_logs(count)
            if not logs:
                await bot.send("📋 SRA 服务端暂无日志。")
                return
            await bot.send(f"📋 SRA 最近 {len(logs)} 条日志：\n" + "\n".join(logs))
            return

        if action == "qr_login":
            reply = await _SESSION_MANAGER.start_qr_login(
                client,
                user_id=user_id,
                user_pm=user_pm,
                requested_alias=rest or None,
                template_config=get_sra_template_config(),
                send=bot.send,
                cmd_prefix=cmd,
                qr_poll_interval=get_sra_qr_poll_interval(),
            )
            await bot.send(reply)
            return

        if action == "login":
            reply = await _SESSION_MANAGER.start_account_login(
                client,
                user_id=user_id,
                user_pm=user_pm,
                selector=rest or None,
                template_config=get_sra_template_config(),
                send=bot.send,
                cmd_prefix=cmd,
                qr_poll_interval=get_sra_qr_poll_interval(),
            )
            await bot.send(reply)
            return

        if action == "run":
            reply = await _SESSION_MANAGER.start_task(
                client,
                user_id=user_id,
                user_pm=user_pm,
                selector=rest or None,
                template_config=get_sra_template_config(),
                send=bot.send,
                cmd_prefix=cmd,
                poll_interval=get_sra_poll_interval(),
                qr_poll_interval=get_sra_qr_poll_interval(),
            )
            await bot.send(reply)
            return

        if action == "single":
            parts = rest.split(maxsplit=1)
            if not parts or not parts[0].strip():
                await bot.send(
                    f"用法：{cmd} 单任务 <任务名> [序号/别名]\n"
                    "支持别名：启动游戏 / 清体力 / 领奖励 / 货币战争 / 任务完成，或直接填 SRA 任务类名。"
                )
                return
            task_name = resolve_single_task_name(parts[0])
            selector = parts[1].strip() if len(parts) > 1 else None
            reply = await _SESSION_MANAGER.start_task(
                client,
                user_id=user_id,
                user_pm=user_pm,
                selector=selector,
                template_config=get_sra_template_config(),
                send=bot.send,
                cmd_prefix=cmd,
                poll_interval=get_sra_poll_interval(),
                qr_poll_interval=get_sra_qr_poll_interval(),
                single_task_name=task_name,
            )
            await bot.send(reply)
            return
    except SRAClientError as exc:
        logger.warning(f"[SRA] 指令 {action} 请求失败: {exc.message}")
        await bot.send(f"❌ {exc.message}")


@sv_sra.on_regex(r"^(?P<raw>[\s\S]+)$", block=False)
async def sra_dispatch(bot: Bot, ev: Event) -> None:
    raw = ""
    if hasattr(ev, "regex_dict") and isinstance(ev.regex_dict, dict):
        raw = str(ev.regex_dict.get("raw") or "")
    if not raw:
        raw = str(getattr(ev, "text", "") or "")

    matched, action, rest = parse_sra_command(raw, get_sra_trigger())
    if not matched:
        return
    await handle_sra_command(bot, ev, action, rest)
