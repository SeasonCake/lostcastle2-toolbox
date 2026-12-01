# 失落城堡 2 工具箱

[English](README.md)

一个面向 Windows 的《失落城堡 2》非官方开源辅助工具箱。

当前仓库包含：

- **可折叠分组侧栏与工作台**：明亮暖白工作室视觉、单倍 DPI 排版与统一主题子窗，MOD 中心直达首屏；
- **BepInEx 6.0.0-be.791 体检与一键自愈（`RuntimeDoctor`）**：检测旧版/混装核心、损坏 `unity-libs`、过期 `interop`、残留目录与重复插件 GUID，事务级备份、回读校验与一键回滚；
- **5 项 MIT 自研内置模块（`LC2ToolboxFeatures 2.0.0`）**：小怪/首领头顶血条（默认开启）、帧率解锁与画质优化、召唤物血量监视、视距缩放 100%–300%、沉浸式电影模式；
- **三层 MOD 中心与 12/1 精选 MOD 库**：区分内置模块、精选 MOD 库（带兼容性标记、热键冲突徽章、Core+Addon 套件依赖与统一 `社区未署名` 兜底）与自有 MOD 导入；
- **队伍状态与营地配装助手**：展示队友当前装备（武器/防具）、血蓝/护盾条、背包与刻印，配装助手支持可搜索的灵魂石/附魔列表与配装方案预设（手动确认且限定营地）；
- **只读战斗桥接与版本化 v2 事件聚合（`LC2CombatBridge 2.0.0`）**：紧凑战斗 HUD（支持锁定穿透与位置记忆）、多人实时估算与官方结算校正、训练场手动重置；
- **可自定义按键悬浮窗与前台限定宏**：支持键盘/手柄布局、纯净模式、精确修饰键匹配与全局紧急停止。

v2 事件层继续保持“游戏观察、数据聚合、UI 展示”分离；主窗口与战斗 HUD 共享同一份战斗快照，避免重复计算和双份状态机。

## 下载

当前稳定版：[v2.0.0](https://github.com/SeasonCake/lostcastle2-toolbox/releases/tag/v2.0.0)（此前版本：[v1.9.1](https://github.com/SeasonCake/lostcastle2-toolbox/releases/tag/v1.9.1)）。完整变化、文件校验与已知边界见[2.0.0 发布说明](docs/LC2_2.0.0_RELEASE_NOTES.zh-CN.md)。

2.0.0 带来全新可折叠侧栏布局、官方 `BepInEx 6.0.0-be.791` + `UnityDoorstop 4.6.0` 一键体检自愈、5 项自研内置模块（头顶血条默认开启）、12/1 精选 MOD 库升级、队友武器/防具与配装方案预设，以及多人战斗同步与宏修饰键等核心修复。

### 双轨发行说明

- **GitHub `public-core`（Windows x64，约 59 MB）**：包含工具箱本体、官方 `BepInEx 6.0.0-be.791` 原始 ZIP、MIT 自有双组件（`LC2CombatBridge 2.0.0`、`LC2ToolboxFeatures 2.0.0`）、7-Zip 与公开 MOD 目录元数据；**不包含**灵魂石修改器、金币编辑器或社区 MOD 二进制载荷，用户可自行提供原包并由工具箱按大小和 SHA-256 严格校验。首次游戏启动会由官方 BepInEx 在本地下载/生成对应 Unity 兼容文件。
- **群分享轻装主包 + 可选扩展包**：维护者单独分发的中文群包从 2.0.0 起默认拆出 72 MB 灵魂石修改器，主群包瘦身至约 **70 MB** 且保留全部精选社区 MOD 与离线运行环境；需要修改器时另行下载可选扩展包并解压到工具箱目录即可。两者与 GitHub `public-core` 并非同一份文件，字节并不相同。

## 当前进度

| 模块 | 状态 |
| --- | --- |
| 界面与工作台 | 2.0.0 重构为可折叠侧栏 + 暖白工作室主题，统一全部弹窗与 DPI 排版 |
| 运行环境体检与自愈 | `RuntimeDoctor` + 官方 `BepInEx 6.0.0-be.791` / `UnityDoorstop 4.6.0`，支持事务级备份、回读校验与一键回滚 |
| 内置自研模块 | `LC2ToolboxFeatures 2.0.0`（MIT）：头顶血条（默认开）+ 帧率画质、召唤物血量、视距缩放、电影模式（默认关） |
| MOD 中心与精选库 | 三层结构，适配 `2026-12-01` 游戏构建，带兼容性分级、热键冲突提示、Core+Addon 依赖与 `社区未署名` 兜底 |
| 队伍状态与配装助手 | 展示队友武器/防具/血蓝条/背包/刻印；配装支持搜索筛选与方案预设，修改需营地内手动确认 |
| 战斗统计与桥接 | `LC2CombatBridge 2.0.0`：修复多人进退房同步、受击快照与占比计算，HUD 支持锁定穿透与训练场重置；承伤/回复/法力细化口径与护盾 Hook 仍待后续实测 |
| 按键悬浮窗与前景宏 | 隐藏时不再抢占全局 `F8–F11`，修复修饰键重叠与扫描码发送问题，宏默认全部停用且带 `Ctrl + Shift + F12` 急停 |

游戏版本更新后，Hook 兼容性、interop 与数值口径仍需重新验证。

## 使用工具箱

- 启动 `keyview.py`，或运行构建后的 `失落城堡2工具箱.exe`（保留整个 `_internal` 目录；升级时可复制旧版 `config` 目录保留设置，不要覆盖 `_internal`）。
- 点击顶栏「启动游戏」优先从 Steam 自动定位 `LostCastle2.exe`，也可在设置页手动选择。
- 在 MOD 中心顶部可查看运行环境健康状态并一键初始化或修复；更新任何游戏 DLL 前请完全退出游戏。
- 按键悬浮窗快捷键：`F8` 显示/隐藏，`F9` 鼠标穿透，`F10` 设置，`F11` 纯净模式（悬浮窗隐藏时不截获游戏/MOD 热键）；宏紧急停止：`Ctrl + Shift + F12`。
- 左下角固定底栏提供 GitHub、[bilibili](https://space.bilibili.com/88048665) 与「支持我们」（悬停查看微信赞助码，点击打开本地赞助说明与收款码）。工具箱免费，欢迎自愿支持。

## 开发、测试与构建

战斗参数、游戏字段、公式与调试基线维护在 [`docs/LC2_RUNTIME_PARAMETER_DEBUG_INDEX.zh-CN.md`](docs/LC2_RUNTIME_PARAMETER_DEBUG_INDEX.zh-CN.md)。

环境要求：Windows、Python 3.13、`requirements-dev.txt`，以及构建 C# 插件所需的 `.NET 6 SDK` 与包含已生成 `BepInEx/interop/LC2.Core.dll` 的本地游戏目录。

> 注意：新克隆的仓库包含源码、构建契约与固定 7-Zip 组件，不含被 Git 排除的社区 MOD 载荷与本地运行时二进制。未准备本地二进制输入时，依赖本地载荷的用例会自动跳过或需运行聚焦测试。

```powershell
py -3 -m pip install -r requirements-dev.txt
py -3 -m unittest discover -s tests -p "test_*.py" -v
py -3 keyview.py --self-test
```

源码运行与界面演示检查：

```powershell
py -3 keyview.py
py -3 keyview.py --demo --show-page mods
py -3 keyview.py --demo-large-values --show-page combat --show-combat-hud --window-size 1000x720 --tk-scaling 1.5
```

构建安装包（建议使用 `-OutputRoot` 隔离新目录以保留旧包）：

```powershell
# 诊断候选包（含逐事件记录，仅供内测）
.\build.ps1 -BuildProfile Diagnostic -OutputRoot artifacts\release\v2.0.0-diag

# 群分享轻装主包 + 可选灵魂石修改器扩展包（默认 -SplitOptionalTrainer:$true）
.\build.ps1 -BuildProfile Distribution -OutputRoot artifacts\release\v2.0.0-community

# GitHub 公开包校验与构建（严格禁止任何第三方 MOD/修改器载荷）
.\build-public.ps1 -ValidateOnly
.\build-public.ps1 -OutputRoot artifacts\release\v2.0.0-public
```

SeasonCake 账号零切换发布检查（默认 `--dry-run`，绝不切换本机默认 GitHub 账号）：

```powershell
py -3 .\tools\publish_seasoncake_release.py --version 2.0.0 --step preflight --dry-run
```

## 数据与安全边界

- 按键悬浮窗只读取 Windows 按键状态，不向游戏注入代码；宏仅在 `LostCastle2.exe` 前台时发送显式配置输入。
- `LC2CombatBridge 2.0.0` 为只读战斗桥接，不采集昵称、平台账号或聊天；正式分享档不写入逐事件对局归档，只在内存中维护当前局统计。
- `LC2ToolboxFeatures 2.0.0` 的队伍状态与内置显示模块仅操作本地状态或可逆 Unity 渲染设置；营地配装写入须手动确认且限定营地。
- 第三方 MOD 与修改器不继承只读保证；工具箱严格按目录登记的大小和 SHA-256 校验，仅执行受管安装、卸载或显式启动，绝不静默删除修改过或未知文件。
- 仓库不提交游戏 DLL、生成的 interop、日志、截图、本机配置、第三方载荷或打包产物。

架构见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)，协作规则见 [`CONTRIBUTING.md`](CONTRIBUTING.md)，安全说明见 [`SECURITY.md`](SECURITY.md)。

## 许可与声明

本项目源码使用 [MIT License](LICENSE)。游戏代码、美术资源、名称、商标和第三方工具/MOD 不在本许可范围内；公开包第三方声明见 [`PUBLIC_CORE_THIRD_PARTY_NOTICES.md`](PUBLIC_CORE_THIRD_PARTY_NOTICES.md)。

本项目是非官方玩家项目，与 Hunter Studio、Another Indie 或游戏发行方无从属或背书关系。使用者需自行拥有合法游戏副本。
