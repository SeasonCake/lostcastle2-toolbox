# public-core third-party notices

This notice applies to the publicly distributable `public-core` asset. Third-party tools and MODs listed in the UI are not covered by the repository's MIT License.

## Explicit public-core exclusions

The public-core asset does **not** contain the Soul Stone Trainer, Gold Editor, or any of the curated community MOD DLL/resource payloads. Their catalog metadata remains available so a user who obtained an original package independently can select an exact matching file or extracted directory; size and SHA-256 validation still fail closed. Catalog presence, author attribution, a community upload, or local testing does not assert redistribution permission.

The diagnostic maintainer test package and the maintainer-selected Chinese community distribution bundle (which starting in `v2.0.1` also retires the old third-party Soul Stone Trainer executable in favor of the built-in MIT Soul Stone Workshop in `LC2ToolboxFeatures 2.0.1`) are separate from `public-core` and must not be uploaded as the GitHub `public-core` asset.

## 7-Zip command-line components

- 7-Zip Copyright (C) 1999-2025 Igor Pavlov.
- Included files: `7z.exe` (575,488 bytes, SHA-256 `4CD7D776C686427226A151789D2D61F0B2ED2C392148CC4E69C0238362FAFECF`) and `7z.dll` (1,906,176 bytes, SHA-256 `5BD20FB38499D95C39594F41D4781B6181B3304B7F1F4D06B0182F514E7EAA74`).
- The complete upstream `License.txt` is included beside those files and governs their redistribution, including its LGPL, BSD and unRAR terms.
- Upstream source release: <https://github.com/ip7z/7zip/releases/tag/25.01>.

The toolbox uses these components only to inspect user-selected ZIP, 7Z and RAR packages.

## Official BepInEx Unity IL2CPP runtime

- Official artifact: `BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.791+b782da4.zip`.
- Official download: <https://builds.bepinex.dev/projects/bepinex_be/791/BepInEx-Unity.IL2CPP-win-x64-6.0.0-be.791%2Bb782da4.zip>.
- Identity: 34,336,890 bytes (228 members, 75,668,296 bytes uncompressed); SHA-256 `BB1C510909B69522733791F3A0817A487379A52DA6468A492F1C9C19B3EC6F9A`.
- Corresponding BepInEx source: <https://github.com/BepInEx/BepInEx/tree/b782da4ac54e1072d2857f4a2f77c80c3ef08005>.
- BepInEx is LGPL-2.1. The complete license is included as `运行环境/public-core/BepInEx-LICENSE.txt`.
- Upstream components bundled in official build `#791`:
  - **UnityDoorstop 4.6.0** (LGPL-2.1; source and exact license included/linked under `运行环境/public-core`).
  - **Dobby 1.0.5** (Apache-2.0; source and exact license included/linked under `运行环境/public-core`).
  - **BepInEx .NET runtime 6.0.7** (MIT; `LICENSE.TXT`, `PATENTS.TXT`, and `THIRD-PARTY-NOTICES.TXT` from source revision `e10df43` included under `运行环境/public-core`; release: <https://github.com/BepInEx/dotnet-runtime/releases/tag/6.0.7>).

The `public-core` bundle uses the untouched official BepInEx `6.0.0-be.791` ZIP bytes and excludes pre-generated Unity base libraries, generated interop, caches, and third-party plugins. BepInEx downloads/generates compatible Unity base libraries and interop locally on first game launch; those local products are not part of the public asset.

## LC2 Combat Bridge 2.0.0

LC2 Combat Bridge 2.0.0 is part of this repository and is distributed under the repository MIT License. It is packaged separately from BepInEx and installed only into its dedicated plugin directory (`BepInEx/plugins/LC2CombatBridge/`).

## LC2 Toolbox Features 2.0.1

LC2ToolboxFeatures 2.0.1 is independently implemented in this repository under its MIT License (attributed to `加菲_barista`). It provides:

- local team status/equipment/backpack snapshots and manually requested camp loadout changes;
- a clean-room native **Soul Stone Workshop** (`灵魂石工坊`): dynamically reads the live game's soul stone skill sheet on Unity's main thread (zero Frida injection, zero raw memory offsets) for camp-only custom gem generation (main + optional sub skill, level clamping, 1–10 frame-paced batch), favorite toggles, and protected bag cleanup (refusing equipped/favorited gems), paired with automatic timestamped save backups;
- five clean-room built-in modules controlled via `BepInEx/config/LC2Toolbox/settings.json`:
  1. overhead enemy/boss HP bars (default on, read-only overlay),
  2. frame-rate unlock & quality preset (default off, restores original Unity settings when disabled),
  3. summon HP overlay (default off, auto-yields when `海克斯锻体` is loaded),
  4. camera zoom 100%–300% (default off),
  5. immersive cinema mode (default off, configurable hotkey).

Community mods informed product direction; their binaries/implementations are not bundled as `LC2ToolboxFeatures`. Curated community entries such as `LC 增强计划` and `海克斯锻体` remain distinct third-party catalog entries with their original attribution and are not bundled in `public-core`.
