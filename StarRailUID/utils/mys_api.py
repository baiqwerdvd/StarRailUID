import asyncio
import copy
import time
from typing import Any, Dict, Literal, Optional, Tuple, Union

import aiohttp
from core_mihoyo.api import GsUser, _MysApi
from core_mihoyo.mys.api import ApiEndpoint
from core_mihoyo.mys.tools import (
    generate_os_ds,
    get_ds_token,
    get_web_ds_token,
    mys_version,
)
from gsuid_core.logger import logger
import msgspec

from ..sruid_utils.api.mys.api import (
    CHALLENGE_BOSS_INFO,
    CHALLENGE_INFO,
    CHALLENGE_PEAK_INFO,
    CHALLENGE_STORY_INFO,
    GRID_FIGHT_INFO,
    ROGUE_INFO,
    ROGUE_LOCUST_INFO,
    ROGUE_TOURN_INFO,
    STAR_RAIL_ACT_ID_LIST,
    STAR_RAIL_AVATAR_DETAIL,
    STAR_RAIL_AVATAR_INFO,
    STAR_RAIL_EXCHANGE_CODE,
    STAR_RAIL_FIVE_STAR_LIST,
    STAR_RAIL_GACHA_LOG,
    STAR_RAIL_GACHA_LOGIN,
    STAR_RAIL_INDEX,
    STAR_RAIL_LDGACHA_LOG,
    STAR_RAIL_LIVE_INDEX,
    STAR_RAIL_MONTH_INFO,
    STAR_RAIL_NOTE,
    STAR_RAIL_ROLE_BASIC_INFO,
    STAR_RAIL_SIGN,
    STAR_RAIL_SIGN_INFO,
    STAR_RAIL_SIGN_LIST,
    STAR_RAIL_WIDGET,
)
from ..sruid_utils.api.mys.models import (
    AbyssBossData,
    AbyssData,
    AbyssPeakData,
    AbyssStoryData,
    AvatarDetail,
    AvatarInfo,
    DailyNoteData,
    GachaLog,
    GridFightCurrency,
    MonthlyAward,
    MysSign,
    RogueData,
    RogueLocustData,
    RoleBasicInfo,
    RoleIndex,
    SignInfo,
    SignList,
    WidgetStamina,
)

RECOGNIZE_SERVER = {
    "1": "prod_gf_cn",
    "2": "prod_gf_cn",
    "5": "prod_qd_cn",
    "6": "prod_official_usa",
    "7": "prod_official_euro",
    "8": "prod_official_asia",
    "9": "prod_official_cht",
}

_MYS_INT_KEYS = {
    "id",
    "level",
    "rank",
    "rarity",
    "pos",
    "property_type",
    "times",
    "point_id",
    "point_type",
    "pre_point",
    "base_type",
    "element_id",
    "cur_enhanced_id",
}
_MYS_BOOL_KEYS = {
    "is_preview",
    "is_activated",
    "is_rank_work",
    "is_unlocked",
}


def _normalize_mys_scalar(key: str, value: Any) -> Any:
    if key in _MYS_INT_KEYS and isinstance(value, str):
        stripped = value.strip()
        if stripped.lstrip("-").isdigit():
            return int(stripped)
    if key in _MYS_BOOL_KEYS and isinstance(value, str):
        stripped = value.strip().lower()
        if stripped == "true":
            return True
        if stripped == "false":
            return False
    return value


def _normalize_mys_avatar_payload(data: Any) -> Any:
    if isinstance(data, list):
        return [_normalize_mys_avatar_payload(item) for item in data]
    if isinstance(data, dict):
        return {
            key: _normalize_mys_avatar_payload(_normalize_mys_scalar(key, value))
            for key, value in data.items()
        }
    return data


class MysApi(_MysApi):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    async def get_sr_ck(self, uid: str, mode: Literal["OWNER", "RANDOM"] = "RANDOM") -> Optional[str]:
        return await self.get_ck(uid, mode, "sr")

    async def add_sr_device_headers(self, header: Dict, uid: str) -> None:
        """为战绩API注入设备信息头，降低验证码触发概率。"""
        try:
            async with asyncio.timeout(5):
                device_id = await self.get_user_device_id(uid, "sr")
                if device_id is not None:
                    header["x-rpc-device_id"] = device_id
                fp = await self.get_user_fp(uid, "sr")
                if fp is not None:
                    header["x-rpc-device_fp"] = fp
                # 从数据库读取设备信息
                device_info = await GsUser.get_user_attr_by_uid(uid, "device_info", "sr")
                if device_info and "/" in device_info:
                    header["x-rpc-device_model"] = device_info.split("/")[1]
                else:
                    header["x-rpc-device_model"] = "Mi 10"
                header["x-rpc-sys_version"] = "13"
        except asyncio.TimeoutError:
            logger.warning("[sr_api] 注入设备头超时，跳过")

    async def _build_sr_header(self, uid: str, ck: Optional[str] = None) -> Dict:
        """构建完整的SR请求头（含设备信息），用于直接调用_mys_request，避免框架覆盖UA。"""
        header = copy.deepcopy(self._HEADER)
        if ck:
            header["Cookie"] = ck
        await self.add_sr_device_headers(header, uid)
        return header

    async def simple_sr_req(
        self,
        endpoint: ApiEndpoint,
        uid: Union[str, bool],
        params: Dict = {},  # noqa: B006
        header: Dict = {},  # noqa: B006
        cookie: Optional[str] = None,
    ) -> Union[Dict, int]:
        if isinstance(uid, str):
            header = copy.deepcopy(header)
            await self.add_sr_device_headers(header, uid)
        return await self.simple_mys_req(
            endpoint,
            uid,
            params,
            header,
            cookie,
            "sr",
        )

    async def get_sr_daily_data(self, uid: str) -> Union[DailyNoteData, int]:
        if self.check_os(uid, game_name="sr"):
            HEADER = copy.deepcopy(self._HEADER_OS)
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            header = HEADER
            data = await self.simple_sr_req(
                STAR_RAIL_NOTE,
                uid,
                params={
                    "role_id": uid,
                    "server": RECOGNIZE_SERVER.get(str(uid)[0], "prod_gf_cn"),
                },
                header=header,
            )
        else:
            data = await self.simple_sr_req(STAR_RAIL_NOTE, uid, header=self._HEADER)
        if isinstance(data, Dict):
            # workaround for mistake params in hoyolab
            if data["data"].get("accepted_epedition_num") is not None:
                data["data"]["accepted_expedition_num"] = data["data"]["accepted_epedition_num"]
            data = msgspec.convert(data["data"], type=DailyNoteData)
        return data

    async def get_widget_stamina_data(
        self,
        uid: str,
    ) -> Union[WidgetStamina, int]:
        header = copy.deepcopy(self._HEADER)
        sk = await self.get_stoken(uid, "sr")
        if sk is None:
            return -51
        header["Cookie"] = sk
        header["x-rpc-channel"] = "beta"
        device_id = await self.get_user_device_id(uid, "sr")
        header["x-rpc-device_id"] = "23" if device_id is None else device_id
        header["x-rpc-device_model"] = "Mi 10"
        fp = await self.get_user_fp(uid, "sr")
        header["x-rpc-device_fp"] = "Asmr489" if fp is None else fp
        header["DS"] = get_ds_token()
        header["Referer"] = "https://app.mihoyo.com"
        del header["Origin"]
        header["x-rpc-sys_version"] = "12"
        header["User-Agent"] = "okhttp/4.8.0"
        data = await self._mys_request(
            STAR_RAIL_WIDGET.get(),
            "GET",
            header,
            game_name="sr",
        )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=WidgetStamina)
        return data

    async def get_role_index(self, uid: str) -> Union[RoleIndex, int]:
        if self.check_os(uid, game_name="sr"):
            HEADER = copy.deepcopy(self._HEADER_OS)
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            header = HEADER
            data = await self.simple_sr_req(
                STAR_RAIL_INDEX,
                uid,
                params={
                    "role_id": uid,
                    "server": RECOGNIZE_SERVER.get(str(uid)[0], "prod_gf_cn"),
                },
                header=header,
            )
        else:
            data = await self.simple_sr_req(STAR_RAIL_INDEX, uid, header=self._HEADER)
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=RoleIndex)
        return data

    async def get_gacha_log_by_link_in_authkey(
        self,
        uid: str,
        authkey: str,
        gacha_type: str = "11",
        page: int = 1,
        end_id: str = "0",
        gacha_id: Optional[str] = None,
    ) -> Union[int, GachaLog]:
        server_id = RECOGNIZE_SERVER.get(str(uid)[0])
        if gacha_id is None:
            gacha_id = "b06a52bc37892e08837b112d28229cebca6b24a2"
        if self.check_os(uid, game_name="sr"):
            HEADER = copy.deepcopy(self._HEADER_OS)
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            header = HEADER
            url = STAR_RAIL_GACHA_LOG.get(True)
            game_biz = "hkrpg_global"
        else:
            header = self._HEADER
            if gacha_type in ["21", "22"]:
                url = STAR_RAIL_LDGACHA_LOG.get()
            else:
                url = STAR_RAIL_GACHA_LOG.get()
            game_biz = "hkrpg_cn"
        data = await self._mys_request(
            url=url + f"?authkey={authkey}",
            method="GET",
            header=header,
            params={
                "authkey_ver": "1",
                "sign_type": "2",
                "auth_appid": "webview_gacha",
                "default_gacha_type": 11,
                "gacha_id": gacha_id,
                "timestamp": str(int(time.time())),
                "lang": "zh-cn",
                "plat_type": "pc",
                "region": server_id,
                "game_biz": game_biz,
                "gacha_type": gacha_type,
                "page": page,
                "size": "20",
                "end_id": end_id,
            },
            game_name="sr",
        )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=GachaLog)
        return data

    async def login_gacha_account(
        self,
        uid: str,
        cookie: str,
    ) -> str | None:
        headers = {
            "Origin": "https://act.mihoyo.com",
            "Referer": "https://act.mihoyo.com/",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/130.0.0.0 Safari/537.36"
            ),
            "Cookie": cookie,
        }
        payload = {
            "game_biz": "hkrpg_cn",
            "lang": "zh-cn",
            "region": RECOGNIZE_SERVER.get(str(uid)[0], "prod_gf_cn"),
            "uid": str(uid),
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(STAR_RAIL_GACHA_LOGIN.get(), json=payload, headers=headers) as resp:
                    data = await resp.json()
                    if data.get("retcode") != 0:
                        logger.error(f"[mys_api] 抽卡账号登录失败: {data}")
                        return None
                    e_token = resp.cookies.get("e_hkrpg_token")
                    token_val = e_token.value if e_token else ""
                    if not token_val and "Set-Cookie" in resp.headers:
                        for part in resp.headers.get("Set-Cookie", "").split(";"):
                            if "e_hkrpg_token=" in part:
                                token_val = part.split("e_hkrpg_token=")[-1].strip()
                                break
                    if token_val:
                        return f"{cookie}; e_hkrpg_token={token_val}"
                    return cookie
        except Exception as e:
            logger.error(f"[mys_api] 抽卡账号登录请求异常: {e}")
            return None

    async def get_gacha_five_star_list(
        self,
        uid: str,
        cookie: str,
        gacha_type: str,
        device_id: str | None = None,
        max_id: str | None = None,
        version_id: str | None = None,
    ) -> dict | int:
        server_id = RECOGNIZE_SERVER.get(str(uid)[0], "prod_gf_cn")
        params = {
            "game_biz": "hkrpg_cn",
            "badge_region": server_id,
            "badge_uid": str(uid),
            "region": server_id,
            "uid": str(uid),
            "gacha_type": gacha_type,
        }
        if max_id:
            params["max_id"] = max_id
        if version_id:
            params["version_id"] = version_id

        headers = {
            "Origin": "https://act.mihoyo.com",
            "Referer": "https://act.mihoyo.com/",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/130.0.0.0 Safari/537.36"
            ),
            "Cookie": cookie,
            "x-rpc-device_id": device_id or "3c183681c7f983cb",
            "x-rpc-platform": "pc",
            "x-rpc-jump_source": "2",
        }
        return await self._mys_request(
            url=STAR_RAIL_FIVE_STAR_LIST.get(),
            method="GET",
            header=headers,
            params=params,
            game_name="sr",
        )

    async def get_avatar_info(
        self, uid: str, avatar_id: int, need_wiki: bool = False
    ) -> Union[AvatarInfo, int]:
        params = {
            "need_wiki": "true" if need_wiki else "false",
            "role_id": uid,
            "server": RECOGNIZE_SERVER.get(str(uid)[0], "prod_gf_cn"),
        }
        if self.check_os(uid, game_name="sr"):
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            header = copy.deepcopy(self._HEADER_OS)
            header["Cookie"] = ck
            header["DS"] = generate_os_ds()
            header["x-rpc-language"] = "zh-cn"
            url = STAR_RAIL_AVATAR_INFO.get(True)
            params["server"] = RECOGNIZE_SERVER.get(str(uid)[0], "prod_official_asia")
            data = await self._mys_request(
                url, "GET", header, params=params, use_proxy=True, game_name="sr"
            )
        else:
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            header = await self._build_sr_header(uid, ck)
            header["DS"] = get_ds_token("&".join(f"{k}={v}" for k, v in sorted(params.items())))
            data = await self._mys_request(
                STAR_RAIL_AVATAR_INFO.get(),
                "GET",
                header,
                params=params,
                game_name="sr",
            )
        if isinstance(data, Dict):
            normalized_data = _normalize_mys_avatar_payload(data["data"])
            data = msgspec.convert(normalized_data, type=AvatarInfo)
        return data

    async def get_avatar_panel_info(self, uid: str) -> Union[Tuple[str, AvatarInfo], int]:
        """Get full avatar panel data from MiYouShe for all characters.

        Returns (nickname, avatar_info) tuple or an error code int.
        """
        basic_info = await self.get_role_basic_info(uid)
        if isinstance(basic_info, int):
            return basic_info
        nickname = basic_info.nickname

        avatar_info = await self.get_avatar_info(uid, avatar_id=0, need_wiki=True)
        if isinstance(avatar_info, int):
            return avatar_info

        return (nickname, avatar_info)

    async def get_avatar_detail(self, uid: str, avatarid: str):
        data = await self.simple_sr_req(
            STAR_RAIL_AVATAR_DETAIL,
            uid,
            params={
                "game": "hkrpg",
                "lang": "zh-cn",
                "item_id": avatarid,
                "tab_from": "TabOwned",
                "change_target_level": "0",
                "uid": uid,
                "region": RECOGNIZE_SERVER.get(str(uid)[0], "prod_gf_cn"),
            },
            header=self._HEADER,
        )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=AvatarDetail)
        return data

    async def get_sr_sign_list(self, uid) -> Union[SignList, int]:
        is_os = self.check_os(uid, game_name="sr")
        if is_os:
            params = {
                "act_id": "e202303301540311",
                "lang": "zh-cn",
            }

        else:
            params = {
                "act_id": "e202304121516551",
                "lang": "zh-cn",
            }

        data = await self._mys_req_get(
            STAR_RAIL_SIGN_LIST,
            is_os,
            params,
            game_name="sr",
        )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=SignList)
        return data

    async def get_sr_sign_info(self, uid) -> Union[SignInfo, int]:
        is_os = self.check_os(uid, game_name="sr")
        if is_os:
            # TODO
            params = {
                "act_id": "e202303301540311",
                "lang": "zh-cn",
            }
            HEADER = copy.deepcopy(self._HEADER_OS)
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            header = HEADER
        else:
            params = {
                "act_id": "e202304121516551",
                "lang": "zh-cn",
                "region": "prod_gf_cn",
                "uid": uid,
            }
            header = self._HEADER
        data = await self._mys_req_get(
            STAR_RAIL_SIGN_INFO,
            is_os,
            params,
            header,
            game_name="sr",
        )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=SignInfo)
        return data

    async def get_abyss_info(
        self,
        uid: str,
        schedule_type="1",
        ck: Optional[str] = None,
    ) -> Union[AbyssData, int]:
        server_id = self.RECOGNIZE_SERVER.get(uid[0])
        if self.check_os(uid, game_name="sr"):
            HEADER = copy.deepcopy(self._HEADER_OS)
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            header = HEADER
            data = await self.simple_sr_req(
                CHALLENGE_INFO,
                uid,
                params={
                    "need_all": "true",
                    "role_id": uid,
                    "schedule_type": schedule_type,
                    "server": server_id,
                },
                header=header,
            )
        else:
            data = await self.simple_sr_req(
                CHALLENGE_INFO,
                uid,
                params={
                    "isPrev": "true",
                    "need_all": "true",
                    "role_id": uid,
                    "schedule_type": schedule_type,
                    "server": server_id,
                },
                cookie=ck,
                header=self._HEADER,
            )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=AbyssData)
        return data

    async def get_abyss_story_info(
        self,
        uid: str,
        schedule_type="1",
        ck: Optional[str] = None,
    ) -> Union[AbyssStoryData, int]:
        server_id = self.RECOGNIZE_SERVER.get(uid[0])
        if self.check_os(uid, game_name="sr"):
            HEADER = copy.deepcopy(self._HEADER_OS)
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            header = HEADER
            data = await self.simple_sr_req(
                CHALLENGE_STORY_INFO,
                uid,
                params={
                    "need_all": "true",
                    "role_id": uid,
                    "schedule_type": schedule_type,
                    "server": server_id,
                },
                header=header,
            )
        else:
            data = await self.simple_sr_req(
                CHALLENGE_STORY_INFO,
                uid,
                params={
                    "isPrev": "true",
                    "need_all": "true",
                    "role_id": uid,
                    "schedule_type": schedule_type,
                    "server": server_id,
                },
                cookie=ck,
                header=self._HEADER,
            )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=AbyssStoryData)

        return data

    async def get_abyss_boss_info(
        self,
        uid: str,
        schedule_type="1",
        ck: Optional[str] = None,
    ) -> Union[AbyssBossData, int]:
        server_id = self.RECOGNIZE_SERVER.get(uid[0])
        if self.check_os(uid, game_name="sr"):
            HEADER = copy.deepcopy(self._HEADER_OS)
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            header = HEADER
            data = await self.simple_sr_req(
                CHALLENGE_BOSS_INFO,
                uid,
                params={
                    "need_all": "true",
                    "role_id": uid,
                    "schedule_type": schedule_type,
                    "server": server_id,
                },
                header=header,
            )
        else:
            data = await self.simple_sr_req(
                CHALLENGE_BOSS_INFO,
                uid,
                params={
                    "isPrev": "true",
                    "need_all": "true",
                    "role_id": uid,
                    "schedule_type": schedule_type,
                    "server": server_id,
                },
                cookie=ck,
                header=self._HEADER,
            )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=AbyssBossData)
        return data

    async def get_abyss_peak_info(
        self,
        uid: str,
        schedule_type="1",
        ck: Optional[str] = None,
    ) -> Union[AbyssPeakData, int]:
        server_id = self.RECOGNIZE_SERVER.get(uid[0])
        if self.check_os(uid, game_name="sr"):
            HEADER = copy.deepcopy(self._HEADER_OS)
            ck = await self.get_sr_ck(uid, "OWNER")
            if ck is None:
                return -51
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            header = HEADER
            data = await self.simple_sr_req(
                CHALLENGE_PEAK_INFO,
                uid,
                params={
                    "need_all": "true",
                    "role_id": uid,
                    "schedule_type": schedule_type,
                    "server": server_id,
                },
                header=header,
            )
        else:
            data = await self.simple_sr_req(
                CHALLENGE_PEAK_INFO,
                uid,
                params={
                    "isPrev": "true",
                    "need_all": "true",
                    "role_id": uid,
                    "schedule_type": schedule_type,
                    "server": server_id,
                },
                cookie=ck,
                header=self._HEADER,
            )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=AbyssPeakData)
        return data

    async def get_rogue_info(
        self,
        uid: str,
        schedule_type="3",
        ck: Optional[str] = None,
    ) -> Union[RogueData, int]:
        server_id = self.RECOGNIZE_SERVER.get(uid[0])
        data = await self.simple_sr_req(
            ROGUE_INFO,
            uid,
            params={
                "need_detail": "true",
                "role_id": uid,
                "schedule_type": schedule_type,
                "server": server_id,
            },
            cookie=ck,
            header=self._HEADER,
        )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=RogueData)
        return data

    async def get_rogue_locust_info(
        self,
        uid: str,
        ck: Optional[str] = None,
    ) -> Union[RogueLocustData, int]:
        server_id = self.RECOGNIZE_SERVER.get(uid[0])
        ck = await self.get_sr_ck(uid, "OWNER")
        data = await self.simple_sr_req(
            ROGUE_LOCUST_INFO,
            uid,
            params={
                "need_detail": "true",
                "role_id": uid,
                "server": server_id,
            },
            cookie=ck,
            header=self._HEADER,
        )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=RogueLocustData)
        return data

    async def get_rogue_tourn_info(self, uid: str) -> Union[Dict, int]:
        server_id = self.RECOGNIZE_SERVER.get(uid[0])
        ck = await self.get_sr_ck(uid, "OWNER")
        if ck is None:
            return -51
        if self.check_os(uid, game_name="sr"):
            header = copy.deepcopy(self._HEADER_OS)
            header["Cookie"] = ck
            header["DS"] = generate_os_ds()
        else:
            header = copy.deepcopy(self._HEADER)
            header["Cookie"] = ck
        await self.add_sr_device_headers(header, uid)
        data = await self.simple_sr_req(
            ROGUE_TOURN_INFO,
            uid,
            params={"role_id": uid, "server": server_id},
            header=header,
            cookie=ck,
        )
        if isinstance(data, Dict):
            return data["data"]
        return data

    async def sr_mys_sign(self, uid, header=None, server_id="cn_gf01") -> Union[MysSign, int]:
        if header is None:
            header = {}
        ck = await self.get_sr_ck(uid, "OWNER")
        if ck is None:
            return -51
        if int(str(uid)[0]) < 6:
            HEADER = copy.deepcopy(self._HEADER)
            HEADER["Cookie"] = ck
            HEADER["x-rpc-app_version"] = mys_version
            HEADER["x-rpc-client_type"] = "5"
            HEADER["X_Requested_With"] = "com.mihoyo.hyperion"
            HEADER["DS"] = get_web_ds_token(True)
            HEADER["Referer"] = "https://webstatic.mihoyo.com"
            HEADER.update(header)
            data = await self._mys_request(
                url=STAR_RAIL_SIGN.get(),
                method="POST",
                header=HEADER,
                data={
                    "act_id": "e202304121516551",
                    "region": "prod_gf_cn",
                    "uid": uid,
                    "lang": "zh-cn",
                },
                game_name="sr",
            )
        else:
            HEADER = copy.deepcopy(self._HEADER_OS)
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            HEADER.update(header)
            data = await self._mys_request(
                url=STAR_RAIL_SIGN.get(True),
                method="POST",
                header=HEADER,
                data={
                    "act_id": "e202303301540311",
                    "lang": "zh-cn",
                },
                game_name="sr",
            )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=MysSign)
        return data

    async def get_sr_award(self, sr_uid, month) -> Union[MonthlyAward, int]:
        server_id = RECOGNIZE_SERVER.get(str(sr_uid)[0])
        ck = await self.get_sr_ck(sr_uid, "OWNER")
        if ck is None:
            return -51
        if int(str(sr_uid)[0]) < 6:
            HEADER = copy.deepcopy(self._HEADER)
            HEADER["Cookie"] = ck
            HEADER["DS"] = get_web_ds_token(True)
            await self.add_sr_device_headers(HEADER, str(sr_uid))
            data = await self._mys_request(
                url=STAR_RAIL_MONTH_INFO.get(),
                method="GET",
                header=HEADER,
                params={"uid": sr_uid, "region": server_id, "month": month},
                game_name="sr",
            )
        else:
            HEADER = copy.deepcopy(self._HEADER_OS)
            HEADER["Cookie"] = ck
            HEADER["DS"] = generate_os_ds()
            await self.add_sr_device_headers(HEADER, str(sr_uid))
            data = await self._mys_request(
                url=STAR_RAIL_MONTH_INFO.get(),
                method="GET",
                header=HEADER,
                params={"uid": sr_uid, "region": server_id, "month": month},
                use_proxy=True,
                game_name="sr",
            )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=MonthlyAward)
        return data

    async def get_role_basic_info(
        self,
        sr_uid: str,
    ) -> Union[RoleBasicInfo, int]:
        params = {
            "role_id": sr_uid,
            "server": RECOGNIZE_SERVER.get(str(sr_uid)[0], "prod_gf_cn"),
        }
        ck = await self.get_sr_ck(sr_uid, "OWNER")
        if ck is None:
            return -51
        header = await self._build_sr_header(sr_uid, ck)
        header["DS"] = get_ds_token("&".join(f"{k}={v}" for k, v in sorted(params.items())))
        data = await self._mys_request(
            STAR_RAIL_ROLE_BASIC_INFO.get(),
            "GET",
            header,
            params=params,
            game_name="sr",
        )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=RoleBasicInfo)
        return data

    async def get_sr_act_id(self) -> str | int:
        data = await self._mys_request(
            url=STAR_RAIL_ACT_ID_LIST.get(),
            method="GET",
            params={"offset": 0, "size": 20, "uid": 80823548},
            game_name="sr",
        )
        logger.debug(f"获取活动ID列表返回数据: {data}")
        if isinstance(data, dict):
            import re

            for p in data.get("data", {}).get("list", []):
                post = p.get("post", {}).get("post")
                if not post:
                    continue
                content = post.get("structured_content", "")
                m = re.search(
                    r"https://webstatic\.mihoyo\.com/bbs/event/live/index\.html\?act_id=([a-zA-Z0-9]+)",
                    content,
                )
                if m:
                    act_id = m.group(1)
                    return act_id
        return data

    async def get_sr_code_ver(self, act_id: str) -> str | int:
        data = await self._mys_request(
            url=STAR_RAIL_LIVE_INDEX.get(),
            method="GET",
            header={"x-rpc-act_id": act_id},
            game_name="sr",
        )
        logger.debug(f"获取兑换码版本返回数据: {data}")
        if isinstance(data, dict):
            live_data = data.get("data", {}).get("live", {})
            code_ver = live_data.get("code_ver")
            return code_ver
        return data

    async def get_sr_exchange_code(self, code_ver: str, act_id: str) -> list | int:
        now = int(time.time())
        data = await self._mys_request(
            url=STAR_RAIL_EXCHANGE_CODE.get(),
            method="GET",
            params={"version": code_ver, "time": now},
            header={"x-rpc-act_id": act_id},
            game_name="sr",
        )
        logger.debug(f"获取兑换码返回数据: {data}")
        if isinstance(data, dict):
            code_list = data.get("data", {}).get("code_list", [])
            return code_list
        return data

    async def get_sr_grid_fight_info(self, uid: str) -> Union[Dict, int]:
        server_id = self.RECOGNIZE_SERVER.get(uid[0])
        ck = await self.get_sr_ck(uid, "OWNER")
        data = await self.simple_sr_req(
            GRID_FIGHT_INFO,
            uid,
            params={
                "role_id": uid,
                "server": server_id,
            },
            header=self._HEADER,
            cookie=ck,
        )
        if isinstance(data, Dict):
            data = msgspec.convert(data["data"], type=GridFightCurrency)
        return data


mys_api = MysApi()
mys_api.RECOGNIZE_SERVER = RECOGNIZE_SERVER
