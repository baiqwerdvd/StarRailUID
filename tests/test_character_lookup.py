from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from tests.support import load_module, stub_module


class CharacterLookupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        paths = stub_module("paths", MAIN_PATH=self.folder)
        for key in (
            "GUIDE_CHARACTER_PATH",
            "GUIDE_LIGHT_CONE_PATH",
            "WIKI_LIGHT_CONE_PATH",
            "WIKI_MATERIAL_FOR_ROLE",
            "WIKI_RELIC_PATH",
            "WIKI_ROLE_PATH",
        ):
            setattr(paths, key, self.folder)
        sv = Mock()
        sv.on_prefix.return_value = sv.on_command.return_value = lambda func: func
        self.stubs = {
            "gsuid_core.bot": stub_module("bot", Bot=object),
            "gsuid_core.models": stub_module("models", Event=object),
            "gsuid_core.logger": stub_module("logger", logger=Mock()),
            "gsuid_core.sv": stub_module("sv", SV=Mock(return_value=sv)),
            "StarRailUID.utils.resource.RESOURCE_PATH": paths,
        }
        self.alias = load_module("StarRailUID/starrailuid_alias/alias_manager.py", self.stubs)
        self.stubs["StarRailUID.starrailuid_alias.alias_manager"] = self.alias
        self.names = load_module("StarRailUID/utils/name_covert.py", self.stubs)
        self.stubs["StarRailUID.utils.name_covert"] = self.names
        self.bot = AsyncMock()

    async def test_distinct_forms_and_custom_alias(self):
        fullwidth = "银狼ＬＶ．９９９"  # noqa: RUF001
        for name in ("银狼LV.999", "银狼 lv.999", fullwidth, "狼尊"):
            self.assertEqual(await self.names.alias_to_char_name(name), "银狼LV.999")
        self.assertEqual(self.alias.resolve_char_id("银狼"), "1006")
        self.assertIsNone(self.alias.resolve_char_id("银狼LV.998"))
        self.assertEqual(self.alias.resolve_char_id("丹恒·腾荒"), "1414")
        self.assertTrue(self.alias.add_user_alias("1506", "测试狼"))
        self.assertEqual(self.alias.resolve_char_id("测试狼"), "1506")
        self.assertFalse(self.alias.add_user_alias("1006", "银狼lv.999"))
        self.assertFalse(self.alias.add_user_alias("1006", "三月 七"))
        self.assertFalse(self.alias.add_user_alias("1006", "   "))
        self.assertTrue(self.alias.remove_user_alias("1506", " 测试狼 "))

    async def test_alias_command_accepts_variant_names(self):
        service = self.stubs["gsuid_core.sv"].SV.return_value
        service.on_regex.return_value = lambda func: func
        commands = load_module("StarRailUID/starrailuid_alias/__init__.py", self.stubs)
        pattern = service.on_regex.call_args_list[0].args[0]
        match = re.fullmatch(pattern, "银狼 lv.999别名")
        await commands.sr_alias_list(self.bot, SimpleNamespace(regex_dict=match.groupdict()))
        self.assertIn("银狼LV.999", self.bot.send.await_args.args[0])

    async def test_wiki_uses_resource_ids(self):
        convert = AsyncMock(side_effect=lambda path: path.name)
        self.stubs["gsuid_core.utils.image.convert"] = stub_module("convert", convert_img=convert)
        wiki = load_module("StarRailUID/starrailuid_wiki/__init__.py", self.stubs)
        for handler, text, filename in (
            (wiki.send_role_wiki_pic, "银狼LV.999", "1506.png"),
            (wiki.send_role_guide_pic, "银狼lv.999", "1506.png"),
            (wiki.send_material_for_role_wiki_pic, " 银狼LV.999 ", "1506.png"),
            (wiki.send_relic_wiki_pic, "云无留迹的过客", "101.png"),
            (wiki.send_role_wiki_pic, "同谐主", "8001.png"),
            (wiki.send_role_wiki_pic, "同谐主", "8005.png"),
        ):
            self.bot.send.reset_mock()
            (self.folder / filename).touch()
            await handler(self.bot, SimpleNamespace(text=text))
            self.bot.send.assert_awaited_once_with(filename)

    async def test_calc_replies_and_rejects_unknown_names(self):
        api = AsyncMock()
        api.get_avatar_detail.return_value = SimpleNamespace(
            avatar=SimpleNamespace(item_name="银狼LV.999", cur_level=70, max_level=80),
            equipment=None,
            skills=[SimpleNamespace(cur_level=7, max_level=10)],
            skills_other=[],
        )
        self.stubs.update(
            {
                "core_mihoyo.api": stub_module("api", GsBind=object, get_error=str),
                "gsuid_core.utils.database.models": stub_module("models", GsBind=object),
                "gsuid_core.utils.error_reply": stub_module("error_reply", get_error=str),
                "gsuid_core.utils.database.api": stub_module(
                    "database", get_uid=AsyncMock(return_value="123")
                ),
                "StarRailUID.utils.error_reply": stub_module("error", UID_HINT="uid"),
                "StarRailUID.utils.mys_api": stub_module("mys", mys_api=api),
            }
        )
        calc = load_module("StarRailUID/starrailuid_calc/__init__.py", self.stubs)
        await calc.send_char_calc_info(self.bot, SimpleNamespace(text="不存在的角色"))
        await calc.send_char_calc_info(self.bot, SimpleNamespace(text="爷"))
        self.assertIn("命途", self.bot.send.await_args.args[0])
        api.get_avatar_detail.assert_not_awaited()
        await calc.send_char_calc_info(self.bot, SimpleNamespace(text="银狼lv.999"))
        api.get_avatar_detail.assert_awaited_once_with("123", "1506")
        self.assertIn("还需提升 3 级", self.bot.send.await_args.args[0])
        api.get_avatar_detail.return_value = -1
        await calc.send_char_calc_info(self.bot, SimpleNamespace(text="同谐主"))
        api.get_avatar_detail.assert_awaited_with("123", "8005")
        self.bot.send.assert_awaited_with("-1")
