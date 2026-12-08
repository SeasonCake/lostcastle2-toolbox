# Third-party notices

Third-party tools listed by Lost Castle 2 Toolbox are not covered by this repository's MIT License.

## 灵魂石修改器 1.2

- Author attribution: **恨你不见**.
- Attribution evidence: the supplied executable's embedded window title says `bilibili：恨你不见`; the project maintainer independently identified the same community nickname.
- Registered file: `LostCastle2SoulStoneTrainer v1.2.exe`, 72,428,059 bytes, SHA-256 `025FB6CD01E79F9F2D8018BA9BF4FF592DE43EF2A7EDFD2E7A22F3C1842DF645`.
- Version evidence: the filename and outer window title say `1.2`, while the embedded core identifies itself as `v5.0`; the fixed SHA-256 above is the authoritative file identity.
- Observed form: unsigned PyInstaller executable using Frida IL2CPP injection, with features that can change game memory, resources, and achievements.
- Embedded notice: free sharing; resale, commercial use, and repackaging for sale are prohibited.
- Redistribution status: the maintainer confirmed the author approved inclusion in the free public package on 2026-08-27. Attribution remains required; resale and commercial use remain prohibited.

The packaged binary is pinned to the exact size and SHA-256 above. The toolbox configures a local copy and requires explicit confirmation before launch.

## 金币编辑器 1.0

- Author attribution: **刺心**.
- Attribution evidence: the plugin's embedded window title and load log identify `v1.0 by 刺心`.
- Registered DLL: `LC2GoldFree.dll`, 9,216 bytes, SHA-256 `BB6FF96AA4AF9BB3521ED93C3A5582E48D5D9CB8C7BAAF5291FA4C3E57647B56`.
- Registered original archive: `F5金币编辑器.7z`, 4,136 bytes, SHA-256 `7DFB39A521C1135584D9D88FC6138CFA0F8AF017F952924C141F189EDA7A294B`.
- Observed form: unsigned BepInEx IL2CPP plugin that reads, changes, and saves in-game gold.
- Packaging status: the maintainer selected the exact registered DLL for inclusion in the local toolbox package on 2026-08-28. This does not claim separate public redistribution permission.

The toolbox verifies the bundled DLL, installs it into a dedicated BepInEx plugin directory, and removes only that catalog-owned file during uninstall. The source archive remains outside the package.

## Curated community MOD bundle

- The published v1.7.1 bundle remains frozen at 59 community MOD entries and 60 payload files. The current v1.7.4 release catalog has 60 entries and 61 payload files: it adds Lightning and Thunder Enhancement 1.0.1 by 脆毛肚; updates LC2 Enhancement Plan to 5.0.0 by 茶橘柚、空容、刺心、木亦, Monster Treasure to 11.7 by 懒虫桑, Reaper Summon to 2.6 and Thunder Hammer: Angry Thunder Spirit to 1.5.1 by 兔子王お, and Bobo Staff to 1.9.6 by 啊 这. The other six DLLs selected from Summon Master 2.6 are byte-identical to the 2.5 payloads and only migrate provenance. The older Reinforcement Transmitter: Lost Swordsman Shadow remains a separate entry because its plugin GUID is distinct. Superseded MonsterPlus and Summon Master 2.4/2.5 inputs are not duplicated. Max Players 1.3.0 by 梦羽 remains the exact 15,872-byte `LostCastle2MaxPlayers16.dll`; duplicated runtime and generated files remain excluded.
- Exact payload paths, sizes, SHA-256 values, displayed authors, versions, purposes, and usage guidance are recorded in `assets/community_mod_catalog.json`; source-package selection and attribution evidence are maintained in `assets/community_mod_sources.json`.
- Strong embedded or source-level author evidence takes priority. Where that is absent, maintainer-supplied QQ evidence may provide a confirmed or provisional attribution; otherwise the entry displays `社区未署名`. Monster Treasure embeds `作者 懒虫桑`; the Bobo Staff author is displayed as the maintainer-confirmed QQ nickname `啊 这`; Nightfall Bow Boost has no embedded author and therefore displays QQ uploader 兔子王お provisionally. The new `LC2.ReinforceHideyoshi` payload identifies its behavior as summoning a Lost Swordsman Shadow from the Reinforcement Transmitter, despite conflicting source-package text, and its usage guidance warns that it observes the same item as the existing Thunder Spirit entry. Older duplicates, unfinished or half-finished sources, and superseded sources explicitly marked as having a bug are excluded. Any expressly selected test MOD remains labelled as such and is not enabled automatically.
- These MODs are not covered by this repository's MIT License. On 2026-09-02, the project maintainer authorized the current registered community payload set for inclusion and community distribution in the free public toolbox after coordinating with group management, which includes authors of part of the set. Per-entry provenance, author evidence and payload hashes remain recorded in the catalog.

The toolbox installs every entry into an independent BepInEx plugin directory, verifies all registered payload files, prevents simultaneous installation of overlapping registered providers, and removes only registered files during uninstall. The published v1.7.4–1.7.6 catalog remains frozen at 60 entries and 61 functional payload files totaling 3,665,869 bytes. The 1.7.7–1.7.8 community catalog contains 62 entries and 64 files totaling 3,850,189 bytes: it adds Inventory Source Panel 1.0.17 by 懒虫桑 and Niya Summon by 兔子王お, updates the former Lightning Enhancement to Lightning Build Enhancement 2.2.0 with its separate panel DLL by 脆毛肚, and updates the Lost Swordsman summon and local player/summon color components from Summon Master 3.0 by 兔子王お. Generated `.cfg`, caches, interop, Doorstop, source-package contact details, and duplicate BepInEx core files remain excluded.

For the maintainer-selected 1.7.9 group package of 2026-09-13, the catalog contains 70 entries and 76 functional files totaling 4,563,917 bytes. Eight selected entries add Fire Dragon Enhancement, Tornado Greatsword, Fire Dragon Synthesis **test v1.1**, Dual Blades Overhaul, Icebound Wand Tuner, Unified Tools, Master Craftsman Cannon, and Weapon Picker; Loot Weight Patch updates to 2.7.0. The expressly excluded unfinished Fire Dragon v2.1 and duplicate/older Last Glory payloads are absent. Unified Tools is mutually exclusive with the three overlapping standalone modules. Weapon Picker retains its original v1.2.7 filename but displays embedded plugin version 1.2.6; its embedded authors are 水生凛凛 and modifier ddd. Entries supported only by upload evidence explicitly label the uploader. Group inclusion does not change the payload-free GitHub distribution boundary or establish gameplay/multiplayer compatibility.

The maintainer-selected 1.8.0 group update of 2026-09-15 contains 72 community entries and 78 functional files totaling 4,585,933 bytes. Loot Weight Patch updates from 2.7.0 to 2.8.0. Two entries add Dark Matter Black Hole and Goblin Cannon Dark Matter skill replacement. The two supplied Black Hole filenames contain identical bytes and the same plugin GUID, so only one payload is bundled; the alternate filename remains a provider alias. Both new entries identify 兔子王お as the uploader, without asserting independent original-author verification. Gameplay and multiplayer effects remain unverified by the toolbox maintainer.

The maintainer-selected 1.9.0 update of 2026-10-11 contains 84 community entries and 90 functional files totaling 5,162,445 bytes, with 12 additions and 8 upgrades from 1.8.0. Lightning Enhancement 2.7.2 combines two effect DLLs and retains all registered historical identities; Fire Dragon 2.1.0 and Dual Blades 1.1.0 retain their paired core/panel files. Unified Tools displays source-package version 1.2 while its DLL embeds 1.0.0. Duplicate Gold Rescue payloads are deduplicated. Four password-protected weapon/character families are excluded by the maintainer's decision. Ice System Enhancement and Icebound Wand Tuner register an overlapping effect provider and are mutually exclusive. Exact per-entry authors, upload-only evidence, versions and hashes remain in the source and catalog files. New gameplay and all multiplayer combinations are not implied by static inclusion checks.

The separately implemented team status and loadout component, LC2ToolboxFeatures 1.9.0, is project-owned MIT source by 加菲_barista. It does not redistribute the community team module's anti-cheat or broadcast implementation. LC Enhancement Plan remains the attributed third-party work of 茶橘柚、空容、刺心、木亦, managed through its own main entry.

For the 2.0.0 update (2026-12-01), the slim group distribution split `LostCastle2SoulStoneTrainer v1.2.exe` (72,428,059 bytes, author 恨你不见) into a separate optional companion ZIP while retaining the full curated community MOD library in the main group bundle (`123` community entries and `129` functional payload files totaling `19,915,725` bytes: `22 verified_1201`, `97 static_ok`, `4 outdated_1201`). Starting in 2.0.1 (2026-12-08), the old third-party `LostCastle2SoulStoneTrainer v1.2.exe` is retired and no longer bundled or shipped as a companion pack because its embedded Frida script causes `LostCastle2.exe` crashes on gem generation (its historical catalog metadata remains recorded solely so users with older managed copies can safely inspect and remove them); it is replaced by the project-owned clean-room MIT **Soul Stone Workshop** (`灵魂石工坊`) built into `LC2ToolboxFeatures 2.0.1` (`加菲_barista`), available in both the single all-in-one group bundle and GitHub `public-core`. Entries without verifiable author evidence uniformly display `社区未署名`. Compatibility against the 2026-12-01 game build is tracked per entry (`verified_1201`, `static_ok`, `needs_1201_live_test`, or `outdated_1201`), and incompatible legacy items, encrypted archives, copyrighted 175 MB art packs, and external memory/DLL injectors remain excluded. Project-owned `LC2ToolboxFeatures 2.0.1` (MIT, 加菲_barista) also includes five clean-room built-in modules (enemy/boss overhead HP bars, frame boost, summon HP overlay, camera zoom, and cinema mode); third-party suites such as `LC 增强计划` and `海克斯锻体` remain distinct attributed community entries.

## 7-Zip command-line components

- 7-Zip Copyright (C) 1999-2025 Igor Pavlov.
- Bundled files: `7z.exe` (575,488 bytes, SHA-256 `4CD7D776C686427226A151789D2D61F0B2ED2C392148CC4E69C0238362FAFECF`) and `7z.dll` (1,906,176 bytes, SHA-256 `5BD20FB38499D95C39594F41D4781B6181B3304B7F1F4D06B0182F514E7EAA74`).
- The complete upstream `License.txt` is included beside those files in the package and governs their use and redistribution.

The toolbox uses these components only to list and read user-selected ZIP, 7Z, and RAR packages during static MOD identification.

## BepInEx 6 IL2CPP runtime

- Project: <https://github.com/BepInEx/BepInEx>.
- Bundled identity: `6.0.0-be.791+b782da4ac54e1072d2857f4a2f77c80c3ef08005` with UnityDoorstop 4.6.0. The current toolbox pairs it with LC2 Combat Bridge 2.0.0 (a read-only local bridge for current-match combat values and final settlement correction) and LC2ToolboxFeatures 2.0.1. Detailed version history, validation limits and maintenance profiles are documented in the repository rather than repeated in the user package.
- Prepared runtime archive: `bepinex-runtime.zip`, 40,414,657 bytes, SHA-256 `DC2761E8F5FF5AFA1580101F42146839C11765F0EE638E566BC4822C76EDE8C6`.
- The prepared archive contains 307 runtime/config files (including offline Unity `6000.3.23` base libraries seed `BepInEx/unity-libs/6000.3.23.zip`) and explicitly excludes `BepInEx/plugins`, caches, generated interop, third-party plugins, and every research/debug probe. The toolbox separately installs the pinned project-owned combat Bridge and LC2ToolboxFeatures component.
- BepInEx and UnityDoorstop are licensed under LGPL-2.1. The complete licenses are bundled under `运行环境/`; matching source revisions are linked in `运行环境/README.txt`.

First-use setup is explicit and writes only to the selected Lost Castle 2 directory while the exact game process is stopped. The BepInEx console is disabled in the managed default configuration; disk logging remains available for diagnostics. A different existing core requires a selected update with verified backups, preservation of plugins/config and rollback on write failure. Startup-generated Unity libraries are kept separately from immutable bootstrap/core identities.
