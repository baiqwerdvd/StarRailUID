import math

from gsuid_core.utils.plugins_config.gs_config import StringConfig

from ..utils.resource.RESOURCE_PATH import CONFIG_PATH
from .config_default import CONIFG_DEFAULT

srconfig = StringConfig(
    "StarRailUID",
    CONFIG_PATH,
    CONIFG_DEFAULT,
)


def get_panel_source() -> str:
    source = str(srconfig.get_config("PanelSource").data).strip().lower()
    if source == "mihomo":
        return "mihomo"
    return "auto"


def _get_positive_float(key: str, default: float, minimum: float) -> float:
    raw = str(srconfig.get_config(key).data).strip()
    try:
        value = float(raw)
    except ValueError:
        return default
    if not math.isfinite(value):
        return default
    return max(minimum, value)


def get_sra_server_url() -> str:
    return str(srconfig.get_config("SRAServerUrl").data).strip().rstrip("/")


def get_sra_access_token() -> str:
    return str(srconfig.get_config("SRAAccessToken").data).strip()


def get_sra_trigger() -> str:
    trigger = str(srconfig.get_config("SRATrigger").data).strip()
    return trigger or "sra"


def get_sra_template_config() -> str:
    name = str(srconfig.get_config("SRATemplateConfig").data).strip()
    return name or "Default"


def get_sra_poll_interval() -> float:
    return _get_positive_float("SRAPollInterval", 10.0, 2.0)


def get_sra_qr_poll_interval() -> float:
    return _get_positive_float("SRAQrPollInterval", 3.0, 1.0)


def get_sra_request_timeout() -> float:
    return _get_positive_float("SRARequestTimeout", 15.0, 3.0)


def get_sra_task_timeout_seconds() -> float:
    return _get_positive_float("SRATaskTimeoutMinutes", 30.0, 1.0) * 60.0


def get_sra_auto_daily_time() -> tuple[int, int]:
    raw = srconfig.get_config("SRAAutoDailyTime").data
    if isinstance(raw, list) and len(raw) >= 2:
        try:
            hour = int(str(raw[0]).strip())
            minute = int(str(raw[1]).strip())
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return hour, minute
        except ValueError:
            pass
    return 6, 0
