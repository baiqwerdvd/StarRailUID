from typing import Dict

from gsuid_core.utils.plugins_config.models import (
    GSC,
    GsBoolConfig,
    GsListStrConfig,
    GsStrConfig,
)

CONIFG_DEFAULT: Dict[str, GSC] = {
    "SignTime": GsListStrConfig("每晚签到时间设置", "每晚米游社签到时间设置(时,分)", ["0", "38"]),
    "PrivateSignReport": GsBoolConfig(
        "签到私聊报告",
        "关闭后将不再给任何人推送当天签到任务完成情况",
        False,
    ),
    "SchedSignin": GsBoolConfig(
        "定时签到",
        "开启后每晚00:30将开始自动签到任务",
        True,
    ),
    "CrazyNotice": GsBoolConfig(
        "催命模式",
        "开启后当达到推送阈值将会一直推送",
        False,
    ),
    "StarRailPrefix": GsStrConfig(
        "插件命令前缀(确认无冲突再修改)",
        "用于本插件的前缀设定",
        "sr",
    ),
    "WidgetResin": GsBoolConfig(
        "体力使用组件API",
        "开启后mr功能将转为调用组件API, 可能缺失数据、数据不准",
        True,
    ),
    "StaminaCheck": GsBoolConfig(
        "定时检查体力(全体)",
        "开启后将定时检查体力是否超过阈值",
        True,
    ),
    "PanelSource": GsStrConfig(
        "角色面板数据源",
        "auto: 优先米游社失败回退mihomo; mihomo: 始终使用mihomo",
        "auto",
    ),
    "SRAServerUrl": GsStrConfig(
        "SRA服务端地址",
        "StarRailAssistant服务端HTTP地址, 例如 http://127.0.0.1:5073",
        "",
    ),
    "SRAAccessToken": GsStrConfig(
        "SRA访问令牌",
        "可选, SRA服务端X-Access-Token鉴权令牌",
        "",
    ),
    "SRATrigger": GsStrConfig(
        "SRA指令触发词",
        "SRA助手指令触发词(配合插件前缀使用, 默认 srsra)",
        "sra",
    ),
    "SRATemplateConfig": GsStrConfig(
        "SRA模板配置名",
        "为扫码用户自动创建配置时复制的SRA模板配置名",
        "Default",
    ),
    "SRAPollInterval": GsStrConfig(
        "SRA任务轮询间隔(秒)",
        "后台轮询每日任务状态并主动推送结果的间隔秒数",
        "10",
    ),
    "SRAQrPollInterval": GsStrConfig(
        "SRA扫码轮询间隔(秒)",
        "扫码登录期间轮询二维码与登录状态的间隔秒数",
        "3",
    ),
    "SRARequestTimeout": GsStrConfig(
        "SRA请求超时(秒)",
        "请求SRA服务端HTTP接口的超时秒数",
        "15",
    ),
    "SRATaskTimeoutMinutes": GsStrConfig(
        "SRA每日任务超时时间(分钟)",
        "单个每日/单项任务最长运行分钟数(默认30), 超时自动结束任务并退出游戏",
        "30",
    ),
    "SRAAutoDailyTime": GsListStrConfig(
        "SRA自动每日时间设置",
        "每天按队列自动执行SRA每日任务的时间(时,分), 默认每天06:00",
        ["6", "0"],
    ),
}
