from importlib.util import find_spec
import sys

from gsuid_core.logger import logger
from gsuid_core.sv import Plugins

if "starrail_damage_cal" not in sys.modules and find_spec("starrail_damage_cal") is None:
    logger.warning(
        "StarRailUID 缺少 starrail-damage-cal。请在早柚核心运行环境执行 "
        f'uv pip install --python "{sys.executable}" starrail-damage-cal 后重启核心。'
        "下载游戏资源不能安装 Python 依赖。"
    )

Plugins(name="StarRailUID", force_prefix=["sr"], allow_empty_prefix=False)
