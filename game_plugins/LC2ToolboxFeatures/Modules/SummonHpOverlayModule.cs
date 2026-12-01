using BepInEx.Unity.IL2CPP;
using LC2;
using UnityEngine;

namespace LC2ToolboxFeatures.Modules;

internal sealed class SummonHpOverlayModule : IBuiltinModule
{
    public string Name => "summon_hp_overlay";

    private const string HexBodyPluginGuid = "local.lc2.gacha.npctest";
    private const float ScanIntervalSeconds = 0.25f;
    private const int MaxTrackedSummons = 16;

    private sealed class TrackedSummon
    {
        public int EntityId;
        public Creature Creature;
        public string DisplayName;
        public string OwnerTag;
        public bool IsLocalOwner;
        public float CurHp;
        public float MaxHp;
    }

    private readonly Dictionary<int, TrackedSummon> _cache = new(MaxTrackedSummons);
    private readonly List<TrackedSummon> _ordered = new(MaxTrackedSummons);
    private readonly List<int> _staleIds = new(MaxTrackedSummons);
    private float _scanCooldown;

    private bool _hexBodyChecked;
    private bool _hexBodyDetected;
    private float _hexBodyRecheckTimer;

    private Rect _panelRect = new(16f, 180f, 214f, 40f);
    private bool _dragging;
    private Vector2 _dragOffset;

    private GUIStyle _headerStyle;
    private GUIStyle _nameStyle;
    private GUIStyle _hpStyle;

    public void OnUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
        var cfg = settings.BuiltinModules.SummonHpOverlay;
        if (!cfg.Enabled || ShouldYieldToHexBody(cfg, unscaledDeltaTime))
        {
            if (_cache.Count > 0)
            {
                _cache.Clear();
                _ordered.Clear();
            }
            return;
        }

        _scanCooldown -= unscaledDeltaTime;
        if (_scanCooldown > 0f)
        {
            return;
        }
        _scanCooldown = ScanIntervalSeconds;

        RefreshSummonCache();
    }

    public void OnLateUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
    }

    public void OnGui(ToolboxSettings settings)
    {
        var cfg = settings.BuiltinModules.SummonHpOverlay;
        if (!cfg.Enabled || _ordered.Count == 0)
        {
            return;
        }
        if (cfg.AutoYieldHexbody && _hexBodyDetected)
        {
            return;
        }
        if (IsNonCombatOrBlockedUi())
        {
            return;
        }

        EnsureStyles();

        const float headerH = 22f;
        const float rowH = 30f;
        const float pad = 6f;
        var count = Math.Min(_ordered.Count, 8);
        var panelW = _panelRect.width;
        var panelH = headerH + pad + count * rowH + pad;

        _panelRect.height = panelH;
        _panelRect.x = Mathf.Clamp(_panelRect.x, 4f, Mathf.Max(4f, Screen.width - panelW - 4f));
        _panelRect.y = Mathf.Clamp(_panelRect.y, 4f, Mathf.Max(4f, Screen.height - panelH - 4f));

        HandleDragging(new Rect(_panelRect.x, _panelRect.y, panelW, headerH));

        if (Event.current == null || Event.current.type != EventType.Repaint)
        {
            return;
        }

        GuiPrimitives.DrawSolidRect(_panelRect, new Color(0.08f, 0.09f, 0.11f, 0.80f));
        GuiPrimitives.DrawSolidRect(new Rect(_panelRect.x, _panelRect.y, panelW, headerH), new Color(0.14f, 0.15f, 0.19f, 0.90f));
        GuiPrimitives.DrawRectOutline(_panelRect, 1f, new Color(0.86f, 0.64f, 0.36f, 0.55f));

        var title = _ordered.Count > count
            ? $"召唤物 ({_ordered.Count}, 显示前{count})"
            : $"召唤物 ({_ordered.Count})";
        GuiPrimitives.DrawOutlinedLabel(
            new Rect(_panelRect.x + 8f, _panelRect.y + 1f, panelW - 16f, headerH),
            title,
            _headerStyle,
            new Color(0.98f, 0.90f, 0.76f, 0.98f),
            new Color(0f, 0f, 0f, 0.85f));

        var y = _panelRect.y + headerH + pad;
        for (int i = 0; i < count; i++)
        {
            var item = _ordered[i];
            var ratio = item.MaxHp > 0f ? Mathf.Clamp01(item.CurHp / item.MaxHp) : 0f;

            var nameRect = new Rect(_panelRect.x + 8f, y, panelW - 86f, 15f);
            var hpRect = new Rect(_panelRect.x + panelW - 82f, y, 74f, 15f);
            var barRect = new Rect(_panelRect.x + 8f, y + 17f, panelW - 16f, 7f);

            var displayLabel = string.IsNullOrEmpty(item.OwnerTag)
                ? item.DisplayName
                : $"[{item.OwnerTag}] {item.DisplayName}";

            GuiPrimitives.DrawOutlinedLabel(
                nameRect,
                displayLabel,
                _nameStyle,
                item.IsLocalOwner ? new Color(0.96f, 0.97f, 0.98f, 0.96f) : new Color(0.78f, 0.86f, 0.95f, 0.92f),
                new Color(0f, 0f, 0f, 0.85f));

            GuiPrimitives.DrawOutlinedLabel(
                hpRect,
                GuiPrimitives.FormatCompactHp(item.CurHp, item.MaxHp),
                _hpStyle,
                new Color(0.94f, 0.94f, 0.95f, 0.94f),
                new Color(0f, 0f, 0f, 0.85f));

            GuiPrimitives.DrawSolidRect(barRect, new Color(0.18f, 0.19f, 0.22f, 0.90f));
            var barColor = item.IsLocalOwner
                ? new Color(0.24f, 0.76f, 0.56f, 0.95f)
                : new Color(0.32f, 0.66f, 0.88f, 0.95f);
            if (ratio > 0.001f)
            {
                GuiPrimitives.DrawSolidRect(new Rect(barRect.x, barRect.y, barRect.width * ratio, barRect.height), barColor);
            }
            GuiPrimitives.DrawRectOutline(barRect, 1f, new Color(0.05f, 0.05f, 0.07f, 0.85f));

            y += rowH;
        }
    }

    public void OnDisableModule()
    {
        _cache.Clear();
        _ordered.Clear();
        _dragging = false;
    }

    private bool ShouldYieldToHexBody(SummonHpOverlayConfig cfg, float dt)
    {
        if (!cfg.AutoYieldHexbody)
        {
            return false;
        }
        if (!_hexBodyChecked)
        {
            _hexBodyRecheckTimer -= dt;
            if (_hexBodyRecheckTimer <= 0f)
            {
                _hexBodyRecheckTimer = 2.0f;
                try
                {
                    var plugins = IL2CPPChainloader.Instance?.Plugins;
                    if (plugins != null && plugins.Count > 0)
                    {
                        _hexBodyDetected = plugins.ContainsKey(HexBodyPluginGuid);
                        _hexBodyChecked = true;
                    }
                }
                catch
                {
                    _hexBodyDetected = false;
                }
            }
        }
        return _hexBodyDetected;
    }

    private void RefreshSummonCache()
    {
        if (StageMgr.Instance?.IsInCamp is true)
        {
            _cache.Clear();
            _ordered.Clear();
            return;
        }

        // First prune invalid cached summons and refresh HP of surviving ones
        _staleIds.Clear();
        foreach (var kv in _cache)
        {
            if (!TryReadSummon(kv.Value.Creature, out var curHp, out var maxHp))
            {
                _staleIds.Add(kv.Key);
            }
            else
            {
                kv.Value.CurHp = curHp;
                kv.Value.MaxHp = maxHp;
            }
        }
        for (int i = 0; i < _staleIds.Count; i++)
        {
            _cache.Remove(_staleIds[i]);
        }

        // Discover newly spawned summons via EntityMgr's lifecycle dictionary (no FindObjectsOfType)
        var entityMgr = GlobalManager.EntityMgr;
        if (entityMgr != null && entityMgr.Pointer != IntPtr.Zero)
        {
            ScanEntityDictionary(entityMgr.GetEntityDicByType<Creature>());
            ScanEntityDictionary(entityMgr.GetEntityDicByType<Monster>());
        }

        _ordered.Clear();
        foreach (var item in _cache.Values)
        {
            _ordered.Add(item);
        }
        _ordered.Sort((a, b) =>
        {
            var ownerCmp = b.IsLocalOwner.CompareTo(a.IsLocalOwner);
            if (ownerCmp != 0)
            {
                return ownerCmp;
            }
            return a.EntityId.CompareTo(b.EntityId);
        });
    }

    private void ScanEntityDictionary(UniqueDictionary<int, Entity> dic)
    {
        var map = dic?._keyToValue;
        if (map == null || map.Count == 0)
        {
            return;
        }

        var localPlayer = PlayerManager.Instance?.LocalPlayer;
        var localPtr = localPlayer?.Pointer ?? IntPtr.Zero;

        foreach (var pair in map)
        {
            if (_cache.Count >= MaxTrackedSummons)
            {
                break;
            }
            var entity = pair.Value;
            if (entity == null || entity.Pointer == IntPtr.Zero)
            {
                continue;
            }
            var creature = entity.TryCast<Creature>();
            if (creature == null || creature.Pointer == IntPtr.Zero)
            {
                continue;
            }

            int entityId;
            try
            {
                entityId = creature.EntityID;
            }
            catch
            {
                continue;
            }
            if (_cache.ContainsKey(entityId))
            {
                continue;
            }
            if (!IsPlayerSummon(creature, localPtr, out var isLocalOwner, out var ownerTag))
            {
                continue;
            }
            if (!TryReadSummon(creature, out var curHp, out var maxHp))
            {
                continue;
            }

            var displayName = SafeName(creature);
            _cache[entityId] = new TrackedSummon
            {
                EntityId = entityId,
                Creature = creature,
                DisplayName = displayName,
                OwnerTag = ownerTag,
                IsLocalOwner = isLocalOwner,
                CurHp = curHp,
                MaxHp = maxHp,
            };
        }
    }

    private static bool IsPlayerSummon(Creature creature, IntPtr localPtr, out bool isLocalOwner, out string ownerTag)
    {
        isLocalOwner = false;
        ownerTag = "";
        try
        {
            if (creature.TryCast<Hero>() != null)
            {
                return false;
            }
            var runtime = creature.RuntimeData;
            var isSummonFlag = creature.mIsSummonCreature
                || creature.IsPLSummonCreature
                || runtime?.CreatureRaceType is CreatureRaceType.SummonCreature or CreatureRaceType.SummonSpirit;
            if (!isSummonFlag)
            {
                return false;
            }

            var ownerPlayer = creature.OwnerPlayerIncludeMaster ?? creature.Master?.TryCast<Creature>()?.OwnerPlayerIncludeMaster;
            if (ownerPlayer == null || ownerPlayer.Pointer == IntPtr.Zero)
            {
                return false;
            }

            isLocalOwner = localPtr != IntPtr.Zero && ownerPlayer.Pointer == localPtr;
            ownerTag = isLocalOwner ? "" : $"P{ownerPlayer.Index + 1}";
            return true;
        }
        catch
        {
            return false;
        }
    }

    private static bool TryReadSummon(Creature creature, out float curHp, out float maxHp)
    {
        curHp = 0f;
        maxHp = 0f;
        if (creature == null || creature.Pointer == IntPtr.Zero)
        {
            return false;
        }
        try
        {
            if (!creature.IsActive || !creature.IsAlive || creature.IsDying || creature.IsRealDie)
            {
                return false;
            }
            var go = creature.gameObject;
            if (go == null || !go.activeInHierarchy)
            {
                return false;
            }
            var runtime = creature.RuntimeData;
            if (runtime == null || runtime.Pointer == IntPtr.Zero)
            {
                return false;
            }
            curHp = runtime.CurHP.GetDecrypted();
            maxHp = runtime.MaxHP.GetDecrypted();
            return float.IsFinite(curHp) && float.IsFinite(maxHp) && maxHp > 0f && curHp > 0f;
        }
        catch
        {
            return false;
        }
    }

    private static string SafeName(Creature creature)
    {
        try
        {
            var raw = creature.NameText;
            if (!string.IsNullOrWhiteSpace(raw))
            {
                var cleaned = FeatureDriver.CleanText(raw, 28);
                if (!string.IsNullOrWhiteSpace(cleaned))
                {
                    return cleaned;
                }
            }
            var asset = creature.AssetName;
            if (!string.IsNullOrWhiteSpace(asset))
            {
                return FeatureDriver.CleanText(asset, 28);
            }
        }
        catch
        {
        }
        return "召唤物";
    }

    private static bool IsNonCombatOrBlockedUi()
    {
        try
        {
            if (StageMgr.Instance?.IsInCamp is true)
            {
                return true;
            }
            return GuiPrimitives.IsBlockingUiVisible(includePlayerPanel: false, includeBossEnter: false);
        }
        catch
        {
            return false;
        }
    }

    private void HandleDragging(Rect headerRect)
    {
        var ev = Event.current;
        if (ev == null)
        {
            return;
        }
        if (ev.type == EventType.MouseDown && ev.button == 0 && headerRect.Contains(ev.mousePosition))
        {
            _dragging = true;
            _dragOffset = ev.mousePosition - new Vector2(_panelRect.x, _panelRect.y);
            ev.Use();
        }
        else if (ev.type == EventType.MouseUp && ev.button == 0)
        {
            _dragging = false;
        }
        else if (_dragging && ev.type == EventType.MouseDrag)
        {
            _panelRect.x = ev.mousePosition.x - _dragOffset.x;
            _panelRect.y = ev.mousePosition.y - _dragOffset.y;
            ev.Use();
        }
    }

    private void EnsureStyles()
    {
        _headerStyle ??= new GUIStyle(GUI.skin.label)
        {
            alignment = TextAnchor.MiddleLeft,
            fontSize = 11,
            fontStyle = FontStyle.Bold,
            wordWrap = false,
        };
        _nameStyle ??= new GUIStyle(GUI.skin.label)
        {
            alignment = TextAnchor.MiddleLeft,
            fontSize = 11,
            wordWrap = false,
            clipping = TextClipping.Clip,
        };
        _hpStyle ??= new GUIStyle(GUI.skin.label)
        {
            alignment = TextAnchor.MiddleRight,
            fontSize = 10,
            fontStyle = FontStyle.Bold,
            wordWrap = false,
        };
    }
}
