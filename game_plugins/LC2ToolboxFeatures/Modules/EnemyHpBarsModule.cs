using LC2;
using UnityEngine;

namespace LC2ToolboxFeatures.Modules;

internal sealed class EnemyHpBarsModule : IBuiltinModule
{
    public string Name => "enemy_hp_bars";

    private const float ScanIntervalSeconds = 0.10f;
    private const int MaxTrackedEnemies = 64;

    private readonly List<Monster> _tracked = new(MaxTrackedEnemies);
    private float _scanCooldown;
    private GUIStyle _numberStyle;
    private int _lastFontSize;

    public void OnUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
        var cfg = settings.BuiltinModules.EnemyHpBars;
        if (!cfg.Enabled)
        {
            if (_tracked.Count > 0)
            {
                _tracked.Clear();
            }
            return;
        }

        _scanCooldown -= unscaledDeltaTime;
        if (_scanCooldown > 0f)
        {
            return;
        }
        _scanCooldown = ScanIntervalSeconds;

        RefreshTrackedMonsters(cfg);
    }

    public void OnLateUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
    }

    public void OnGui(ToolboxSettings settings)
    {
        var cfg = settings.BuiltinModules.EnemyHpBars;
        if (!cfg.Enabled || _tracked.Count == 0)
        {
            return;
        }
        if (Event.current == null || Event.current.type != EventType.Repaint)
        {
            return;
        }
        if (IsBlockingUiVisible())
        {
            return;
        }

        var cam = GlobalManager.CamCtrl?.MainCam;
        if (cam == null || cam.Pointer == IntPtr.Zero)
        {
            cam = Camera.main;
        }
        if (cam == null || cam.Pointer == IntPtr.Zero)
        {
            return;
        }

        GetSizing(cfg.SizePreset, out var baseWidth, out var baseHeight, out var fontSize);
        GetColors(cfg.ColorPreset, out var normalFill, out var bossFill);
        EnsureNumberStyle(fontSize);

        var screenW = (float)Screen.width;
        var screenH = (float)Screen.height;
        var worldYOffset = cfg.YOffset * 0.02f;

        for (int i = 0; i < _tracked.Count; i++)
        {
            var monster = _tracked[i];
            if (!IsRenderableEnemy(monster, cfg.ShowBoss, out var curHp, out var maxHp, out var shield, out var isBoss))
            {
                continue;
            }

            var bodyHeight = 1.6f;
            try
            {
                var healthOff = monster.HealthOffsetY;
                if (float.IsFinite(healthOff) && healthOff > 0.25f)
                {
                    bodyHeight = healthOff;
                }
                else
                {
                    var bs = monster.BodySize;
                    if (float.IsFinite(bs.y) && bs.y > 0.25f)
                    {
                        bodyHeight = Mathf.Clamp(bs.y + 0.35f, 0.9f, 4.8f);
                    }
                }
            }
            catch
            {
                bodyHeight = 1.6f;
            }

            Vector3 worldPos;
            try
            {
                worldPos = monster.position + new Vector3(0f, bodyHeight + worldYOffset, 0f);
            }
            catch
            {
                continue;
            }

            var screenPos = cam.WorldToScreenPoint(worldPos);
            if (screenPos.z <= 0.05f)
            {
                continue;
            }

            var guiX = screenPos.x;
            var guiY = screenH - screenPos.y;
            if (guiX < -120f || guiX > screenW + 120f || guiY < -60f || guiY > screenH + 60f)
            {
                continue;
            }

            var barWidth = isBoss ? baseWidth * 1.32f : baseWidth;
            var barHeight = isBoss ? baseHeight + 2f : baseHeight;
            var rect = new Rect(
                Mathf.Round(guiX - barWidth * 0.5f),
                Mathf.Round(guiY - barHeight),
                barWidth,
                barHeight);

            var ratio = Mathf.Clamp01(curHp / maxHp);
            var fillColor = isBoss ? bossFill : normalFill;

            // Shadowed background frame
            var bgRect = new Rect(rect.x - 1f, rect.y - 1f, rect.width + 2f, rect.height + 2f);
            GuiPrimitives.DrawSolidRect(bgRect, new Color(0.05f, 0.05f, 0.07f, 0.82f));
            GuiPrimitives.DrawSolidRect(rect, new Color(0.16f, 0.16f, 0.19f, 0.86f));

            // HP fill
            if (ratio > 0.001f)
            {
                GuiPrimitives.DrawSolidRect(new Rect(rect.x, rect.y, rect.width * ratio, rect.height), fillColor);
            }

            // Optional shield overlay strip along bottom edge
            if (shield > 0.5f)
            {
                var shieldRatio = Mathf.Clamp01(shield / maxHp);
                var shieldH = Mathf.Max(2f, rect.height * 0.3f);
                GuiPrimitives.DrawSolidRect(
                    new Rect(rect.x, rect.yMax - shieldH, rect.width * shieldRatio, shieldH),
                    new Color(0.45f, 0.82f, 0.98f, 0.92f));
            }

            // Subtle border (gold tint for Boss)
            var borderColor = isBoss
                ? new Color(0.96f, 0.78f, 0.32f, 0.92f)
                : new Color(0.08f, 0.08f, 0.10f, 0.90f);
            GuiPrimitives.DrawRectOutline(bgRect, 1f, borderColor);

            if (cfg.ShowNumbers)
            {
                var labelText = shield > 0.5f
                    ? $"{GuiPrimitives.FormatCompactHp(curHp, maxHp)} (+{GuiPrimitives.FormatCompactNumber(shield)})"
                    : GuiPrimitives.FormatCompactHp(curHp, maxHp);
                var textRect = new Rect(rect.x - 44f, rect.y - fontSize - 5f, rect.width + 88f, fontSize + 6f);
                GuiPrimitives.DrawOutlinedLabel(
                    textRect,
                    labelText,
                    _numberStyle,
                    isBoss ? new Color(1f, 0.94f, 0.78f, 0.98f) : new Color(0.97f, 0.97f, 0.98f, 0.95f),
                    new Color(0f, 0f, 0f, 0.88f));
            }
        }
    }

    public void OnDisableModule()
    {
        _tracked.Clear();
    }

    private void RefreshTrackedMonsters(EnemyHpBarsConfig cfg)
    {
        _tracked.Clear();
        var entityMgr = GlobalManager.EntityMgr;
        if (entityMgr == null || entityMgr.Pointer == IntPtr.Zero)
        {
            return;
        }

        var dic = entityMgr.GetEntityDicByType<Monster>();
        var map = dic?._keyToValue;
        if (map == null || map.Count == 0)
        {
            return;
        }

        foreach (var pair in map)
        {
            if (_tracked.Count >= MaxTrackedEnemies)
            {
                break;
            }
            var entity = pair.Value;
            if (entity == null || entity.Pointer == IntPtr.Zero)
            {
                continue;
            }
            var monster = entity.TryCast<Monster>();
            if (monster == null || monster.Pointer == IntPtr.Zero)
            {
                continue;
            }
            if (!IsRenderableEnemy(monster, cfg.ShowBoss, out _, out _, out _, out _))
            {
                continue;
            }
            _tracked.Add(monster);
        }
    }

    private static bool IsRenderableEnemy(
        Monster monster,
        bool showBoss,
        out float curHp,
        out float maxHp,
        out float shield,
        out bool isBoss)
    {
        curHp = 0f;
        maxHp = 0f;
        shield = 0f;
        isBoss = false;

        if (monster == null || monster.Pointer == IntPtr.Zero)
        {
            return false;
        }
        try
        {
            if (!monster.IsActive || !monster.IsAlive || monster.IsDying || monster.IsRealDie || monster.IsHideInScene)
            {
                return false;
            }
            var go = monster.gameObject;
            if (go == null || !go.activeInHierarchy)
            {
                return false;
            }
            // Skip player summons / player-owned allies
            if (monster.mIsSummonCreature || monster.IsPLSummonCreature)
            {
                return false;
            }
            if (monster.OwnerPlayerIncludeMaster != null && !monster.IsTeam_Monster())
            {
                return false;
            }
            var runtime = monster.RuntimeData;
            if (runtime == null || runtime.Pointer == IntPtr.Zero)
            {
                return false;
            }
            if (runtime.IsNotMonster || runtime.IsNotTarget)
            {
                return false;
            }
            if (runtime.CreatureRaceType is CreatureRaceType.SummonCreature or CreatureRaceType.SummonSpirit)
            {
                return false;
            }

            isBoss = runtime.IsBoss;
            if (isBoss && !showBoss)
            {
                return false;
            }

            curHp = runtime.CurHP.GetDecrypted();
            maxHp = runtime.MaxHP.GetDecrypted();
            if (!float.IsFinite(curHp) || !float.IsFinite(maxHp) || maxHp <= 0f || curHp <= 0f)
            {
                return false;
            }
            var rawShield = runtime.CurShield;
            if (float.IsFinite(rawShield) && rawShield > 0f)
            {
                shield = rawShield;
            }
            return true;
        }
        catch
        {
            return false;
        }
    }

    private static bool IsBlockingUiVisible() =>
        GuiPrimitives.IsBlockingUiVisible(includePlayerPanel: false, includeBossEnter: false);

    private void EnsureNumberStyle(int fontSize)
    {
        if (_numberStyle != null && _lastFontSize == fontSize)
        {
            return;
        }
        _numberStyle = new GUIStyle(GUI.skin.label)
        {
            alignment = TextAnchor.LowerCenter,
            fontSize = fontSize,
            fontStyle = FontStyle.Bold,
            wordWrap = false,
            clipping = TextClipping.Overflow,
        };
        _lastFontSize = fontSize;
    }

    private static void GetSizing(string preset, out float width, out float height, out int fontSize)
    {
        switch (preset)
        {
            case "compact":
                width = 52f;
                height = 6f;
                fontSize = 10;
                break;
            case "large":
                width = 88f;
                height = 10f;
                fontSize = 12;
                break;
            default:
                width = 68f;
                height = 8f;
                fontSize = 11;
                break;
        }
    }

    private static void GetColors(string preset, out Color normalFill, out Color bossFill)
    {
        switch (preset)
        {
            case "emerald":
                normalFill = new Color(0.18f, 0.72f, 0.44f, 0.94f);
                bossFill = new Color(0.14f, 0.68f, 0.74f, 0.96f);
                break;
            case "amber":
                normalFill = new Color(0.90f, 0.62f, 0.18f, 0.94f);
                bossFill = new Color(0.88f, 0.44f, 0.16f, 0.96f);
                break;
            default:
                normalFill = new Color(0.86f, 0.26f, 0.26f, 0.94f);
                bossFill = new Color(0.92f, 0.42f, 0.18f, 0.96f);
                break;
        }
    }
}
