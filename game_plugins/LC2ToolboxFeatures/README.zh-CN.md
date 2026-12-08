# 队伍状态、营地配装助手与 5 项内置增强模块

本项目自有清洁室实现，版本 2.0.1，作者加菲_barista，沿用仓库 MIT 许可证。所有内置模块均基于游戏公开的 Unity/IL2CPP 运行时接口独立实现，不复制任何第三方模组代码，且零战斗 Harmony Hook。

安装路径为 `BepInEx/plugins/LC2ToolboxFeatures/LC2ToolboxFeatures.dll`，GUID `cn.zidus.lc2.toolbox.features`。由 BepInEx 6 IL2CPP 加载：
- **队伍状态与营地配装助手（含原生灵魂石工坊）**：队伍状态默认关闭；配装助手默认可查看，修改必须由用户手动确认并限定营地。v2.0.1 新增纯主线程、零外部注入、零硬编码偏移的原生「灵魂石工坊」（动态读取 `InscriptionMgr._gemSkillSheetData.gemSkillDataSheet` 词条目录、导出最高 10,000 颗持有灵魂石及完整主/副词条等级/稀有度/收藏/装备状态、支持分帧批量 `create_gem` 1–10 颗、带服务端已装备/已收藏强制保护的 `delete_gems` 与 `set_gem_favorite`）。v2.0.0 修复了装备/刻印/灵魂石/槽位去重、静态目录按结构签名或 15 秒周期缓存（实时队伍状态保持 1Hz）、预编译正则、唯一临时文件原子替换及 `request.json` 30 秒有效期。
- **5 项内置体验模块**（通过 `BepInEx/config/LC2Toolbox/settings.json` schema v2 热重载，向后兼容 v1，且每项严格独立异常隔离）：
  1. `enemy_hp_bars`（**默认开启**）：只读 IMGUI 小怪与首领头顶血条与数值（`CreatureRuntimeData` + `Camera.main.WorldToScreenPoint`），支持尺寸/配色/偏移与首领开关，释放 `F8`。
  2. `frame_boost`（默认关闭）：纯 Unity 帧率上限、关闭垂直同步、URP 清晰度档位（`original` / `balanced` / `performance`）与可选右上角 FPS/帧耗时浮标；关闭或卸载时完整还原原始画质与帧率设置。
  3. `summon_hp_overlay`（默认关闭）：基于 `EntityMgr` 生命周期字典缓存的召唤物血量浮窗（无逐帧 `FindObjectsOfType` 全场扫描），检测到 `海克斯锻体`（`local.lc2.gacha.npctest`）时自动让位。
  4. `camera_zoom`（默认关闭）：`Alt + 滚轮` 调整 100%–300% 视距、`Alt + L` 重置，NPC 对话/特写/暂停界面期间自动让位还原。
  5. `cinema_mode`（默认关闭）：21:9 电影黑边与可选隐藏战斗 HUD（暂停/菜单/对话时自动恢复），快捷键可配置并默认 `Alt+M`（避开 `Alt+Q` 冲突）。

本机状态目录位于 `BepInEx/config/LC2Toolbox/`：`settings.json`、原子覆盖刷新的 `snapshot.json`、`request.json`、`result.json` 与 `catalog-state.json`。没有联网上传或对局历史库。

使用本地 .NET SDK 编译；`GameDir` 指向当前已生成 12/1 `BepInEx/interop` 的游戏目录：

```powershell
dotnet build game_plugins/LC2ToolboxFeatures/LC2ToolboxFeatures.csproj -c Release "-p:GameDir=C:/path/to/Lost Castle 2"
```
