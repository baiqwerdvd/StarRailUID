from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import threading
from typing import Any

_INVALID_CHARS_RE = re.compile(r'[\\/:*?"<>|\s]+')


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sanitize_token(value: str, fallback: str = "user") -> str:
    cleaned = _INVALID_CHARS_RE.sub("_", value.strip()).strip("_.")
    return cleaned[:32] or fallback


def build_config_name(user_id: str, alias: str) -> str:
    safe_uid = sanitize_token(str(user_id), "qq")
    safe_alias = sanitize_token(alias, "default")
    return f"sra_{safe_uid}_{safe_alias}"


@dataclass(slots=True)
class BoundAccount:
    alias: str
    config_name: str
    bound_at: str
    last_login_at: str
    cookie_valid: bool = False
    auto_daily: bool = False
    auto_daily_order: int = 0

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BoundAccount | None:
        alias = str(raw.get("alias") or "").strip()
        config_name = str(raw.get("config_name") or "").strip()
        if not alias or not config_name:
            return None
        bound_at = str(raw.get("bound_at") or "")
        last_login_at = str(raw.get("last_login_at") or bound_at)
        raw_cookie_valid = raw.get("cookie_valid")
        cookie_valid = (
            bool(raw_cookie_valid)
            if isinstance(raw_cookie_valid, bool)
            else bool(last_login_at)
        )
        auto_daily = bool(raw.get("auto_daily", False))
        raw_order = raw.get("auto_daily_order", 0)
        auto_daily_order = int(raw_order) if isinstance(raw_order, int) else 0
        return cls(
            alias=alias,
            config_name=config_name,
            bound_at=bound_at,
            last_login_at=last_login_at,
            cookie_valid=cookie_valid,
            auto_daily=auto_daily,
            auto_daily_order=auto_daily_order,
        )


class SRABindingStore:
    """Thread-safe JSON persistence mapping QQ users to multiple SRA QR-login configs."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _read_raw(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"users": {}, "queue_seq": 0}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"users": {}, "queue_seq": 0}
        if not isinstance(payload, dict) or not isinstance(payload.get("users"), dict):
            return {"users": {}, "queue_seq": 0}
        if not isinstance(payload.get("queue_seq"), int):
            payload["queue_seq"] = 0
        return payload

    def _write_raw(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(f"{self.path.suffix}.tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(self.path)

    def _parse_user_entry(self, entry: Any) -> tuple[list[BoundAccount], str]:
        if not isinstance(entry, dict):
            return [], ""
        raw_accounts = entry.get("accounts")
        accounts: list[BoundAccount] = []
        if isinstance(raw_accounts, list):
            for item in raw_accounts:
                if isinstance(item, dict):
                    account = BoundAccount.from_dict(item)
                    if account is not None:
                        accounts.append(account)
        active_alias = str(entry.get("active_alias") or "").strip()
        aliases = {acc.alias for acc in accounts}
        if active_alias not in aliases:
            active_alias = accounts[0].alias if accounts else ""
        return accounts, active_alias

    @staticmethod
    def _resolve_in_accounts(
        accounts: list[BoundAccount],
        active_alias: str,
        selector: str | None = None,
    ) -> BoundAccount | None:
        if not accounts:
            return None
        if selector is None or not selector.strip():
            for account in accounts:
                if account.alias == active_alias:
                    return account
            return accounts[0]

        query = selector.strip()
        if query.isdigit():
            index = int(query) - 1
            if 0 <= index < len(accounts):
                return accounts[index]

        query_lower = query.lower()
        for account in accounts:
            if account.alias.lower() == query_lower or account.config_name.lower() == query_lower:
                return account
        return None

    def list_accounts(self, user_id: str) -> tuple[list[BoundAccount], str]:
        key = str(user_id)
        with self._lock:
            payload = self._read_raw()
            return self._parse_user_entry(payload["users"].get(key))

    def get_active_account(self, user_id: str) -> BoundAccount | None:
        accounts, active_alias = self.list_accounts(user_id)
        for account in accounts:
            if account.alias == active_alias:
                return account
        return accounts[0] if accounts else None

    def resolve_account(
        self,
        user_id: str,
        selector: str | None = None,
    ) -> BoundAccount | None:
        accounts, active_alias = self.list_accounts(user_id)
        return self._resolve_in_accounts(accounts, active_alias, selector)

    def allocate_alias_and_config(
        self,
        user_id: str,
        requested_alias: str | None = None,
    ) -> tuple[str, str]:
        accounts, _ = self.list_accounts(user_id)
        existing_by_lower = {acc.alias.lower(): acc for acc in accounts}
        if requested_alias and requested_alias.strip():
            cleaned = sanitize_token(requested_alias, "账号")[:24]
            if cleaned.lower() in existing_by_lower:
                existing = existing_by_lower[cleaned.lower()]
                return existing.alias, existing.config_name
            return cleaned, build_config_name(user_id, cleaned)

        index = 1
        while f"账号{index}".lower() in existing_by_lower:
            index += 1
        alias = f"账号{index}"
        return alias, build_config_name(user_id, alias)

    def bind_account(
        self,
        user_id: str,
        alias: str,
        config_name: str,
        *,
        set_active: bool = True,
        cookie_valid: bool = True,
    ) -> BoundAccount:
        key = str(user_id)
        now = _now_iso()
        with self._lock:
            payload = self._read_raw()
            accounts, active_alias = self._parse_user_entry(payload["users"].get(key))
            updated: BoundAccount | None = None
            for idx, existing in enumerate(accounts):
                if (
                    existing.alias.lower() == alias.lower()
                    or existing.config_name.lower() == config_name.lower()
                ):
                    updated = BoundAccount(
                        alias=alias,
                        config_name=config_name,
                        bound_at=existing.bound_at or now,
                        last_login_at=now,
                        cookie_valid=cookie_valid,
                        auto_daily=existing.auto_daily,
                        auto_daily_order=existing.auto_daily_order,
                    )
                    accounts[idx] = updated
                    break
            if updated is None:
                updated = BoundAccount(
                    alias=alias,
                    config_name=config_name,
                    bound_at=now,
                    last_login_at=now,
                    cookie_valid=cookie_valid,
                )
                accounts.append(updated)

            new_active = updated.alias if set_active or not active_alias else active_alias
            payload["users"][key] = {
                "active_alias": new_active,
                "accounts": [asdict(acc) for acc in accounts],
            }
            self._write_raw(payload)
            return updated

    def touch_login(
        self,
        user_id: str,
        config_name: str,
        *,
        cookie_valid: bool | None = True,
    ) -> None:
        key = str(user_id)
        now = _now_iso()
        with self._lock:
            payload = self._read_raw()
            accounts, active_alias = self._parse_user_entry(payload["users"].get(key))
            changed = False
            for acc in accounts:
                if acc.config_name == config_name:
                    acc.last_login_at = now
                    if cookie_valid is not None:
                        acc.cookie_valid = cookie_valid
                    changed = True
                    break
            if changed:
                payload["users"][key] = {
                    "active_alias": active_alias,
                    "accounts": [asdict(acc) for acc in accounts],
                }
                self._write_raw(payload)

    def set_cookie_valid(self, user_id: str, config_name: str, valid: bool) -> None:
        key = str(user_id)
        with self._lock:
            payload = self._read_raw()
            accounts, active_alias = self._parse_user_entry(payload["users"].get(key))
            changed = False
            for acc in accounts:
                if acc.config_name == config_name:
                    acc.cookie_valid = valid
                    if valid:
                        acc.last_login_at = _now_iso()
                    changed = True
                    break
            if changed:
                payload["users"][key] = {
                    "active_alias": active_alias,
                    "accounts": [asdict(acc) for acc in accounts],
                }
                self._write_raw(payload)

    def set_auto_daily(
        self,
        user_id: str,
        selector: str | None,
        *,
        enabled: bool,
    ) -> tuple[BoundAccount | None, str]:
        key = str(user_id)
        with self._lock:
            payload = self._read_raw()
            accounts, active_alias = self._parse_user_entry(payload["users"].get(key))
            target = self._resolve_in_accounts(accounts, active_alias, selector)
            if target is None:
                return None, "not_found"
            if enabled and not target.cookie_valid:
                return target, "cookie_invalid"

            target.auto_daily = enabled
            if enabled:
                if target.auto_daily_order <= 0:
                    next_seq = int(payload.get("queue_seq", 0)) + 1
                    payload["queue_seq"] = next_seq
                    target.auto_daily_order = next_seq
            else:
                target.auto_daily_order = 0

            payload["users"][key] = {
                "active_alias": active_alias,
                "accounts": [asdict(acc) for acc in accounts],
            }
            self._write_raw(payload)
            return target, "ok"

    def list_auto_daily_queue(self, *, only_valid_cookie: bool = True) -> list[tuple[str, BoundAccount]]:
        items: list[tuple[int, str, BoundAccount]] = []
        for user_id, (accounts, _) in self.all_bindings().items():
            for acc in accounts:
                if not acc.auto_daily:
                    continue
                if only_valid_cookie and not acc.cookie_valid:
                    continue
                items.append((acc.auto_daily_order, user_id, acc))
        items.sort(key=lambda entry: (entry[0] or 10**9, entry[1], entry[2].alias))
        return [(user_id, acc) for _, user_id, acc in items]

    def switch_account(self, user_id: str, selector: str) -> BoundAccount | None:
        key = str(user_id)
        with self._lock:
            payload = self._read_raw()
            accounts, active_alias = self._parse_user_entry(payload["users"].get(key))
            target = self._resolve_in_accounts(accounts, active_alias, selector)
            if target is None:
                return None
            payload["users"][key] = {
                "active_alias": target.alias,
                "accounts": [asdict(acc) for acc in accounts],
            }
            self._write_raw(payload)
            return target

    def unbind_account(self, user_id: str, selector: str) -> BoundAccount | None:
        key = str(user_id)
        with self._lock:
            payload = self._read_raw()
            accounts, active_alias = self._parse_user_entry(payload["users"].get(key))
            target = self._resolve_in_accounts(accounts, active_alias, selector)
            if target is None:
                return None
            remaining = [acc for acc in accounts if acc.config_name != target.config_name]
            if remaining:
                new_active = (
                    active_alias
                    if any(acc.alias == active_alias for acc in remaining)
                    else remaining[0].alias
                )
                payload["users"][key] = {
                    "active_alias": new_active,
                    "accounts": [asdict(acc) for acc in remaining],
                }
            else:
                payload["users"].pop(key, None)
            self._write_raw(payload)
            return target

    def all_bindings(self) -> dict[str, tuple[list[BoundAccount], str]]:
        with self._lock:
            payload = self._read_raw()
            result: dict[str, tuple[list[BoundAccount], str]] = {}
            for user_id, entry in payload["users"].items():
                accounts, active_alias = self._parse_user_entry(entry)
                if accounts:
                    result[str(user_id)] = (accounts, active_alias)
            return result

    def find_owner_by_config(self, config_name: str) -> tuple[str, BoundAccount] | None:
        target = config_name.lower()
        for user_id, (accounts, _) in self.all_bindings().items():
            for acc in accounts:
                if acc.config_name.lower() == target:
                    return user_id, acc
        return None
