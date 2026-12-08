using BepInEx;
using BepInEx.Logging;
using BepInEx.Unity.IL2CPP;
using Il2CppInterop.Runtime.Attributes;
using LC2;
using LC2ToolboxFeatures.Modules;
using System.Diagnostics;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Text.Unicode;
using UnityEngine;

namespace LC2ToolboxFeatures;

[BepInPlugin(PluginGuid, PluginName, PluginVersion)]
public sealed class Plugin : BasePlugin
{
    public const string PluginGuid = "cn.zidus.lc2.toolbox.features";
    public const string PluginName = "LC2 工具箱 · 队伍状态、配装与内置增强";
    public const string PluginVersion = "2.0.1";

    internal static readonly string DirectoryPath = Path.Combine(Paths.ConfigPath, "LC2Toolbox");
    internal static ManualLogSource RuntimeLog;

    public override void Load()
    {
        RuntimeLog = Log;
        AddComponent<FeatureDriver>();
        Log.LogInfo(
            $"LC2 Toolbox features {PluginVersion} loaded; enemy_hp_bars default on, " +
            "other 4 built-in modules & team reading default off, loadout viewing default on; " +
            "changes require manual camp requests; zero gameplay Harmony hooks installed.");
    }
}

public sealed class FeatureDriver : MonoBehaviour
{
    private const double SettingsPollIntervalSec = 0.5;
    private const double SnapshotIntervalSec = 1.0;
    private const double LoadoutCacheMaxAgeSec = 15.0;
    private const long RequestExpiryMs = 30_000;

    private static readonly UTF8Encoding Utf8NoBom = new(encoderShouldEmitUTF8Identifier: false);
    private static readonly JsonSerializerOptions JsonOptions = new() { PropertyNameCaseInsensitive = true };
    private static readonly JsonSerializerOptions CompactWriteOptions = new()
    {
        Encoder = JavaScriptEncoder.Create(UnicodeRanges.All),
    };
    private static readonly Regex RichTagRegex = new("<[^>]*>", RegexOptions.Compiled);
    private static readonly Regex ControlSpaceRegex = new(@"[\r\n\t]+", RegexOptions.Compiled);
    private static readonly Regex RequestIdRegex = new("^[a-f0-9]{32}$", RegexOptions.Compiled);

    private static int ProcessId => Process.GetCurrentProcess().Id;

    private readonly Stopwatch _clock = Stopwatch.StartNew();
    private readonly SoulStoneWorkshop _workshop = new();
    private readonly IBuiltinModule[] _modules =
    {
        new EnemyHpBarsModule(),
        new FrameBoostModule(),
        new SummonHpOverlayModule(),
        new CameraZoomModule(),
        new CinemaModeModule(),
    };
    private readonly double[] _moduleNextErrorLogAt = new double[5];

    private ToolboxSettings _settings = ToolboxSettings.CreateDefault();
    private long _settingsMtimeTicks = -1;
    private long _settingsFileLength = -1;
    private bool _settingsFileExisted;

    private double _nextSettingsTick;
    private double _nextSnapshot;
    private double _nextAssetRequest;
    private double _nextLoadoutRebuild;

    private string _lastRequest = "";
    private bool _wasFeatureSnapshotActive;
    private PendingChange _pending;

    private int _catalogTotal;
    private int _catalogFinished;
    private int _catalogShown;
    private string _cachedLoadoutSignature = "";
    private string _cachedLoadoutJson;

    public FeatureDriver(IntPtr pointer) : base(pointer) { }

    public void Update()
    {
        var nowSec = _clock.Elapsed.TotalSeconds;
        var dt = Time.unscaledDeltaTime;
        if (!float.IsFinite(dt) || dt < 0f || dt > 0.25f)
        {
            dt = 0.016f;
        }

        if (nowSec >= _nextSettingsTick)
        {
            _nextSettingsTick = nowSec + SettingsPollIntervalSec;
            ReloadSettingsIfChanged();
            try
            {
                ConfirmPendingChange();
                ProcessRequest();
            }
            catch (Exception ex)
            {
                Plugin.RuntimeLog?.LogWarning($"[LC2ToolboxFeatures] Request loop error: {ex.GetType().Name}: {ex.Message}");
            }
        }

        // Frame-pace any active Soul Stone batch generation (1-2 gems/frame, zero stutter)
        if (_workshop.HasPendingBatch)
        {
            try
            {
                _workshop.TickPendingBatch(
                    _settings.LoadoutEnabled,
                    ProcessId,
                    payload => WriteJson("result.json", payload),
                    InvalidateLoadoutCache);
            }
            catch (Exception ex)
            {
                Plugin.RuntimeLog?.LogWarning($"[LC2ToolboxFeatures] Workshop batch error: {ex.GetType().Name}: {ex.Message}");
            }
        }

        // Run all 5 built-in modules with strict per-module exception isolation
        for (int i = 0; i < _modules.Length; i++)
        {
            try
            {
                _modules[i].OnUpdate(_settings, dt);
            }
            catch (Exception ex)
            {
                LogModuleException(i, "Update", ex);
            }
        }

        if (nowSec >= _nextSnapshot)
        {
            _nextSnapshot = nowSec + SnapshotIntervalSec;
            TickFeatureSnapshot(nowSec);
        }
    }

    public void LateUpdate()
    {
        var dt = Time.unscaledDeltaTime;
        if (!float.IsFinite(dt) || dt < 0f || dt > 0.25f)
        {
            dt = 0.016f;
        }

        for (int i = 0; i < _modules.Length; i++)
        {
            try
            {
                _modules[i].OnLateUpdate(_settings, dt);
            }
            catch (Exception ex)
            {
                LogModuleException(i, "LateUpdate", ex);
            }
        }
    }

    public void OnGUI()
    {
        for (int i = 0; i < _modules.Length; i++)
        {
            try
            {
                _modules[i].OnGui(_settings);
            }
            catch (Exception ex)
            {
                LogModuleException(i, "OnGUI", ex);
            }
        }
    }

    public void OnDisable()
    {
        ShutdownModules();
    }

    public void OnDestroy()
    {
        ShutdownModules();
    }

    [HideFromIl2Cpp]
    private void ShutdownModules()
    {
        _workshop.FlushOnShutdown(ProcessId, payload => WriteJson("result.json", payload));
        for (int i = 0; i < _modules.Length; i++)
        {
            try
            {
                _modules[i].OnDisableModule();
            }
            catch
            {
            }
        }
    }

    [HideFromIl2Cpp]
    private void LogModuleException(int index, string phase, Exception ex)
    {
        var now = _clock.Elapsed.TotalSeconds;
        if (now < _moduleNextErrorLogAt[index])
        {
            return;
        }
        _moduleNextErrorLogAt[index] = now + 30.0;
        Plugin.RuntimeLog?.LogWarning(
            $"[LC2ToolboxFeatures] Built-in module '{_modules[index].Name}' isolated error in {phase}: " +
            $"{ex.GetType().Name}: {ex.Message}");
    }

    [HideFromIl2Cpp]
    private void ReloadSettingsIfChanged()
    {
        try
        {
            var path = Path.Combine(Plugin.DirectoryPath, "settings.json");
            if (!File.Exists(path))
            {
                if (_settingsFileExisted)
                {
                    _settings = ToolboxSettings.CreateDefault();
                    _settingsFileExisted = false;
                    _settingsMtimeTicks = -1;
                    _settingsFileLength = -1;
                }
                return;
            }

            var info = new FileInfo(path);
            if (info.Length > 64 * 1024)
            {
                return;
            }
            var mtime = info.LastWriteTimeUtc.Ticks;
            var len = info.Length;
            if (_settingsFileExisted && mtime == _settingsMtimeTicks && len == _settingsFileLength)
            {
                return;
            }

            var raw = File.ReadAllText(path, Utf8NoBom);
            _settings = ToolboxSettings.Parse(raw);
            _settingsFileExisted = true;
            _settingsMtimeTicks = mtime;
            _settingsFileLength = len;
        }
        catch (Exception ex)
        {
            Plugin.RuntimeLog?.LogWarning($"[LC2ToolboxFeatures] Failed to reload settings.json (keeping previous): {ex.GetType().Name}");
        }
    }

    [HideFromIl2Cpp]
    private void TickFeatureSnapshot(double nowSec)
    {
        try
        {
            if (!_settings.TeamEnabled && !_settings.LoadoutEnabled)
            {
                if (_wasFeatureSnapshotActive)
                {
                    WriteSnapshotJson(new List<object>(), null, "disabled");
                }
                _wasFeatureSnapshotActive = false;
                return;
            }
            _wasFeatureSnapshotActive = true;

            var manager = PlayerManager.Instance;
            var local = manager?.LocalPlayer;
            var players = manager?.PlayerList;
            var team = new List<object>();
            var seenSlots = new HashSet<int>();
            if (players is not null)
            {
                for (int i = 0; i < players.Count && team.Count < 16; i++)
                {
                    var player = players[i];
                    if (player is null || player.Pointer == IntPtr.Zero || player.IsDestroy || player.mIsLeaveRoom)
                    {
                        continue;
                    }
                    if (!_settings.TeamEnabled && (local is null || player.Pointer != local.Pointer))
                    {
                        continue;
                    }
                    var slot = player.Index;
                    if (slot < 0 || slot >= 16 || !seenSlots.Add(slot))
                    {
                        continue;
                    }
                    team.Add(CapturePlayer(player));
                }
            }

            string loadoutRawJson = null;
            if (_settings.LoadoutEnabled)
            {
                loadoutRawJson = GetOrBuildLoadoutJson(local, nowSec);
            }

            WriteSnapshotJson(team, loadoutRawJson, local is null ? "waiting_player" : "ready");
        }
        catch (Exception error)
        {
            try
            {
                WriteSnapshotJson(new List<object>(), null, "unavailable", error.GetType().Name);
            }
            catch
            {
            }
        }
    }

    [HideFromIl2Cpp]
    private static T ReadJson<T>(string filename, long maxBytes)
    {
        var path = Path.Combine(Plugin.DirectoryPath, filename);
        if (!File.Exists(path))
        {
            return default;
        }
        var info = new FileInfo(path);
        if (info.Length > maxBytes)
        {
            return default;
        }
        return JsonSerializer.Deserialize<T>(File.ReadAllText(path, Utf8NoBom), JsonOptions);
    }

    [HideFromIl2Cpp]
    private static void WriteAtomicText(string filename, string jsonContent)
    {
        Directory.CreateDirectory(Plugin.DirectoryPath);
        var path = Path.Combine(Plugin.DirectoryPath, filename);
        var temporary = Path.Combine(Plugin.DirectoryPath, $".{filename}.{Guid.NewGuid():N}.tmp");
        try
        {
            File.WriteAllText(temporary, jsonContent, Utf8NoBom);
            File.Move(temporary, path, overwrite: true);
        }
        finally
        {
            if (File.Exists(temporary))
            {
                try { File.Delete(temporary); } catch { }
            }
        }
    }

    [HideFromIl2Cpp]
    private void InvalidateLoadoutCache()
    {
        _nextLoadoutRebuild = 0;
        _cachedLoadoutSignature = "";
    }

    [HideFromIl2Cpp]
    private static void WriteJson(string filename, object data)
    {
        WriteAtomicText(filename, JsonSerializer.Serialize(data, CompactWriteOptions));
    }

    [HideFromIl2Cpp]
    private void WriteSnapshotJson(List<object> team, string loadoutRawJson, string state, string error = null)
    {
        using var stream = new MemoryStream(loadoutRawJson is null ? 2048 : loadoutRawJson.Length + 4096);
        using (var writer = new Utf8JsonWriter(stream))
        {
            writer.WriteStartObject();
            writer.WriteNumber("schema_version", 1);
            writer.WriteString("version", Plugin.PluginVersion);
            writer.WriteNumber("game_pid", ProcessId);
            writer.WriteNumber("captured_at", DateTimeOffset.UtcNow.ToUnixTimeMilliseconds());
            writer.WriteBoolean("team_enabled", _settings.TeamEnabled);
            writer.WriteBoolean("loadout_enabled", _settings.LoadoutEnabled);
            writer.WriteString("state", state);
            if (error is null)
            {
                writer.WriteNull("error");
            }
            else
            {
                writer.WriteString("error", error);
            }
            writer.WritePropertyName("team");
            JsonSerializer.Serialize(writer, team, CompactWriteOptions);
            writer.WritePropertyName("loadout");
            if (string.IsNullOrEmpty(loadoutRawJson))
            {
                writer.WriteNullValue();
            }
            else
            {
                writer.WriteRawValue(loadoutRawJson, skipInputValidation: true);
            }
            writer.WriteEndObject();
        }
        WriteAtomicText("snapshot.json", Utf8NoBom.GetString(stream.GetBuffer(), 0, (int)stream.Length));
    }

    [HideFromIl2Cpp]
    internal static string CleanText(string value, int limit = 160)
    {
        if (string.IsNullOrEmpty(value))
        {
            return "";
        }
        var stripped = RichTagRegex.Replace(value, "");
        var plain = ControlSpaceRegex.Replace(stripped, " ").Trim();
        return plain.Length > limit ? plain[..limit] : plain;
    }

    [HideFromIl2Cpp]
    private static object CapturePlayer(Player player)
    {
        var bag = player.OwnBagSystem;
        var creature = player.OwnerCreature;
        var runtime = creature?.RuntimeData;
        var local = player.IsLocal;
        var items = new List<object>();
        string inventoryState = bag is null || !bag.IsInit ? "unavailable" : "ready";
        if (inventoryState == "ready")
        {
            foreach (var type in new[] { ItemType.Weapon, ItemType.Armor, ItemType.PassiveProps, ItemType.ActiveProps, ItemType.AlchemyMix })
            {
                var list = bag!.GetAllItem(type);
                if (list is null) continue;
                for (int i = 0; i < list.Count && items.Count < 256; i++)
                {
                    var item = list[i];
                    if (item?.RuntimeData is null) continue;
                    items.Add(new
                    {
                        kind = type.ToString(),
                        name = CleanText(item.RuntimeData.NameText),
                        id = CleanText(item.RuntimeData.ID, 80),
                        count = item.StackCount,
                    });
                }
            }
        }
        var inscriptions = new List<object>();
        var mgr = GlobalManager.InscriptionMgr;
        var usingList = mgr?.GetUsingInscriptionList(player);
        if (usingList is not null)
        {
            for (int i = 0; i < usingList.Count && i < 24; i++)
            {
                var inscription = usingList[i];
                if (inscription is null) continue;
                var gems = new List<object>();
                for (int slot = 0; slot < Inscription.MaxSlotCount && slot < 32; slot++)
                {
                    var gem = inscription.GetGem(slot);
                    if (gem is null || gem.IsEmptyData) continue;
                    gems.Add(new
                    {
                        name = CleanText(gem.GemNameText),
                        main = CleanText(gem.MainSkillNameText),
                        sub = gem.HaveSubSkill ? CleanText(gem.SubSkillNameText) : "",
                        slot,
                    });
                }
                inscriptions.Add(new
                {
                    id = CleanText(inscription.ID, 80),
                    name = CleanText(inscription.Name),
                    gems,
                });
            }
        }
        var hero = player.OwnerHero;
        var weapon = hero?.Weapon;
        var armor = hero?.TryGetArmor();
        return new
        {
            slot = player.Index,
            name = CleanText(player.NickName, 64),
            is_local = local,
            is_host = player.IsRoomMaster,
            hp = runtime is null ? (float?)null : runtime.CurHP.GetDecrypted(),
            max_hp = runtime is null ? (float?)null : runtime.MaxHP.GetDecrypted(),
            mp = runtime is null ? (float?)null : runtime.CurMP.GetDecrypted(),
            max_mp = runtime is null ? (float?)null : runtime.MaxMP.GetDecrypted(),
            resources = new
            {
                gold = local && bag is not null ? (int?)bag.Coin : null,
                crystal = local && bag is not null ? (int?)bag.Crystal : null,
                iron = local && bag is not null ? (int?)bag.IronPowder : null,
                coins = local && bag is not null ? (int?)bag.GetValue_Internal(ItemType.Ticket) : null,
            },
            resources_state = local ? "ready" : "not_synced",
            inventory_state = inventoryState,
            items,
            inscriptions,
            partial = !local,
            equipment = new
            {
                weapon = CleanText(weapon?.RuntimeData?.NameText),
                armor = CleanText(armor?.RuntimeData?.NameText),
            },
        };
    }

    [HideFromIl2Cpp]
    private string GetOrBuildLoadoutJson(Player local, double nowSec)
    {
        var assets = GlobalManager.EntityDataAssetMgr;
        var enchantmentMgr = GlobalManager.EnchantmentMgr;
        var mgr = GlobalManager.InscriptionMgr;
        var inCamp = StageMgr.Instance?.IsInCamp is true;

        var goodAsset = enchantmentMgr?._dataAsset_Good;
        if (local?.OwnerHero is not null && inCamp && goodAsset is not null
            && (goodAsset.Datas?.Count ?? 0) == 0 && (goodAsset.mConfigs?.Count ?? 0) > 0)
        {
            goodAsset.CheckData();
        }
        if (local?.OwnerHero is not null && inCamp && nowSec >= _nextAssetRequest)
        {
            var emptyEquipment = assets is not null && (assets.GetItemDataListByType(ItemType.Weapon)?.Count ?? 0) == 0;
            var emptyEnchantments = enchantmentMgr is not null && (enchantmentMgr._dataAsset_Good?.Datas?.Count ?? 0) == 0;
            var emptyGemSkills = SoulStoneWorkshop.IsGemSkillSheetMissing(mgr);
            if (emptyEquipment || emptyEnchantments || emptyGemSkills)
            {
                _nextAssetRequest = nowSec + 30.0;
                if (emptyEquipment) _ = assets.LoadInGameAssetAsync();
                if (emptyEnchantments) _ = enchantmentMgr.LC2_IInGameAssetLoader_LoadInGameAssetAsync();
                if (emptyGemSkills) _ = mgr.LC2_IInGameAssetLoader_LoadInGameAssetAsync();
            }
        }

        // Compute cheap structural signature before allocating/serializing static catalog
        var weaponCount = assets?.GetItemDataListByType(ItemType.Weapon)?.Count ?? 0;
        var armorCount = assets?.GetItemDataListByType(ItemType.Armor)?.Count ?? 0;
        var inscList = local is not null && mgr is not null ? mgr.GetInscriptionList(local) : null;
        var inscCount = inscList?.Count ?? 0;
        var ownedGems = local is not null && mgr is not null ? mgr.InscriptionGemList : null;
        var gemCount = ownedGems?.Count ?? 0;
        var gemSkillCount = SoulStoneWorkshop.GetGemSkillCount(mgr);
        var gemCacheVersion = SoulStoneWorkshop.GetGemCacheVersion(mgr);
        var tailGemHash = SoulStoneWorkshop.GetTailGemHash(ownedGems);
        var goodEnchantCount = enchantmentMgr?._dataAsset_Good?.Datas?.Count ?? 0;
        var equippedGemSig = ComputeEquippedGemSignature(inscList);
        var localPtr = local?.Pointer.ToInt64() ?? 0L;
        var signature = $"{inCamp}|{localPtr}|{weaponCount}|{armorCount}|{inscCount}|{gemCount}|{gemSkillCount}|{gemCacheVersion}|{tailGemHash}|{goodEnchantCount}|{equippedGemSig}";

        if (_cachedLoadoutJson is not null
            && nowSec < _nextLoadoutRebuild
            && string.Equals(signature, _cachedLoadoutSignature, StringComparison.Ordinal))
        {
            return _cachedLoadoutJson;
        }

        var equipment = new List<object>();
        var seenEquipmentIds = new HashSet<string>(StringComparer.Ordinal);
        _catalogTotal = 0;
        _catalogFinished = 0;
        _catalogShown = 0;
        if (assets is not null)
        {
            foreach (var kind in new[] { ItemType.Weapon, ItemType.Armor })
            {
                var list = assets.GetItemDataListByType(kind);
                if (list is null) continue;
                for (int i = 0; i < list.Count && i < 1200; i++)
                {
                    var item = list[i];
                    if (item is null) continue;
                    _catalogTotal++;
                    if (item.IsFinished) _catalogFinished++;
                    if (item.IsGmModeShow) _catalogShown++;
                    if (!item.IsFinished) continue;
                    var itemId = CleanText(item.ID, 80);
                    if (string.IsNullOrEmpty(itemId) || !seenEquipmentIds.Add(itemId))
                    {
                        continue;
                    }
                    equipment.Add(new
                    {
                        id = itemId,
                        name = CleanText(item.NameText),
                        kind = kind.ToString(),
                    });
                }
            }
        }

        var inscriptions = new List<object>();
        var seenInscriptionIds = new HashSet<string>(StringComparer.Ordinal);
        if (inscList is not null)
        {
            for (int i = 0; i < inscList.Count && inscriptions.Count < 128; i++)
            {
                var inscription = inscList[i];
                if (inscription is null) continue;
                var inscId = CleanText(inscription.ID, 80);
                if (string.IsNullOrEmpty(inscId) || !seenInscriptionIds.Add(inscId))
                {
                    continue;
                }
                var slots = new List<object>();
                for (int slot = 0; slot < inscription.UnlockSlotCount && slot < 32; slot++)
                {
                    var gem = inscription.GetGem(slot);
                    slots.Add(new
                    {
                        slot,
                        kind = inscription.GetSlotType(slot).ToString(),
                        name = gem is null || gem.IsEmptyData ? "空槽" : CleanText(gem.GemNameText),
                    });
                }
                inscriptions.Add(new
                {
                    id = inscId,
                    name = CleanText(inscription.Name),
                    weapon_type = inscription.WeaponType.ToString(),
                    slots,
                });
            }
        }

        var inputPlayer = PlayerManager.Instance?.InputPlayer;
        var (gemSkills, skillMap) = SoulStoneWorkshop.BuildSkillCatalog(mgr, inputPlayer);

        var enchantments = new List<object>();
        if (enchantmentMgr is not null && local is not null)
        {
            var source = enchantmentMgr._dataAsset_Good?.Datas;
            if (source is not null)
            {
                for (int i = 0; i < source.Count && i < 256; i++)
                {
                    enchantments.Add(new
                    {
                        id = i,
                        name = CleanText(source[i].UI_GetShowStr(inputPlayer)),
                    });
                }
            }
        }

        // Reserve exact UTF-8 byte budget so snapshot.json stays safely under Python's 8 MiB cap.
        int baseLoadoutBytes = JsonSerializer.SerializeToUtf8Bytes(new
        {
            in_camp = inCamp,
            equipment,
            inscriptions,
            gems = Array.Empty<object>(),
            gems_total_count = 0,
            gems_truncated = true,
            gem_skills = gemSkills,
            enchantments,
        }, CompactWriteOptions).Length + 256;
        int gemByteBudget = Math.Max(0, SoulStoneWorkshop.MaxLoadoutUtf8Bytes - baseLoadoutBytes);
        var (gems, gemsTotalCount, gemsTruncated) = SoulStoneWorkshop.BuildOwnedGems(
            mgr,
            ownedGems,
            skillMap,
            CompactWriteOptions,
            gemByteBudget);

        var loadoutObj = new
        {
            in_camp = inCamp,
            equipment,
            inscriptions,
            gems,
            gems_total_count = gemsTotalCount,
            gems_truncated = gemsTruncated,
            gem_skills = gemSkills,
            enchantments,
        };
        _cachedLoadoutJson = JsonSerializer.Serialize(loadoutObj, CompactWriteOptions);
        _cachedLoadoutSignature = signature;
        _nextLoadoutRebuild = nowSec + LoadoutCacheMaxAgeSec;

        WriteJson("catalog-state.json", new
        {
            schema_version = 1,
            game_pid = ProcessId,
            captured_at = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds(),
            assets_available = assets is not null,
            enchantment_mgr_available = enchantmentMgr is not null,
            good_enchantment_asset = enchantmentMgr?._dataAsset_Good is not null,
            good_enchantment_configs = enchantmentMgr?._dataAsset_Good?.mConfigs?.Count,
            good_enchantment_entries = enchantmentMgr?._dataAsset_Good?.Datas?.Count,
            normal_enchantment_entries = enchantmentMgr?._dataAsset_Normal?.Datas?.Count,
            total_equipment = _catalogTotal,
            finished_equipment = _catalogFinished,
            shown_equipment = _catalogShown,
            listed_equipment = equipment.Count,
            listed_enchantments = enchantments.Count,
            listed_gems = gems.Count,
            gems_total_count = gemsTotalCount,
            gems_truncated = gemsTruncated,
            listed_gem_skills = gemSkills.Count,
        });

        return _cachedLoadoutJson;
    }

    [HideFromIl2Cpp]
    private static int ComputeEquippedGemSignature(Il2CppSystem.Collections.Generic.List<Inscription> inscList)
    {
        if (inscList is null)
        {
            return 0;
        }
        unchecked
        {
            int hash = 17;
            var limit = Math.Min(inscList.Count, 128);
            for (int i = 0; i < limit; i++)
            {
                var insc = inscList[i];
                if (insc is null) continue;
                var slotLimit = Math.Min(insc.UnlockSlotCount, 32);
                hash = hash * 31 + slotLimit;
                for (int s = 0; s < slotLimit; s++)
                {
                    var g = insc.GetGem(s);
                    hash = hash * 31 + (g is null || g.IsEmptyData ? 0 : g.DataHashID);
                }
            }
            return hash;
        }
    }

    [HideFromIl2Cpp]
    private void ProcessRequest()
    {
        var request = ReadJson<FeatureRequest>("request.json", 64 * 1024);
        if (request is null
            || request.schema_version != 1
            || request.request_id == _lastRequest
            || !RequestIdRegex.IsMatch(request.request_id ?? ""))
        {
            return;
        }
        _lastRequest = request.request_id;
        try
        {
            if (request.game_pid != ProcessId
                || Math.Abs(DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - request.created_at) > RequestExpiryMs)
            {
                throw new InvalidOperationException("请求已过期，请在工具箱重试。");
            }
            if (!_settings.LoadoutEnabled)
            {
                throw new InvalidOperationException("配装助手已关闭。");
            }
            if (_pending is not null || _workshop.HasPendingBatch)
            {
                throw new InvalidOperationException("上一个配装请求仍在等待游戏确认。");
            }
            if (StageMgr.Instance?.IsInCamp is not true)
            {
                throw new InvalidOperationException("请回到营地后再使用配装助手。");
            }
            var local = PlayerManager.Instance?.LocalPlayer;
            var hero = local?.OwnerHero;
            if (local is null || !local.IsLocal || hero is null)
            {
                throw new InvalidOperationException("本地角色尚未就绪。");
            }
            var pending = new PendingChange
            {
                Request = request,
                HeroPointer = hero.Pointer,
                Started = _clock.Elapsed.TotalSeconds,
            };
            if (request.action == "equipment")
            {
                var item = GlobalManager.EntityDataAssetMgr?.GetItemDataByID(request.item_id);
                if (item is null || (item.ItemType != ItemType.Weapon && item.ItemType != ItemType.Armor) || !item.IsFinished)
                {
                    throw new InvalidOperationException("装备不在当前游戏可用目录中。");
                }
                pending.Kind = item.ItemType;
                pending.BeforePointer = item.ItemType == ItemType.Weapon
                    ? hero.Weapon?.Pointer ?? IntPtr.Zero
                    : hero.TryGetArmor()?.Pointer ?? IntPtr.Zero;
                hero.CreateItemAndPickUp(item, default(ItemSource));
            }
            else if (request.action == "gem")
            {
                var mgr = GlobalManager.InscriptionMgr;
                var inscription = mgr?.GetInscriptionByID(local, request.inscription_id);
                var gem = SoulStoneWorkshop.FindOwnedGemById(mgr, request.gem_id);
                if (inscription is null || gem is null || request.slot < 0
                    || request.slot >= inscription.UnlockSlotCount || !inscription.CouldPutGem(request.slot, gem))
                {
                    throw new InvalidOperationException("灵魂石与刻印槽不匹配，或该槽尚未解锁。");
                }
                mgr!.EquipGem(hero, inscription.WeaponType, inscription.ID, request.slot, gem);
                mgr.SaveDataAsync();
            }
            else if (request.action == "create_gem")
            {
                var pendingPayload = _workshop.StartCreateGem(request, hero, ProcessId);
                WriteJson("result.json", pendingPayload);
                return;
            }
            else if (request.action == "delete_gems")
            {
                var deletePayload = SoulStoneWorkshop.ExecuteDeleteGems(request, ProcessId, InvalidateLoadoutCache);
                WriteJson("result.json", deletePayload);
                return;
            }
            else if (request.action == "set_gem_favorite")
            {
                var favoritePayload = SoulStoneWorkshop.ExecuteSetGemFavorite(request, ProcessId, InvalidateLoadoutCache);
                WriteJson("result.json", favoritePayload);
                return;
            }
            else if (request.action == "enchantment")
            {
                var weapon = hero.Weapon;
                var source = GlobalManager.EnchantmentMgr?._dataAsset_Good?.Datas;
                if (weapon is null || source is null || request.enchantment_id < 0 || request.enchantment_id >= source.Count)
                {
                    throw new InvalidOperationException("请先装备武器，并选择当前可用附魔。");
                }
                var selected = new Il2CppSystem.Collections.Generic.List<EnchanceEntryData>();
                selected.Add(source[request.enchantment_id]);
                var data = new EnchanceData();
                var inputPlayer = PlayerManager.Instance?.InputPlayer;
                if (inputPlayer is null)
                {
                    throw new InvalidOperationException("本地输入角色尚未就绪。");
                }
                data.SetDataList(inputPlayer, selected);
                weapon.EnchanceData?.UnTakeEffect(hero);
                weapon.EnchanceData = data;
                data.TakeEffect(hero);
                pending.ExpectedPointer = data.Pointer;
            }
            else
            {
                throw new InvalidOperationException("不支持的配装操作。");
            }
            _pending = pending;
            WriteJson("result.json", new
            {
                schema_version = 1,
                request_id = request.request_id,
                game_pid = ProcessId,
                state = "pending",
                message = "已发送，正在等待游戏确认…",
            });
        }
        catch (Exception error)
        {
            WriteJson("result.json", new
            {
                schema_version = 1,
                request_id = request.request_id,
                game_pid = ProcessId,
                state = "error",
                ok = false,
                message = CleanText(error.Message, 200),
            });
        }
    }

    [HideFromIl2Cpp]
    private void ConfirmPendingChange()
    {
        if (_pending is null) return;
        var pending = _pending;
        try
        {
            var local = PlayerManager.Instance?.LocalPlayer;
            var hero = local?.OwnerHero;
            if (!_settings.LoadoutEnabled || hero is null || hero.Pointer != pending.HeroPointer)
            {
                throw new InvalidOperationException("角色或功能状态已变化，请重新选择配装。");
            }
            bool confirmed = false;
            var request = pending.Request;
            if (request.action == "equipment")
            {
                var item = pending.Kind == ItemType.Weapon ? (Item)hero.Weapon : hero.TryGetArmor();
                confirmed = item is not null && item.Pointer != pending.BeforePointer && item.RuntimeData?.ID == request.item_id;
            }
            else if (request.action == "gem")
            {
                var inscription = GlobalManager.InscriptionMgr?.GetInscriptionByID(local, request.inscription_id);
                confirmed = inscription?.GetGem(request.slot)?.DataHashID == request.gem_id;
            }
            else if (request.action == "enchantment")
            {
                confirmed = hero.Weapon?.EnchanceData?.Pointer == pending.ExpectedPointer;
            }
            if (confirmed)
            {
                WriteJson("result.json", new
                {
                    schema_version = 1,
                    request_id = request.request_id,
                    game_pid = ProcessId,
                    state = "complete",
                    ok = true,
                    message = "已确认当前角色的配装更新。",
                });
                _pending = null;
                InvalidateLoadoutCache();
            }
            else if (_clock.Elapsed.TotalSeconds - pending.Started > 10.0)
            {
                throw new InvalidOperationException("尚未确认配装结果；请在游戏中核对后再试，工具箱不会自动重复执行。");
            }
        }
        catch (Exception error)
        {
            WriteJson("result.json", new
            {
                schema_version = 1,
                request_id = pending.Request.request_id,
                game_pid = ProcessId,
                state = "error",
                ok = false,
                message = CleanText(error.Message, 200),
            });
            _pending = null;
        }
    }

    private sealed class PendingChange
    {
        public FeatureRequest Request;
        public IntPtr HeroPointer;
        public IntPtr BeforePointer;
        public IntPtr ExpectedPointer;
        public ItemType Kind;
        public double Started;
    }
}

public sealed class FeatureRequest
{
    public int schema_version { get; set; }
    public string request_id { get; set; } = "";
    public int game_pid { get; set; }
    public long created_at { get; set; }
    public string action { get; set; } = "";
    public string item_id { get; set; } = "";
    public string inscription_id { get; set; } = "";
    public int gem_id { get; set; }
    public int slot { get; set; }
    public int enchantment_id { get; set; }
    public string main_power_type { get; set; } = "";
    public int main_level { get; set; }
    public string sub_power_type { get; set; } = "";
    public int sub_level { get; set; }
    public int count { get; set; } = 1;
    public int[] gem_ids { get; set; }
    public bool favorite { get; set; }
}
