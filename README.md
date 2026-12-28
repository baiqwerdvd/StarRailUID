# StarRailUID

<p align="center">
  <a href="https://github.com/qwerdvd/StarRailUID"><img src="https://s2.loli.net/2023/04/30/kvZgaVLo5fATI6h.png" width="256" height="256" alt="StarRailUID"></a>
</p>
<h1 align = "center">StarRailUID 0.2.0</h1>
<h4 align = "center">🚧支持OneBot(QQ)、QQ频道、微信、开黑啦、Telegram的全功能星铁Bot插件🚧</h4>
<div align = "center">
        <a href="https://docs.sayu-bot.com/" target="_blank">安装文档</a> &nbsp; · &nbsp;
        <a href="https://docs.sayu-bot.com/PluginsHelp/StarRailUID.html">指令列表</a> &nbsp; · &nbsp;
        <a href="https://docs.sayu-bot.com/常见问题/">常见问题</a>
</div>


## 丨安装提醒

> **注意：该插件为[早柚核心(gsuid_core)](https://github.com/Genshin-bots/gsuid_core)的扩展，具体安装方式可参考[GenshinUID](https://github.com/KimigaiiWuyi/GenshinUID)**
>
> **如果已经是最新版本的`gsuid_core`, 可以直接对bot发送`core安装插件starrail`，然后重启core以应用安装**
>
> 如使用命令缺失素材可尝试使用命令`sr下载全部资源`
>
> 支持NoneBot2 & HoshinoBot & ZeroBot & YunzaiBot的星穹铁道Bot插件
>
> <del>🚧插件目前还在施工中，可以使用，功能快速迭代中...🚧</del>
>
> ✨通用功能目前都已完成❤~ 撒花=*★，°*✨
> 
> ✨如果需要添加其他星铁相关功能欢迎在issues中提出✨

## 丨依赖安装

当前统一基线为 `Python 3.11+`。仓库默认使用 `uv` 开发，同时补充提供 `uv.lock`、`pdm.lock`、`poetry.lock` 和 `requirements.txt` 供不同工具链使用。

- `uv` 开发环境: `uv sync --group dev`
- `uv` 运行环境: `uv sync`
- `pdm` 开发环境: `pdm sync -G dev`
- `pdm` 运行环境: `pdm sync`
- `poetry` 开发环境: `poetry install --with dev`
- `poetry` 运行环境: `poetry install --only main`
- `pip` 运行环境: `pip install -r requirements.txt`

说明:
`requirements.txt` 由 `uv.lock` 导出，`pdm.lock` 与 `poetry.lock` 为兼容不同用户习惯而保留。若使用 Poetry，请优先使用 `Poetry 2.x`。

## 丨资源状态

发送 `sr资源状态` 可查看插件版本、`starrail-damage-cal` 包版本、当前运行数据目录中版本清单的版本，以及最近资源同步的结果、时间和失败阶段。同步记录保存在资源根目录的 `resource_sync_status.json`，重启后仍可查询；没有记录时显示“尚未检查”。

此命令只读本地文件，不联网或下载：数据按本地版本清单进行 SHA256 校验，图片仅统计当前角色、光锥核心映射对应图标的缺失和损坏数量，不代表其他攻略、立绘等资源完整，也不判断远端是否有更新。同步进行中显示“更新中”。需要更新时由管理员发送 `sr下载全部资源`。

## 丨功能

发送 `sr帮助` 查看指令。面板全局配置 `PanelSource` 支持 `auto`（优先米游社，失败回退 Mihomo）和 `mihomo`。`sr数据源` 只显示设置。

| 场景 | 示例 |
| --- | --- |
| 角色及别名 | `sr查询银狼LV.999`、`sr银狼LV.999别名`、`sr添加希儿别名自定义名称`、`sr删除希儿别名自定义名称` |
| 养成与图鉴 | `sr养成计算 希儿`（等级和行迹进度）、`sr角色图鉴 希儿`、`sr突破材料 希儿`、`sr光锥攻略 于夜色中` |
| 战绩 | `sr末日幻影`、`sr虚构叙事`、`sr异相仲裁`、`sr货币战争`、`sr差分宇宙` |
| 抽卡与直播 | `sr抽卡记录`、`sr刷新抽卡记录`、`sr兑换码`；`sr导入抽卡链接` 仅限私聊，勿公开链接 |
| 订阅 | `sr开启自动签到`；体力提醒依次发送 `sr开启推送`、`sr开启体力推送`、`sr设置体力阈值200`。将“开启”改为“关闭”可取消 |

<details><summary>sr每日 - 命令: srmr</summary><p>
<img src="https://s2.loli.net/2023/04/30/DYgCOkMy8Xe4mwc.png"/> 
</p></details>

<details><summary>sr每月统计 - 命令: srzj</summary><p>
<img src="https://s2.loli.net/2023/05/06/wuOfKsc7qWvCzVJ.png"/> 
</p></details>

<details><summary>sr个人信息 - 命令: sruid</summary><p>
<img src="https://s2.loli.net/2023/05/03/wurJpXvQKPa2AS7.png"/> 
</p></details>

<details><summary>查询面板 - 命令: sr强制刷新 & sr查询希儿</summary><p>
<img src="https://s2.loli.net/2023/11/01/wUIFYaLx4qbREXZ.jpg"/> 
</p></details>

<details><summary>查询深渊 - 命令: sr查询深渊 & sr深渊</summary><p>
<img src="https://s2.loli.net/2023/05/19/54OPsvHibgeu9YB.jpg"/> 
</p></details>

<details><summary>查询模拟宇宙 - 命令: sr查询模拟宇宙</summary><p>
<img src="https://s2.loli.net/2023/06/08/eCnmu74rWKPf9Fp.png"/> 
</p></details>

<details><summary>查询练度 - 命令: sr练度统计</summary><p>
<img src="https://s2.loli.net/2023/11/01/vK539aQ7UyelqDn.png"/> 
</p></details>

以及自动签到 & 体力推送 & WIKI & 攻略图等..

## 丨其他

+ 本项目仅供学习使用，请勿用于商业用途
+ [GPL-3.0 License](https://github.com/qwerdvd/StarRailUID/blob/master/LICENSE)
