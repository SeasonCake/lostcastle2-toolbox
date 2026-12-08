# Lost Castle 2 Toolbox

[简体中文](README.zh-CN.md)

An unofficial, open-source Windows toolbox for *Lost Castle 2*.

The repository currently contains:

- **Collapsible sidebar & warm-studio workbench UI**: collapsible navigation groups with MOD Center surfaced at the top, single-DPI typography, and unified popups;
- **BepInEx `6.0.0-be.791` health check & one-click auto-repair (`RuntimeDoctor`)**: read-only diagnostics for mismatched cores, corrupted `unity-libs`, stale `interop`, mis-extracted `core/` traps, and duplicate plugin GUIDs, with transactional backup, post-write readback, and one-click rollback;
- **Five clean-room MIT built-in modules & Native Soul Stone Workshop (`LC2ToolboxFeatures 2.0.1`)**: enemy/boss overhead HP bars (default on), frame-rate unlock & quality preset, summon HP overlay, camera zoom 100%–300%, immersive cinema mode, plus a camp-only main-thread **Soul Stone Workshop** (`灵魂石工坊`, dynamic skill sheet, main+sub gem generator, batch 1–10, favorites, protected bag cleanup, automatic timestamped save backups);
- **Three-tier MOD Center & curated 12/1 MOD library**: built-in modules, curated/searchable community catalog (with compatibility badges, hotkey conflict warnings, Core+Addon dependency grouping, and unified `社区未署名` missing-author fallback), and user MOD import;
- **Team status & camp loadout assistant**: teammates' equipped weapon/armor, visual HP/MP/shield bars, inventory, and inscriptions; searchable Gem/Enchantment pickers and Loadout Presets (manual confirmation in camp only);
- **Read-only combat bridge & versioned v2 aggregator (`LC2CombatBridge 2.0.0`)**: floating combat HUD with click-through lock and position persistence, multiplayer join/leave sync fixes, official settlement correction, and Training Room reset;
- **Customizable key/gamepad overlay & foreground-only macros**: exact modifier matching, hardware scan codes, and global `Ctrl + Shift + F12` emergency stop.

The v2 event contract keeps game observation, aggregation, and presentation separate. The main window and combat HUD read the same combat snapshot.

## Download

Current stable release: [v2.0.1](https://github.com/SeasonCake/lostcastle2-toolbox/releases/tag/v2.0.1) (previous: [v2.0.0](https://github.com/SeasonCake/lostcastle2-toolbox/releases/tag/v2.0.0)). See the [v2.0.1 release notes](docs/LC2_2.0.1_RELEASE_NOTES.zh-CN.md) for hotfix details, checksums, and verification boundaries.

### Dual-Track Distribution

- **GitHub `public-core` (Windows x64, ~59 MB)**: ships the toolbox, the untouched official `BepInEx 6.0.0-be.791` ZIP (`UnityDoorstop 4.6.0`), project-owned MIT `LC2CombatBridge 2.0.0` and `LC2ToolboxFeatures 2.0.1` (**including the built-in MIT Soul Stone Workshop**), pinned 7-Zip `25.01`, and public catalog metadata. It **excludes** the retired third-party Soul Stone Trainer EXE, Gold Editor, and all community MOD binary/resource payloads; users can supply independently obtained originals for fail-closed size and SHA-256 verification. Official BepInEx retrieves/generates Unity compatibility files locally on first launch.
- **Single All-in-One Community Bundle (~76 MiB / ~79 MB)**: starting in `v2.0.1`, the crashing 72 MB legacy third-party Frida trainer EXE is retired and replaced by our native MIT Soul Stone Workshop in `LC2ToolboxFeatures 2.0.1` — resulting in one clean all-in-one Chinese group ZIP containing the full curated community MODs and offline runtime with no separate companion pack needed. It is not byte-identical to the GitHub `public-core` asset.

## Project Status

| Area | Status |
| --- | --- |
| Main UI & Popups | Redesigned in 2.0.0 with collapsible sidebar, unified warm-studio theme, and single-DPI scaling |
| Runtime Health & Auto-Repair | `RuntimeDoctor` + official `BepInEx 6.0.0-be.791` / `UnityDoorstop 4.6.0` with transactional backup and rollback |
| Built-in Modules & Workshop | `LC2ToolboxFeatures 2.0.1` (MIT): Enemy/Boss HP bars (default on) + Frame Boost, Summon HP, Camera Zoom, Cinema Mode (default off) + native Soul Stone Workshop (auto save backup, zero Frida) |
| Curated MOD Center | Three-tier view updated for the `2026-12-01` game build with compat badges, hotkey conflict detection, Core+Addon grouping, and `社区未署名` fallback |
| Team & Loadout | Teammates' weapon/armor + bars on Team page & Mini HUD; searchable Gem/Enchantment pickers + Loadout Presets |
| Combat Bridge & HUD | `LC2CombatBridge 2.0.0`: fixed mid-run join/leave sync, hit snapshot loss, and share math; HUD click-through lock & Training Room reset. Taken/heal/mana edge-case refinements and shield hooks remain deferred |
| Key Overlay & Macros | No hidden-state `F8–F11` capture, exact macro modifier matching, scan codes + extended key flags, disabled by default |

Research and hook compatibility remain scoped to the tested game build and must be revalidated after future game patches.

## Development & Building

Requirements: Windows, Python 3.13, `requirements-dev.txt`, and (for building C# game plugins) `.NET 6 SDK` plus a local *Lost Castle 2* installation with generated `BepInEx/interop/LC2.Core.dll`.

A fresh clone contains source, contracts, and pinned 7-Zip components, but intentionally excludes Git-ignored community MOD payloads and runtime binaries.

```powershell
py -3 -m pip install -r requirements-dev.txt
py -3 -m unittest discover -s tests -p "test_*.py" -v
py -3 keyview.py --self-test
```

Run from source or inspect pages in demo mode:

```powershell
py -3 keyview.py
py -3 keyview.py --demo --show-page mods
py -3 keyview.py --demo-large-values --show-page combat --show-combat-hud --window-size 1000x720 --tk-scaling 1.5
```

Build Windows packages (pass `-OutputRoot` with a new in-repo directory to preserve previous outputs):

```powershell
# Diagnostic candidate (maintenance/testing only)
.\build.ps1 -BuildProfile Diagnostic -OutputRoot artifacts\release\v2.0.1-diag

# All-in-one community bundle (~76 MiB; retired 72 MB legacy trainer is no longer bundled)
.\build.ps1 -BuildProfile Distribution -OutputRoot artifacts\release\v2.0.1-community

# GitHub public-core preflight & build (strictly payload-free)
.\build-public.ps1 -ValidateOnly
.\build-public.ps1 -OutputRoot artifacts\release\v2.0.1-public
```

Dry-run SeasonCake release preflight (never switches the default local GitHub CLI account):

```powershell
py -3 .\tools\publish_seasoncake_release.py --version 2.0.1 --step preflight --dry-run
```

## Safety and Scope

- The key overlay reads Windows key state without injecting into the game. Macros send user-configured input only while `LostCastle2.exe` is foreground and stop on focus loss or `Ctrl + Shift + F12`.
- `LC2CombatBridge 2.0.0` is read-only and never records player names, platform accounts, or chat. Distribution builds keep only in-memory match totals.
- `LC2ToolboxFeatures 2.0.1` keeps snapshots local; confirmed camp loadout and Soul Stone Workshop writes run on Unity's main thread in camp only, backed by automatic timestamped save backups before the first workshop mutation of each session, and frame/display tweaks restore original settings when turned off.
- Third-party tools and community MODs do not inherit the read-only guarantee; the toolbox validates exact sizes and SHA-256 hashes and preserves modified or unknown files on upgrade/uninstall.
- Game binaries, generated interop, logs, screenshots, local config, third-party payloads, and packaged outputs are excluded from Git.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`CONTRIBUTING.md`](CONTRIBUTING.md), and [`SECURITY.md`](SECURITY.md).

## License and Disclaimer

Project source code is licensed under the [MIT License](LICENSE). Game code, assets, names, trademarks, and third-party tools/MODs are not covered by this license; see [`PUBLIC_CORE_THIRD_PARTY_NOTICES.md`](PUBLIC_CORE_THIRD_PARTY_NOTICES.md) for public-core component notices.

This is an unofficial fan project and is not affiliated with or endorsed by Hunter Studio, Another Indie, or the game's publishers. Users must provide their own legitimate game installation.
