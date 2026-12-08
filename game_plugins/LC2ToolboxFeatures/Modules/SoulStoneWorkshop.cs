using System.Text.Json;
using LC2;

namespace LC2ToolboxFeatures.Modules;

/// <summary>
/// Clean-room MIT native Soul Stone Workshop logic running strictly on Unity's main thread.
/// Uses typed Il2CppInterop calls with zero raw offsets, zero Harmony patches, and zero Frida.
/// </summary>
internal sealed class SoulStoneWorkshop
{
    internal const int MaxExportedGems = 10_000;
    internal const int MaxExportedGemSkills = 2_000;
    internal const int MaxLoadoutUtf8Bytes = 6 * 1024 * 1024;
    internal const int MaxOwnedScanLimit = 100_000;
    internal const int MaxBatchCreateCount = 10;
    internal const int GemsCreatedPerFrame = 2;
    internal const int MaxDeleteIdsPerRequest = 200;

    private PendingCreateBatch _pendingBatch;

    internal bool HasPendingBatch => _pendingBatch is not null;

    internal static bool IsGemSkillSheetMissing(InscriptionMgr mgr)
    {
        if (mgr is null)
        {
            return false;
        }
        try
        {
            var sheet = mgr._gemSkillSheetData?.gemSkillDataSheet;
            return sheet is null || sheet.Count == 0;
        }
        catch
        {
            return false;
        }
    }

    internal static int GetGemSkillCount(InscriptionMgr mgr)
    {
        try
        {
            return mgr?._gemSkillSheetData?.gemSkillDataSheet?.Count ?? 0;
        }
        catch
        {
            return 0;
        }
    }

    internal static int GetGemCacheVersion(InscriptionMgr mgr)
    {
        try
        {
            return mgr?.GemListCacheVersion ?? 0;
        }
        catch
        {
            return 0;
        }
    }

    internal static int GetTailGemHash(Il2CppSystem.Collections.Generic.List<Gem> ownedGems)
    {
        try
        {
            if (ownedGems is null || ownedGems.Count == 0)
            {
                return 0;
            }
            var tail = ownedGems[ownedGems.Count - 1];
            return tail is null || tail.IsEmptyData ? 0 : tail.DataHashID;
        }
        catch
        {
            return 0;
        }
    }

    internal static (List<object> Skills, Dictionary<string, GemSkillSheetAsset.GemSkillData> SkillMap) BuildSkillCatalog(
        InscriptionMgr mgr,
        BaseInputPlayer inputPlayer)
    {
        var skills = new List<object>();
        var skillMap = new Dictionary<string, GemSkillSheetAsset.GemSkillData>(StringComparer.Ordinal);
        if (mgr is null)
        {
            return (skills, skillMap);
        }

        Il2CppSystem.Collections.Generic.List<GemSkillSheetAsset.GemSkillData> sheet = null;
        try
        {
            sheet = mgr._gemSkillSheetData?.gemSkillDataSheet;
        }
        catch
        {
            return (skills, skillMap);
        }
        if (sheet is null || sheet.Count == 0)
        {
            return (skills, skillMap);
        }

        int normalMax = GetNormalMaxLevel();
        int specialMax = GetSpecialMaxLevel();
        int limit = Math.Min(sheet.Count, MaxExportedGemSkills);

        for (int i = 0; i < limit; i++)
        {
            try
            {
                var item = sheet[i];
                if (item is null)
                {
                    continue;
                }
                var powerType = FeatureDriver.CleanText(item.powerType, 120);
                if (string.IsNullOrEmpty(powerType) || !skillMap.TryAdd(powerType, item))
                {
                    continue;
                }

                var slotEnum = item.slotType;
                var rareEnum = item.skillRare;
                var weaponEnum = item.limitWeaponType;
                bool isAncient = IsAncientSkill(item);
                int maxLevel = ComputeSkillMaxLevel(item, isAncient, normalMax, specialMax);
                var (resolvedName, resolvedIntro) = ResolveSkillTexts(mgr, inputPlayer, item, powerType, maxLevel);

                skills.Add(new
                {
                    power_type = powerType,
                    name = resolvedName,
                    intro = resolvedIntro,
                    slot_type = (int)slotEnum,
                    slot_label = GetSlotLabel(slotEnum),
                    rare = (int)rareEnum,
                    rare_label = GetRareLabel(rareEnum),
                    max_level = maxLevel,
                    weapon_type = (int)weaponEnum,
                    weapon_label = GetWeaponLabel(weaponEnum),
                    is_ancient = isAncient,
                });
            }
            catch
            {
                // Isolate malformed skill rows so the rest of the catalog still exports cleanly.
            }
        }

        return (skills, skillMap);
    }

    internal static (List<object> Gems, int TotalCount, bool Truncated) BuildOwnedGems(
        InscriptionMgr mgr,
        Il2CppSystem.Collections.Generic.List<Gem> ownedGems,
        Dictionary<string, GemSkillSheetAsset.GemSkillData> skillMap,
        JsonSerializerOptions writeOptions,
        int maxGemsUtf8Bytes)
    {
        var gems = new List<object>();
        if (mgr is null || ownedGems is null)
        {
            return (gems, 0, false);
        }

        var seenGemIds = new HashSet<int>();
        int totalCount = 0;
        int usedUtf8Bytes = 0;
        int byteBudget = Math.Max(0, maxGemsUtf8Bytes);
        bool budgetExhausted = false;
        int scanLimit = Math.Min(ownedGems.Count, MaxOwnedScanLimit);

        for (int i = 0; i < scanLimit; i++)
        {
            try
            {
                var gem = ownedGems[i];
                if (gem is null || gem.Pointer == IntPtr.Zero || gem.IsEmptyData)
                {
                    continue;
                }
                int gemId = gem.DataHashID;
                if (!seenGemIds.Add(gemId))
                {
                    continue;
                }
                totalCount++;
                if (budgetExhausted || gems.Count >= MaxExportedGems)
                {
                    continue;
                }

                var slotEnum = gem.SlotType;
                int slotInt = (int)slotEnum;
                string mainType = FeatureDriver.CleanText(gem.MainSkillPowerType, 120);
                int mainLevel = SafeReadInt(() => gem.MainSkillLevel, 0);
                bool hasSub = SafeReadBool(() => gem.HaveSubSkill, false);
                string subType = hasSub ? FeatureDriver.CleanText(gem.SubSkillPowerType, 120) : "";
                int subLevel = hasSub ? SafeReadInt(() => gem.SubSkillLevel, 0) : 0;
                int gemLevel = SafeReadInt(() => gem.GemLevel, mainLevel);
                int rareInt = ResolveGemRare(mgr, skillMap, mainType, slotEnum);
                bool isFavorite = SafeReadBool(() => gem.GetIsFavoriteGem(), false);
                bool isEquipped = SafeReadBool(() => mgr.GetGemIsEquipInAnyRecord(gemId), false);

                string gemName = SafeReadText(() => gem.GemNameText, 160);
                string mainName = SafeReadText(() => gem.MainSkillNameText, 160);
                string subName = hasSub ? SafeReadText(() => gem.SubSkillNameText, 160) : "";

                var entry = new
                {
                    id = gemId,
                    name = gemName,
                    main = mainName,
                    sub = subName,
                    kind = slotEnum.ToString(),
                    slot_type = slotInt,
                    main_type = mainType,
                    main_level = mainLevel,
                    sub_type = subType,
                    sub_level = subLevel,
                    gem_level = gemLevel,
                    rare = rareInt,
                    is_favorite = isFavorite,
                    is_equipped = isEquipped,
                };
                int entryBytes = JsonSerializer.SerializeToUtf8Bytes(entry, writeOptions).Length;
                int neededBytes = (gems.Count > 0 ? 1 : 0) + entryBytes;
                if (usedUtf8Bytes + neededBytes > byteBudget)
                {
                    budgetExhausted = true;
                    continue;
                }
                usedUtf8Bytes += neededBytes;
                gems.Add(entry);
            }
            catch
            {
                // Isolate individual corrupted/unreadable gem records.
            }
        }

        if (ownedGems.Count > MaxOwnedScanLimit)
        {
            totalCount = Math.Max(totalCount, ownedGems.Count);
        }

        return (gems, totalCount, totalCount > gems.Count);
    }

    internal static Gem FindOwnedGemById(InscriptionMgr mgr, int gemId)
    {
        var owned = mgr?.InscriptionGemList;
        if (owned is null)
        {
            return null;
        }
        int limit = Math.Min(owned.Count, MaxOwnedScanLimit);
        for (int i = 0; i < limit; i++)
        {
            var gem = owned[i];
            if (gem is null || gem.Pointer == IntPtr.Zero || gem.IsEmptyData)
            {
                continue;
            }
            if (gem.DataHashID == gemId)
            {
                return gem;
            }
        }
        return null;
    }

    internal object StartCreateGem(FeatureRequest request, Hero hero, int processId)
    {
        var mgr = GlobalManager.InscriptionMgr;
        if (mgr is null)
        {
            throw new InvalidOperationException("灵魂石管理器尚未就绪，请稍后重试。");
        }

        var sheet = mgr._gemSkillSheetData?.gemSkillDataSheet;
        if (sheet is null || sheet.Count == 0)
        {
            try
            {
                _ = mgr.LC2_IInGameAssetLoader_LoadInGameAssetAsync();
            }
            catch
            {
            }
            throw new InvalidOperationException("游戏灵魂石词条目录仍在加载中，请稍候 1–2 秒后重试。");
        }

        string mainPowerType = (request.main_power_type ?? "").Trim();
        if (string.IsNullOrEmpty(mainPowerType))
        {
            throw new InvalidOperationException("请先选择有效的主词条。");
        }
        var mainSkill = FindSkillInSheet(sheet, mainPowerType);
        if (mainSkill is null)
        {
            throw new InvalidOperationException("主词条不在当前游戏灵魂石目录中。");
        }

        int normalMax = GetNormalMaxLevel();
        int specialMax = GetSpecialMaxLevel();
        bool isAncientMain = IsAncientSkill(mainSkill);
        int mainMax = ComputeSkillMaxLevel(mainSkill, isAncientMain, normalMax, specialMax);
        int clampedMainLevel = Math.Clamp(request.main_level, 1, mainMax);

        string subPowerType = (request.sub_power_type ?? "").Trim();
        int clampedSubLevel = 0;
        if (!string.IsNullOrEmpty(subPowerType))
        {
            if (isAncientMain)
            {
                throw new InvalidOperationException("远古灵魂石不支持附加副词条。");
            }
            var subSkill = FindSkillInSheet(sheet, subPowerType);
            if (subSkill is null)
            {
                throw new InvalidOperationException("副词条不在当前游戏灵魂石目录中。");
            }
            bool isAncientSub = IsAncientSkill(subSkill);
            int subMax = ComputeSkillMaxLevel(subSkill, isAncientSub, normalMax, specialMax);
            clampedSubLevel = Math.Clamp(request.sub_level, 1, subMax);
        }

        int targetCount = Math.Clamp(request.count, 1, MaxBatchCreateCount);
        _pendingBatch = new PendingCreateBatch
        {
            RequestId = request.request_id,
            HeroPointer = hero.Pointer,
            MainPowerType = mainPowerType,
            MainLevel = clampedMainLevel,
            SubPowerType = subPowerType,
            SubLevel = clampedSubLevel,
            TargetCount = targetCount,
        };

        return new
        {
            schema_version = 1,
            request_id = request.request_id,
            game_pid = processId,
            state = "pending",
            message = $"正在营地生成 {targetCount} 颗灵魂石…",
            created_ids = Array.Empty<int>(),
            created_count = 0,
        };
    }

    internal void TickPendingBatch(
        bool loadoutEnabled,
        int processId,
        Action<object> writeResult,
        Action invalidateLoadoutCache)
    {
        var batch = _pendingBatch;
        if (batch is null)
        {
            return;
        }

        var mgr = GlobalManager.InscriptionMgr;
        try
        {
            var local = PlayerManager.Instance?.LocalPlayer;
            var hero = local?.OwnerHero;
            if (!loadoutEnabled
                || StageMgr.Instance?.IsInCamp is not true
                || mgr is null
                || local is null
                || !local.IsLocal
                || hero is null
                || hero.Pointer != batch.HeroPointer)
            {
                throw new InvalidOperationException("角色已离开营地或状态变化，灵魂石生成已中止。");
            }

            int remaining = batch.TargetCount - batch.CreatedIds.Count;
            int stepCount = Math.Min(remaining, GemsCreatedPerFrame);
            for (int i = 0; i < stepCount; i++)
            {
                int newHash = CreateSingleGem(mgr, batch);
                batch.CreatedIds.Add(newHash);
            }

            if (batch.CreatedIds.Count >= batch.TargetCount)
            {
                string flushError = TryFlushGemCachesAndSave(mgr, invalidateLoadoutCache);
                var created = batch.CreatedIds.ToArray();
                _pendingBatch = null;
                if (!string.IsNullOrEmpty(flushError))
                {
                    writeResult(new
                    {
                        schema_version = 1,
                        request_id = batch.RequestId,
                        game_pid = processId,
                        state = "error",
                        ok = false,
                        message = FeatureDriver.CleanText($"已生成 {created.Length} 颗灵魂石，但保存/刷新失败：{flushError}", 200),
                        created_ids = created,
                        created_count = created.Length,
                        attempted_ids = batch.AttemptedIds.ToArray(),
                    });
                    return;
                }
                writeResult(new
                {
                    schema_version = 1,
                    request_id = batch.RequestId,
                    game_pid = processId,
                    state = "complete",
                    ok = true,
                    message = $"已在营地生成 {created.Length} 颗灵魂石并保存存档。",
                    created_ids = created,
                    created_count = created.Length,
                });
            }
        }
        catch (Exception ex)
        {
            ReconcileCreatedIds(mgr, batch);
            var partial = batch.CreatedIds.ToArray();
            var attempted = batch.AttemptedIds.ToArray();
            string flushError = null;
            if ((batch.AttemptedMutation || partial.Length > 0) && mgr is not null)
            {
                flushError = TryFlushGemCachesAndSave(mgr, invalidateLoadoutCache);
            }
            _pendingBatch = null;
            string detail = FeatureDriver.CleanText(ex.Message, 140);
            string msg = partial.Length > 0
                ? $"已生成 {partial.Length}/{batch.TargetCount} 颗后中止：{detail}"
                : (batch.AttemptedMutation ? $"写入后校验异常（已尝试刷新保存，请核对背包）：{detail}" : detail);
            if (!string.IsNullOrEmpty(flushError))
            {
                msg = $"{msg}；保存异常：{flushError}";
            }
            writeResult(new
            {
                schema_version = 1,
                request_id = batch.RequestId,
                game_pid = processId,
                state = "error",
                ok = false,
                message = FeatureDriver.CleanText(msg, 200),
                created_ids = partial,
                created_count = partial.Length,
                attempted_ids = attempted,
            });
        }
    }

    internal void FlushOnShutdown(int processId, Action<object> writeResult)
    {
        var batch = _pendingBatch;
        _pendingBatch = null;
        if (batch is null)
        {
            return;
        }
        try
        {
            var mgr = GlobalManager.InscriptionMgr;
            ReconcileCreatedIds(mgr, batch);
            if ((batch.AttemptedMutation || batch.CreatedIds.Count > 0) && mgr is not null)
            {
                TryFlushGemCachesAndSave(mgr, null);
            }
        }
        catch
        {
        }
        try
        {
            var partial = batch.CreatedIds.ToArray();
            string msg = partial.Length > 0
                ? $"游戏退出或插件卸载，已生成 {partial.Length}/{batch.TargetCount} 颗灵魂石。"
                : (batch.AttemptedMutation
                    ? "游戏退出或插件卸载，灵魂石写入状态未完全确认，请重进后核对背包。"
                    : "游戏退出或插件卸载，灵魂石生成已中止。");
            writeResult(new
            {
                schema_version = 1,
                request_id = batch.RequestId,
                game_pid = processId,
                state = "error",
                ok = false,
                message = FeatureDriver.CleanText(msg, 200),
                created_ids = partial,
                created_count = partial.Length,
                attempted_ids = batch.AttemptedIds.ToArray(),
            });
        }
        catch
        {
        }
    }

    internal static object ExecuteDeleteGems(
        FeatureRequest request,
        int processId,
        Action invalidateLoadoutCache)
    {
        var mgr = GlobalManager.InscriptionMgr;
        if (mgr is null)
        {
            throw new InvalidOperationException("灵魂石管理器尚未就绪，请稍后重试。");
        }
        if (request.gem_ids is null || request.gem_ids.Length == 0)
        {
            throw new InvalidOperationException("请先选择要清理的灵魂石。");
        }

        var uniqueIds = new List<int>(Math.Min(request.gem_ids.Length, MaxDeleteIdsPerRequest));
        var seenRequested = new HashSet<int>();
        for (int i = 0; i < request.gem_ids.Length; i++)
        {
            int id = request.gem_ids[i];
            if (seenRequested.Add(id))
            {
                uniqueIds.Add(id);
                if (uniqueIds.Count > MaxDeleteIdsPerRequest)
                {
                    throw new InvalidOperationException($"单次最多清理 {MaxDeleteIdsPerRequest} 颗灵魂石。");
                }
            }
        }

        var owned = mgr.InscriptionGemList;
        var ownedMap = new Dictionary<int, Gem>();
        if (owned is not null)
        {
            int scanLimit = Math.Min(owned.Count, MaxOwnedScanLimit);
            for (int i = 0; i < scanLimit; i++)
            {
                var gem = owned[i];
                if (gem is null || gem.Pointer == IntPtr.Zero || gem.IsEmptyData)
                {
                    continue;
                }
                ownedMap.TryAdd(gem.DataHashID, gem);
            }
        }

        var deletedIds = new List<int>();
        var attemptedIds = new List<int>();
        var skippedProtectedIds = new List<int>();
        var missingIds = new List<int>();
        bool attemptedMutation = false;

        string partialError = null;
        try
        {
            foreach (int id in uniqueIds)
            {
                if (!ownedMap.TryGetValue(id, out var gem))
                {
                    missingIds.Add(id);
                    continue;
                }

                // Strict server-side protection: refuse to remove equipped or favorited gems.
                bool isEquipped;
                bool isFavorite;
                try
                {
                    isEquipped = mgr.GetGemIsEquipInAnyRecord(id);
                    isFavorite = gem.GetIsFavoriteGem();
                }
                catch
                {
                    // Fail closed: treat unreadable protection state as protected.
                    skippedProtectedIds.Add(id);
                    continue;
                }

                if (isEquipped || isFavorite)
                {
                    skippedProtectedIds.Add(id);
                    continue;
                }

                attemptedMutation = true;
                attemptedIds.Add(id);
                mgr.RemoveGem(gem);
                var dict = mgr.InscriptionGemDataDict;
                if (dict is null || !dict.ContainsKey(id))
                {
                    deletedIds.Add(id);
                }
            }
        }
        catch (Exception ex)
        {
            partialError = FeatureDriver.CleanText(ex.Message, 120);
        }

        if (attemptedMutation)
        {
            ReconcileDeletedIds(mgr, attemptedIds, deletedIds);
        }

        string flushError = null;
        if (attemptedMutation || deletedIds.Count > 0)
        {
            flushError = TryFlushGemCachesAndSave(mgr, invalidateLoadoutCache);
        }

        if (!string.IsNullOrEmpty(partialError) || !string.IsNullOrEmpty(flushError))
        {
            string reason = !string.IsNullOrEmpty(partialError) && !string.IsNullOrEmpty(flushError)
                ? $"{partialError}；保存异常：{flushError}"
                : (!string.IsNullOrEmpty(partialError) ? partialError : $"保存/刷新失败：{flushError}");
            string msg = deletedIds.Count > 0
                ? $"已清理 {deletedIds.Count} 颗后中止：{reason}"
                : (attemptedMutation ? $"清理后校验异常（已尝试刷新保存，请核对背包）：{reason}" : reason);
            return new
            {
                schema_version = 1,
                request_id = request.request_id,
                game_pid = processId,
                state = "error",
                ok = false,
                message = FeatureDriver.CleanText(msg, 200),
                deleted_count = deletedIds.Count,
                deleted_ids = deletedIds.ToArray(),
                attempted_ids = attemptedIds.ToArray(),
                skipped_protected_ids = skippedProtectedIds.ToArray(),
                missing_ids = missingIds.ToArray(),
            };
        }

        if (deletedIds.Count > 0)
        {
            string message = skippedProtectedIds.Count > 0
                ? $"已清理 {deletedIds.Count} 颗灵魂石，已自动保护跳过 {skippedProtectedIds.Count} 颗。"
                : $"已清理 {deletedIds.Count} 颗灵魂石并保存存档。";
            if (missingIds.Count > 0)
            {
                message = $"{message}（{missingIds.Count} 颗已不存在）";
            }
            return new
            {
                schema_version = 1,
                request_id = request.request_id,
                game_pid = processId,
                state = "complete",
                ok = true,
                message = FeatureDriver.CleanText(message, 200),
                deleted_count = deletedIds.Count,
                deleted_ids = deletedIds.ToArray(),
                skipped_protected_ids = skippedProtectedIds.ToArray(),
                missing_ids = missingIds.ToArray(),
            };
        }

        if (attemptedMutation)
        {
            return new
            {
                schema_version = 1,
                request_id = request.request_id,
                game_pid = processId,
                state = "error",
                ok = false,
                message = "灵魂石清理未获背包确认，已尝试刷新保存，请在游戏内核对结果。",
                deleted_count = 0,
                deleted_ids = Array.Empty<int>(),
                attempted_ids = attemptedIds.ToArray(),
                skipped_protected_ids = skippedProtectedIds.ToArray(),
                missing_ids = missingIds.ToArray(),
            };
        }

        string rejectMessage = skippedProtectedIds.Count > 0
            ? $"已拦截：{skippedProtectedIds.Count} 颗灵魂石已装备或已收藏，未删除任何灵魂石。"
            : "所选灵魂石已不在当前背包中，请刷新后重试。";
        return new
        {
            schema_version = 1,
            request_id = request.request_id,
            game_pid = processId,
            state = "error",
            ok = false,
            message = FeatureDriver.CleanText(rejectMessage, 200),
            deleted_count = 0,
            deleted_ids = Array.Empty<int>(),
            skipped_protected_ids = skippedProtectedIds.ToArray(),
            missing_ids = missingIds.ToArray(),
        };
    }

    internal static object ExecuteSetGemFavorite(
        FeatureRequest request,
        int processId,
        Action invalidateLoadoutCache)
    {
        var mgr = GlobalManager.InscriptionMgr;
        if (mgr is null)
        {
            throw new InvalidOperationException("灵魂石管理器尚未就绪，请稍后重试。");
        }
        var gem = FindOwnedGemById(mgr, request.gem_id);
        if (gem is null)
        {
            throw new InvalidOperationException("未找到指定灵魂石，请刷新背包后重试。");
        }

        mgr.SetGemFavoriteState(gem, request.favorite, true);
        bool actualFavorite = gem.GetIsFavoriteGem();
        invalidateLoadoutCache();

        if (actualFavorite != request.favorite)
        {
            return new
            {
                schema_version = 1,
                request_id = request.request_id,
                game_pid = processId,
                state = "error",
                ok = false,
                message = "收藏状态写入后校验不一致，请在游戏内核对后重试。",
                gem_id = request.gem_id,
                favorite = actualFavorite,
            };
        }

        return new
        {
            schema_version = 1,
            request_id = request.request_id,
            game_pid = processId,
            state = "complete",
            ok = true,
            message = actualFavorite ? "已收藏该灵魂石（清理时将自动保护）。" : "已取消收藏该灵魂石。",
            gem_id = request.gem_id,
            favorite = actualFavorite,
        };
    }

    private static int CreateSingleGem(InscriptionMgr mgr, PendingCreateBatch batch)
    {
        // Initialize entries BEFORE AddGem so game event listeners / CheckGemTask / coalesced save
        // never observe a half-initialized gem with null MainPowerData.
        var gem = Gem.New();
        if (gem is null || gem.Pointer == IntPtr.Zero)
        {
            throw new InvalidOperationException("游戏未能创建灵魂石实例。");
        }

        if (!string.IsNullOrEmpty(batch.SubPowerType) && batch.SubLevel > 0)
        {
            gem.InitSubEntry(batch.SubLevel, batch.SubPowerType);
        }
        gem.InitMainEntry(batch.MainLevel, batch.MainPowerType);

        int hash = AllocateUniqueHash(mgr);
        var data = gem.GetData();
        if (data is null || data.Pointer == IntPtr.Zero)
        {
            throw new InvalidOperationException("灵魂石数据结构初始化失败。");
        }

        gem._dataHashID = hash;
        data.mHashID = hash;
        gem.__data = data;

        batch.AttemptedMutation = true;
        batch.AttemptedIds.Add(hash);
        mgr.AddGem(gem, data);

        if (!VerifyCreatedGemInDict(mgr, hash, batch.MainPowerType, batch.SubPowerType, out var verifyError))
        {
            throw new InvalidOperationException(verifyError);
        }
        return hash;
    }

    private static bool VerifyCreatedGemInDict(
        InscriptionMgr mgr,
        int hash,
        string mainPowerType,
        string subPowerType,
        out string error)
    {
        error = null;
        var dict = mgr.InscriptionGemDataDict;
        if (dict is null || !dict.ContainsKey(hash))
        {
            error = "灵魂石写入背包校验失败。";
            return false;
        }
        var stored = mgr.GetInscriptionGemData(hash);
        if (stored is null
            || stored.MainPowerData is null
            || !string.Equals(stored.MainPowerData.mPowerType, mainPowerType, StringComparison.Ordinal))
        {
            error = "灵魂石主词条写入校验失败。";
            return false;
        }
        if (!string.IsNullOrEmpty(subPowerType)
            && (stored.SubPowerData is null
                || !string.Equals(stored.SubPowerData.mPowerType, subPowerType, StringComparison.Ordinal)))
        {
            error = "灵魂石副词条写入校验失败。";
            return false;
        }
        return true;
    }

    private static void ReconcileCreatedIds(InscriptionMgr mgr, PendingCreateBatch batch)
    {
        if (mgr is null || batch.AttemptedIds.Count == 0)
        {
            return;
        }
        try
        {
            var confirmed = new HashSet<int>(batch.CreatedIds);
            var dict = mgr.InscriptionGemDataDict;
            if (dict is null)
            {
                return;
            }
            for (int i = 0; i < batch.AttemptedIds.Count; i++)
            {
                int hash = batch.AttemptedIds[i];
                if (confirmed.Contains(hash))
                {
                    continue;
                }
                try
                {
                    if (dict.ContainsKey(hash))
                    {
                        var stored = mgr.GetInscriptionGemData(hash);
                        if (stored?.MainPowerData is not null)
                        {
                            batch.CreatedIds.Add(hash);
                            confirmed.Add(hash);
                        }
                    }
                }
                catch
                {
                }
            }
        }
        catch
        {
        }
    }

    private static void ReconcileDeletedIds(InscriptionMgr mgr, List<int> attemptedIds, List<int> deletedIds)
    {
        if (mgr is null || attemptedIds.Count == 0)
        {
            return;
        }
        try
        {
            var dict = mgr.InscriptionGemDataDict;
            if (dict is null)
            {
                return;
            }
            var confirmed = new HashSet<int>(deletedIds);
            for (int i = 0; i < attemptedIds.Count; i++)
            {
                int id = attemptedIds[i];
                if (confirmed.Contains(id))
                {
                    continue;
                }
                try
                {
                    if (!dict.ContainsKey(id))
                    {
                        deletedIds.Add(id);
                        confirmed.Add(id);
                    }
                }
                catch
                {
                }
            }
        }
        catch
        {
        }
    }

    private static string TryFlushGemCachesAndSave(InscriptionMgr mgr, Action invalidateLoadoutCache)
    {
        try
        {
            FlushGemCachesAndSave(mgr);
            invalidateLoadoutCache?.Invoke();
            return null;
        }
        catch (Exception ex)
        {
            try { invalidateLoadoutCache?.Invoke(); } catch { }
            return FeatureDriver.CleanText(ex.Message, 100);
        }
    }

    private static int AllocateUniqueHash(InscriptionMgr mgr)
    {
        var dict = mgr.InscriptionGemDataDict;
        for (int attempt = 0; attempt < 16; attempt++)
        {
            int candidate = Gem.GetValidHash();
            if (candidate != 0 && (dict is null || !dict.ContainsKey(candidate)))
            {
                return candidate;
            }
        }
        throw new InvalidOperationException("无法分配唯一的灵魂石编号。");
    }

    private static void FlushGemCachesAndSave(InscriptionMgr mgr)
    {
        mgr.ClearGemCache();
        mgr.ClearGemListCache();
        mgr.SaveDataAsync();
    }

    private static GemSkillSheetAsset.GemSkillData FindSkillInSheet(
        Il2CppSystem.Collections.Generic.List<GemSkillSheetAsset.GemSkillData> sheet,
        string powerType)
    {
        int limit = Math.Min(sheet.Count, MaxExportedGemSkills);
        for (int i = 0; i < limit; i++)
        {
            var entry = sheet[i];
            if (entry is not null && string.Equals(entry.powerType?.Trim(), powerType, StringComparison.Ordinal))
            {
                return entry;
            }
        }
        return null;
    }

    private static (string Name, string Intro) ResolveSkillTexts(
        InscriptionMgr mgr,
        BaseInputPlayer inputPlayer,
        GemSkillSheetAsset.GemSkillData item,
        string powerType,
        int maxLevel)
    {
        string resolvedName = "";
        string resolvedIntro = "";
        try
        {
            var powerEntry = mgr.GetGemPowerEntry(powerType, maxLevel);
            if (powerEntry is not null)
            {
                resolvedName = FeatureDriver.CleanText(powerEntry.GetNameText(), 100);
                if (inputPlayer is not null)
                {
                    resolvedIntro = FeatureDriver.CleanText(powerEntry.GetIntroText(inputPlayer, maxLevel), 320);
                }
            }
        }
        catch
        {
        }

        if (string.IsNullOrEmpty(resolvedName))
        {
            try
            {
                if (mgr.TryGetEntryInfoByPowerType(powerType, out _, out var entryName))
                {
                    resolvedName = FeatureDriver.CleanText(entryName, 100);
                }
            }
            catch
            {
            }
        }

        if (string.IsNullOrEmpty(resolvedName))
        {
            resolvedName = FeatureDriver.CleanText(item.skillName, 100);
        }
        if (string.IsNullOrEmpty(resolvedName))
        {
            resolvedName = powerType;
        }
        return (resolvedName, resolvedIntro);
    }

    private static int ResolveGemRare(
        InscriptionMgr mgr,
        Dictionary<string, GemSkillSheetAsset.GemSkillData> skillMap,
        string mainType,
        GemSlotType slotEnum)
    {
        if (!string.IsNullOrEmpty(mainType))
        {
            if (skillMap.TryGetValue(mainType, out var skillData))
            {
                return (int)skillData.skillRare;
            }
            try
            {
                if (mgr.TryGetGemSkillData(mainType, out var lookedUp) && lookedUp is not null)
                {
                    return (int)lookedUp.skillRare;
                }
            }
            catch
            {
            }
        }
        return slotEnum == GemSlotType.Hexagon || slotEnum == GemSlotType.Ancient
            ? (int)GemSkillRare.X
            : (int)GemSkillRare.C;
    }

    private static bool IsAncientSkill(GemSkillSheetAsset.GemSkillData skill)
    {
        return skill.skillRare == GemSkillRare.X
            || skill.slotType == GemSlotType.Hexagon
            || skill.slotType == GemSlotType.Ancient;
    }

    private static int GetNormalMaxLevel()
    {
        try
        {
            int val = Gem.s_MaxLevel;
            return val > 0 ? val : 5;
        }
        catch
        {
            return 5;
        }
    }

    private static int GetSpecialMaxLevel()
    {
        try
        {
            int val = Gem.s_MaxLevel_Special;
            return val > 0 ? val : 1;
        }
        catch
        {
            return 1;
        }
    }

    private static int ComputeSkillMaxLevel(
        GemSkillSheetAsset.GemSkillData skill,
        bool isAncient,
        int normalMax,
        int specialMax)
    {
        int cap = isAncient ? specialMax : normalMax;
        int raw = skill.skillMaxLevel;
        if (raw <= 0)
        {
            return Math.Max(1, cap);
        }
        return Math.Clamp(Math.Min(raw, cap), 1, Math.Max(1, cap));
    }

    internal static string GetSlotLabel(GemSlotType slotType) => (int)slotType switch
    {
        1 => "三角",
        2 => "方形",
        3 => "圆形",
        4 => "六边形",
        10 => "通用",
        50 => "远古",
        _ => slotType.ToString(),
    };

    internal static string GetRareLabel(GemSkillRare rare) => (int)rare switch
    {
        0 => "C",
        1 => "B",
        2 => "A",
        3 => "S",
        10 => "X",
        _ => rare.ToString(),
    };

    internal static string GetWeaponLabel(WeaponType weaponType) => weaponType switch
    {
        WeaponType.Two_Handed_Melee => "大剑",
        WeaponType.Single_Handed_Melee => "单手剑",
        WeaponType.Staff => "法杖",
        WeaponType.Gun => "火枪",
        WeaponType.Dual_Blades => "双刀",
        WeaponType.Bow => "弓箭",
        WeaponType.FistDrill => "涡炉枪",
        WeaponType.PhantomLantern => "提灯",
        WeaponType.Katana => "太刀",
        WeaponType.None => "通用",
        WeaponType.Common => "通用",
        _ => weaponType.ToString(),
    };

    private static int SafeReadInt(Func<int> getter, int fallback)
    {
        try { return getter(); } catch { return fallback; }
    }

    private static bool SafeReadBool(Func<bool> getter, bool fallback)
    {
        try { return getter(); } catch { return fallback; }
    }

    private static string SafeReadText(Func<string> getter, int limit)
    {
        try { return FeatureDriver.CleanText(getter(), limit); } catch { return ""; }
    }

    private sealed class PendingCreateBatch
    {
        public string RequestId = "";
        public IntPtr HeroPointer;
        public string MainPowerType = "";
        public int MainLevel;
        public string SubPowerType = "";
        public int SubLevel;
        public int TargetCount;
        public bool AttemptedMutation;
        public readonly List<int> AttemptedIds = new();
        public readonly List<int> CreatedIds = new();
    }
}
