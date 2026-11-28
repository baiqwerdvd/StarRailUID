from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
from typing import Any
from urllib.parse import quote

import httpx

_DEFAULT_TASKS_CONFIG_VERSION = 4

DEFAULT_DAILY_TASK_SETTINGS: dict[str, dict[str, Any]] = {
    "trailblazePower": {
        "enabled": True,
        "useBuildTarget": True,
        "activity.enabled": True,
    },
    "receiveRewards": {
        "enabled": True,
        "rewards.assignments": True,
        "rewards.dailyTraining": True,
        "rewards.mail": True,
        "rewards.trailblazeProfile": True,
    },
}

LOCKED_TASK_OPTIONS: frozenset[tuple[str, str]] = frozenset(
    {
        ("missionAccomplished", "enabled"),
        ("missionAccomplished", "exitGame"),
    }
)


def _apply_default_daily_tasks(payload: dict[str, Any]) -> None:
    for section, defaults in DEFAULT_DAILY_TASK_SETTINGS.items():
        section_data = payload.get(section)
        if not isinstance(section_data, dict):
            section_data = {}
        section_data.update(defaults)
        payload[section] = section_data


def _apply_locked_mission_exit(payload: dict[str, Any]) -> None:
    mission = payload.get("missionAccomplished")
    if not isinstance(mission, dict):
        mission = {}
    mission["enabled"] = True
    mission["exitGame"] = True
    mission["exitApp"] = False
    mission["shutdown"] = False
    mission["sleep"] = False
    mission["logoff"] = False
    payload["missionAccomplished"] = mission


class SRAClientError(Exception):
    """Error raised when communicating with SRA-server."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(slots=True)
class SRATaskStatus:
    status: str = "idle"
    mode: str = "unknown"
    configs: list[str] = field(default_factory=list)
    unit: str = ""
    error: str = ""
    progress: list[int] = field(default_factory=list)
    session_id: str = ""
    pid: int | None = None

    @property
    def is_running(self) -> bool:
        return self.status == "running"

    @classmethod
    def from_payload(cls, data: Any) -> SRATaskStatus:
        if not isinstance(data, dict):
            return cls()
        raw_configs = data.get("configs")
        configs = [str(item) for item in raw_configs] if isinstance(raw_configs, list) else []
        raw_progress = data.get("progress")
        progress = (
            [int(item) for item in raw_progress[:2]]
            if isinstance(raw_progress, list) and len(raw_progress) >= 2
            else []
        )
        raw_pid = data.get("pid")
        pid = int(raw_pid) if isinstance(raw_pid, int) else None
        return cls(
            status=str(data.get("status") or "idle"),
            mode=str(data.get("mode") or "unknown"),
            configs=configs,
            unit=str(data.get("unit") or ""),
            error=str(data.get("error") or ""),
            progress=progress,
            session_id=str(data.get("session_id") or ""),
            pid=pid,
        )


@dataclass(slots=True)
class SRAQRCode:
    image_bytes: bytes
    sha256: str


def normalize_base_url(raw_url: str) -> str:
    url = raw_url.strip().rstrip("/")
    if not url:
        raise SRAClientError("未配置 SRA 服务端地址，请在插件配置页面填写 SRAServerUrl")
    if not url.startswith(("http://", "https://")):
        raise SRAClientError("SRA 服务端地址格式无效，请以 http:// 或 https:// 开头")
    return url


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _extract_error_message(response: httpx.Response, fallback: str) -> str:
    payload = _safe_json(response)
    if isinstance(payload, dict):
        msg = payload.get("message")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
    text = response.text.strip()
    if text and len(text) <= 200:
        return text
    return fallback


class SRAClient:
    """Async HTTP client for Shasnow/StarRailAssistant (SRA-server)."""

    def __init__(
        self,
        base_url: str,
        access_token: str = "",
        timeout: float = 15.0,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.access_token = access_token.strip()
        self.timeout = max(3.0, float(timeout))
        self._client_factory = client_factory or httpx.AsyncClient

    def _headers(self, *, include_auth: bool = True) -> dict[str, str]:
        headers: dict[str, str] = {}
        if include_auth and self.access_token:
            headers["X-Access-Token"] = self.access_token
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        include_auth: bool = True,
    ) -> httpx.Response:
        url = f"{self.base_url}{path}"
        try:
            async with self._client_factory(timeout=self.timeout) as client:
                response = await client.request(
                    method,
                    url,
                    headers=self._headers(include_auth=include_auth),
                    json=json_body,
                    params=params,
                )
        except httpx.TimeoutException as exc:
            raise SRAClientError("请求 SRA 服务端超时，请检查服务是否在线") from exc
        except httpx.RequestError as exc:
            raise SRAClientError("无法连接到 SRA 服务端，请检查地址与网络") from exc

        if response.status_code == 401:
            raise SRAClientError(
                "SRA 访问令牌校验失败，请检查配置项 SRAAccessToken",
                status_code=401,
            )
        return response

    async def _request_envelope(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        include_auth: bool = True,
        allow_business_failure: bool = False,
    ) -> tuple[bool, str, Any]:
        response = await self._request(
            method,
            path,
            json_body=json_body,
            params=params,
            include_auth=include_auth,
        )
        payload = _safe_json(response)
        if response.status_code == 409:
            msg = _extract_error_message(response, "SRA 服务端已有任务正在运行")
            raise SRAClientError(msg, status_code=409)
        if response.status_code >= 400:
            msg = _extract_error_message(response, f"SRA 服务端返回错误 (HTTP {response.status_code})")
            raise SRAClientError(msg, status_code=response.status_code)
        if not isinstance(payload, dict):
            raise SRAClientError("SRA 服务端返回了无法解析的响应格式", status_code=response.status_code)

        success = bool(payload.get("success", False))
        message = str(payload.get("message") or "")
        data = payload.get("data")
        if not success and not allow_business_failure:
            raise SRAClientError(message or "SRA 服务端返回失败", status_code=response.status_code)
        return success, message, data

    async def check_auth(self) -> tuple[bool, str]:
        response = await self._request(
            "POST",
            "/api/auth",
            json_body={"token": self.access_token},
            include_auth=False,
        )
        payload = _safe_json(response)
        if isinstance(payload, dict):
            return bool(payload.get("success", False)), str(payload.get("message") or "")
        if response.status_code == 200:
            return True, "authorized"
        return False, f"HTTP {response.status_code}"

    async def get_system_info(self) -> dict[str, Any]:
        _, _, data = await self._request_envelope("GET", "/api/app/system-info")
        return data if isinstance(data, dict) else {}

    async def list_configs(self) -> list[str]:
        _, _, data = await self._request_envelope("GET", "/api/configs")
        if not isinstance(data, list):
            return []
        return [str(item) for item in data]

    async def get_config(self, config_name: str) -> dict[str, Any]:
        encoded = quote(config_name, safe="")
        _, _, data = await self._request_envelope("GET", f"/api/configs/{encoded}")
        if not isinstance(data, dict):
            raise SRAClientError(f"配置 {config_name} 数据异常")
        return data

    async def create_config(self, config_name: str) -> None:
        encoded = quote(config_name, safe="")
        response = await self._request("POST", f"/api/configs/{encoded}")
        if response.status_code == 409:
            return
        if response.status_code >= 400:
            msg = _extract_error_message(response, f"创建配置 {config_name} 失败")
            raise SRAClientError(msg, status_code=response.status_code)

    async def update_config(self, config_name: str, payload: dict[str, Any]) -> None:
        encoded = quote(config_name, safe="")
        await self._request_envelope("PUT", f"/api/configs/{encoded}", json_body=payload)

    async def delete_config(self, config_name: str) -> bool:
        encoded = quote(config_name, safe="")
        response = await self._request("DELETE", f"/api/configs/{encoded}")
        if response.status_code == 404:
            return False
        if response.status_code >= 400:
            msg = _extract_error_message(response, f"删除配置 {config_name} 失败")
            raise SRAClientError(msg, status_code=response.status_code)
        return True

    async def ensure_qr_account_config(
        self,
        config_name: str,
        template_name: str = "Default",
        *,
        relogin: bool,
    ) -> None:
        existing_configs = await self.list_configs()
        payload: dict[str, Any]
        is_new = config_name not in existing_configs
        if not is_new:
            payload = await self.get_config(config_name)
        else:
            await self.create_config(config_name)
            payload = await self._load_template_payload(config_name, template_name, existing_configs)
            _apply_default_daily_tasks(payload)

        start_game = payload.get("startGame")
        if not isinstance(start_game, dict):
            start_game = {}
        start_game["enabled"] = True
        start_game["autologin"] = True
        start_game["loginMethod"] = 1
        start_game["relogin"] = bool(relogin)
        start_game["username"] = ""
        start_game["password"] = ""

        payload["name"] = config_name
        payload.setdefault("version", _DEFAULT_TASKS_CONFIG_VERSION)
        payload["startGame"] = start_game
        _apply_locked_mission_exit(payload)
        await self.update_config(config_name, payload)

    async def _load_template_payload(
        self,
        config_name: str,
        template_name: str,
        existing_configs: list[str],
    ) -> dict[str, Any]:
        candidates = [template_name] if template_name else []
        if "Default" not in candidates:
            candidates.append("Default")
        for candidate in candidates:
            if candidate in existing_configs:
                try:
                    data = await self.get_config(candidate)
                except SRAClientError:
                    continue
                else:
                    return dict(data)
        return {
            "name": config_name,
            "version": _DEFAULT_TASKS_CONFIG_VERSION,
            "startGame": {},
        }

    async def set_config_relogin(self, config_name: str, relogin: bool) -> None:
        payload = await self.get_config(config_name)
        start_game = payload.get("startGame")
        if not isinstance(start_game, dict):
            start_game = {}
        start_game["enabled"] = True
        start_game["autologin"] = True
        start_game["loginMethod"] = 1
        start_game["relogin"] = bool(relogin)
        start_game["username"] = ""
        start_game["password"] = ""
        payload["name"] = config_name
        payload["startGame"] = start_game
        await self.update_config(config_name, payload)

    async def ensure_relogin_disabled_if_qr(self, config_name: str) -> None:
        payload = await self.get_config(config_name)
        start_game = payload.get("startGame")
        if not isinstance(start_game, dict):
            return
        if start_game.get("loginMethod") == 1 and start_game.get("relogin") is not False:
            start_game["relogin"] = False
            start_game["autologin"] = True
            payload["name"] = config_name
            payload["startGame"] = start_game
            await self.update_config(config_name, payload)

    async def update_task_option(
        self,
        config_name: str,
        section: str,
        key: str,
        value: bool,
        *,
        enable_parent: bool = False,
    ) -> dict[str, Any]:
        if (section, key) in LOCKED_TASK_OPTIONS:
            raise SRAClientError("【完成后退出游戏】为默认开启项，不可更改")

        payload = await self.get_config(config_name)
        start_game = payload.get("startGame")
        if isinstance(start_game, dict):
            # Omit credentials so SRA preserves existing on-disk encrypted values
            start_game.pop("username", None)
            start_game.pop("password", None)

        section_data = payload.get(section)
        if not isinstance(section_data, dict):
            section_data = {}
        section_data[key] = bool(value)
        if value and enable_parent and key != "enabled":
            section_data["enabled"] = True

        payload["name"] = config_name
        payload.setdefault("version", _DEFAULT_TASKS_CONFIG_VERSION)
        payload[section] = section_data
        _apply_locked_mission_exit(payload)
        await self.update_config(config_name, payload)
        return payload

    async def run_task(self, config_name: str | None = None) -> tuple[bool, str]:
        body: dict[str, Any] = {}
        if config_name and config_name.strip():
            body["configName"] = config_name.strip()
        success, message, _ = await self._request_envelope(
            "POST",
            "/api/task/run",
            json_body=body,
            allow_business_failure=True,
        )
        return success, message

    async def run_single_task(
        self,
        task_name: str,
        config_name: str | None = None,
    ) -> tuple[bool, str]:
        body: dict[str, Any] = {"taskName": task_name}
        if config_name and config_name.strip():
            body["configName"] = config_name.strip()
        success, message, _ = await self._request_envelope(
            "POST",
            "/api/task/single",
            json_body=body,
            allow_business_failure=True,
        )
        return success, message

    async def stop_task(self) -> tuple[bool, str]:
        success, message, _ = await self._request_envelope(
            "POST",
            "/api/task/stop",
            allow_business_failure=True,
        )
        return success, message

    async def call_operator(
        self,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[bool, str, Any]:
        return await self._request_envelope(
            "POST",
            "/api/operator/call",
            json_body={"method": method, "params": params or {}},
            allow_business_failure=True,
        )

    async def exit_game(self) -> tuple[bool, str]:
        success, message, _ = await self.call_operator("kill", {})
        return success, message

    async def get_task_status(self) -> SRATaskStatus:
        _, _, data = await self._request_envelope("GET", "/api/task/status")
        return SRATaskStatus.from_payload(data)

    async def get_logs(self, count: int = 20) -> list[str]:
        safe_count = max(1, min(int(count), 100))
        _, _, data = await self._request_envelope(
            "GET",
            "/api/backend/logs",
            params={"count": safe_count},
        )
        if not isinstance(data, list):
            return []
        return [str(line) for line in data]

    async def get_screenshot(self) -> bytes:
        response = await self._request("GET", "/api/backend/screenshot")
        content_type = response.headers.get("content-type", "").lower()
        if response.status_code == 200 and content_type.startswith("image/"):
            if not response.content:
                raise SRAClientError("SRA 返回了空截图（可能开启了访客模式或游戏未运行）")
            return response.content
        msg = _extract_error_message(response, "获取游戏截图失败")
        raise SRAClientError(msg, status_code=response.status_code)

    async def get_cloudgame_qrcode(self) -> SRAQRCode | None:
        response = await self._request("GET", "/api/cloudgame/qrcode")
        if response.status_code == 404:
            return None
        content_type = response.headers.get("content-type", "").lower()
        if response.status_code == 200 and content_type.startswith("image/") and response.content:
            digest = hashlib.sha256(response.content).hexdigest()
            return SRAQRCode(image_bytes=response.content, sha256=digest)
        msg = _extract_error_message(response, "获取云游戏登录二维码失败")
        raise SRAClientError(msg, status_code=response.status_code)
