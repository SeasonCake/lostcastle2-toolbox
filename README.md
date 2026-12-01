# Lost Castle 2 Toolbox

[简体中文](README.zh-CN.md)

An unofficial, open-source Windows toolbox for *Lost Castle 2*.

The repository currently contains:

- **Collapsible sidebar & warm-studio workbench UI**: Codex-style collapsible navigation groups with MOD Center surfaced at the top, single-DPI typography, and unified popups;
- **BepInEx `6.0.0-be.791` health check & one-click auto-repair (`RuntimeDoctor`)**: read-only diagnostics for mismatched cores, corrupted `unity-libs`, stale `interop`, mis-extracted `core/` traps, and duplicate plugin GUIDs, with transactional backup, post-write readback, and one-click rollback;
- **Five clean-room MIT built-in modules (`LC2ToolboxFeatures 2.0.0`)**: enemy/boss overhead HP bars (default on), frame-rate unlock & quality preset, summon HP overlay, camera zoom 100%–300%, and immersive cinema mode;
- **Three-tier MOD Center & curated 12/1 MOD library**: built-in modules, curated/searchable community catalog (with compatibility badges, hotkey conflict warnings, Core+Addon dependency grouping, and unified `社区未署名` missing-author fallback), and user MOD import;
- **Team status & camp loadout assistant**: teammates' equipped weapon/armor, visual HP/MP/shield bars, inventory, and inscriptions; searchable Gem/Enchantment pickers and Loadout Presets (manual confirmation in camp only);
- **Read-only combat bridge & versioned v2 aggregator (`LC2CombatBridge 2.0.0`)**: floating combat HUD with click-through lock and position persistence, multiplayer join/leave sync fixes, official settlement correction, and Training Room reset;
- **Customizable key/gamepad overlay & foreground-only macros**: exact modifier matching, hardware scan codes, and global `Ctrl + Shift + F12` emergency stop.

The v2 event contract keeps game observation, aggregation, and presentation separate. The main window and combat HUD read the same combat snapshot.

## Download

Current stable release: [v2.0.0](https://github.com/SeasonCake/lostcastle2-toolbox/releases/tag/v2.0.0) (previous: [v1.9.1](https://github.com/SeasonCake/lostcastle2-toolbox/releases/tag/v1.9.1)). See the [v2.0.0 release notes](docs/LC2_2.0.0_RELEASE_NOTES.zh-CN.md) for full changes, checksums, and verification boundaries.

### Dual-Track Slim Distribution

- **GitHub `public-core` (Windows x64, ~59 MB)**: ships the toolbox, the untouched official `BepInEx 6.0.0-be.791` ZIP (`UnityDoorstop 4.6.0`), project-owned MIT `LC2CombatBridge 2.0.0` and `LC2ToolboxFeatures 2.0.0`, pinned 7-Zip `25.01`, and public catalog metadata. It **excludes** the Soul Stone Trainer, Gold Editor, and all community MOD binary/resource payloads; users can supply independently obtained originals for fail-closed size and SHA-256 verification. Official BepInEx retrieves/generates Unity compatibility files locally on first launch.
- **Slim Community Bundle + Optional Trainer Companion**: the separately distributed Chinese group package defaults to `-SplitOptionalTrainer` (~70 MB main ZIP with the full curated community MODs and offline runtime, plus a separate ~72 MB optional Soul Stone Trainer companion ZIP). It is not byte-identical to the GitHub `public-core` asset.

## Project Status

| Area | Status |
| --- | --- |
| Main UI & Popups | Redesigned in 2.0.0 with collapsible sidebar, unified warm-studio theme, and single-DPI scaling |
| Runtime Health & Auto-Repair | `RuntimeDoctor` + official `BepInEx 6.0.0-be.791` / `UnityDoorstop 4.6.0` with transactional backup and rollback |
| Built-in Modules | `LC2ToolboxFeatures 2.0.0` (MIT): Enemy/Boss HP bars (default on) + Frame Boost, Summon HP, Camera Zoom, Cinema Mode (default off) |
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
.\build.ps1 -BuildProfile Diagnostic -OutputRoot artifacts\release\v2.0.0-diag

# Slim community bundle + optional trainer companion ZIP (-SplitOptionalTrainer defaults to $true)
.\build.ps1 -BuildProfile Distribution -OutputRoot artifacts\release\v2.0.0-community

# GitHub public-core preflight & build (strictly payload-free)
.\build-public.ps1 -ValidateOnly
.\build-public.ps1 -OutputRoot artifacts\release\v2.0.0-public
```

Dry-run SeasonCake release preflight (never switches the default local GitHub CLI account):

```powershell
py -3 .\tools\publish_seasoncake_release.py --version 2.0.0 --step preflight --dry-run
```

## Safety and Scope

- The key overlay reads Windows key state without injecting into the game. Macros send user-configured input only while `LostCastle2.exe` is foreground and stop on focus loss or `Ctrl + Shift + F12`.
- `LC2CombatBridge 2.0.0` is read-only and never records player names, platform accounts, or chat. Distribution builds keep only in-memory match totals.
- `LC2ToolboxFeatures 2.0.0` keeps snapshots local; confirmed camp loadout changes modify only the local character in camp, and frame/display tweaks restore original settings when turned off.
- Third-party tools and community MODs do not inherit the read-only guarantee; the toolbox validates exact sizes and SHA-256 hashes and preserves modified or unknown files on upgrade/uninstall.
- Game binaries, generated interop, logs, screenshots, local config, third-party payloads, and packaged outputs are excluded from Git.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`CONTRIBUTING.md`](CONTRIBUTING.md), and [`SECURITY.md`](SECURITY.md).

## License and Disclaimer

Project source code is licensed under the [MIT License](LICENSE). Game code, assets, names, trademarks, and third-party tools/MODs are not covered by this license; see [`PUBLIC_CORE_THIRD_PARTY_NOTICES.md`](PUBLIC_CORE_THIRD_PARTY_NOTICES.md) for public-core component notices.

This is an unofficial fan project and is not affiliated with or endorsed by Hunter Studio, Another Indie, or the game's publishers. Users must provide their own legitimate game installation.
