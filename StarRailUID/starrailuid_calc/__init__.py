from typing import TYPE_CHECKING

from gsuid_core.sv import SV
from gsuid_core.utils.database.api import get_uid
from gsuid_core.utils.database.models import GsBind
from gsuid_core.utils.error_reply import get_error

from ..utils.error_reply import UID_HINT
from ..utils.mys_api import mys_api
from ..utils.name_covert import alias_to_char_id

if TYPE_CHECKING:
    from gsuid_core.bot import Bot
    from gsuid_core.models import Event

sv_char_calc = SV("sr养成计算")


@sv_char_calc.on_command("养成计算", block=True)
async def send_char_calc_info(bot: "Bot", ev: "Event"):
    name = ev.text.strip()
    char_id = await alias_to_char_id(name)
    if not char_id:
        return await bot.send("请输入正确的角色名。如 sr养成计算 希儿")
    if char_id == "8000":
        return await bot.send("请指定开拓者的命途。如 sr养成计算 同谐主")

    uid = await get_uid(bot, ev, GsBind, "sr", pattern=r"\d{9}")

    if uid is None:
        return await bot.send(UID_HINT)
    avatar_detail = await mys_api.get_avatar_detail(uid, str(char_id))
    if isinstance(avatar_detail, int):
        return await bot.send(get_error(avatar_detail))
    avatar = avatar_detail.avatar
    lines = [f"{avatar.item_name} 等级 {avatar.cur_level}/{avatar.max_level}"]
    if equipment := avatar_detail.equipment:
        lines.append(f"光锥 {equipment.item_name} 等级 {equipment.cur_level}/{equipment.max_level}")
    avatar_skills = avatar_detail.skills + avatar_detail.skills_other
    if avatar_skills:
        remaining = sum(max(0, skill.max_level - skill.cur_level) for skill in avatar_skills)
        lines.append(f"行迹升满还需提升 {remaining} 级")
    return await bot.send("\n".join(lines))
