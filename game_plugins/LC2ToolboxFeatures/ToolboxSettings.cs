using System.Text.Json;

namespace LC2ToolboxFeatures;

internal sealed class ToolboxSettings
{
    public int SchemaVersion { get; init; } = 2;
    public bool TeamEnabled { get; init; } = false;
    public bool LoadoutEnabled { get; init; } = true;
    public BuiltinModulesSettings BuiltinModules { get; init; } = new();

    public static ToolboxSettings CreateDefault() => new();

    public static ToolboxSettings Parse(string json)
    {
        if (string.IsNullOrWhiteSpace(json))
        {
            return CreateDefault();
        }
        using var doc = JsonDocument.Parse(json);
        var root = doc.RootElement;
        if (root.ValueKind != JsonValueKind.Object)
        {
            return CreateDefault();
        }

        var schemaVersion = ReadInt(root, "schema_version", 1);
        bool teamEnabled;
        if (schemaVersion >= 2)
        {
            teamEnabled = TryReadBool(root, "team_reading_enabled", out var v2Team)
                ? v2Team
                : TryReadBool(root, "team_enabled", out var v1Team) && v1Team;
        }
        else
        {
            teamEnabled = TryReadBool(root, "team_enabled", out var v1Team)
                ? v1Team
                : TryReadBool(root, "team_reading_enabled", out var v2Team) && v2Team;
        }

        var loadoutEnabled = ReadBool(root, "loadout_enabled", true);
        var modules = ParseModules(root);

        return new ToolboxSettings
        {
            SchemaVersion = schemaVersion,
            TeamEnabled = teamEnabled,
            LoadoutEnabled = loadoutEnabled,
            BuiltinModules = modules,
        };
    }

    private static BuiltinModulesSettings ParseModules(JsonElement root)
    {
        if (!root.TryGetProperty("builtin_modules", out var mods) || mods.ValueKind != JsonValueKind.Object)
        {
            return new BuiltinModulesSettings();
        }

        return new BuiltinModulesSettings
        {
            EnemyHpBars = ParseEnemyHpBars(mods),
            FrameBoost = ParseFrameBoost(mods),
            SummonHpOverlay = ParseSummonHpOverlay(mods),
            CameraZoom = ParseCameraZoom(mods),
            CinemaMode = ParseCinemaMode(mods),
        };
    }

    private static EnemyHpBarsConfig ParseEnemyHpBars(JsonElement mods)
    {
        var def = new EnemyHpBarsConfig();
        if (!mods.TryGetProperty("enemy_hp_bars", out var obj) || obj.ValueKind != JsonValueKind.Object)
        {
            return def;
        }

        var sizePreset = ReadString(obj, "size_preset", def.SizePreset).ToLowerInvariant();
        if (sizePreset is not ("compact" or "standard" or "large"))
        {
            sizePreset = def.SizePreset;
        }
        var colorPreset = ReadString(obj, "color_preset", def.ColorPreset).ToLowerInvariant();
        if (colorPreset is not ("crimson" or "emerald" or "amber"))
        {
            colorPreset = def.ColorPreset;
        }

        return new EnemyHpBarsConfig
        {
            Enabled = ReadBool(obj, "enabled", def.Enabled),
            ShowBoss = ReadBool(obj, "show_boss", def.ShowBoss),
            ShowNumbers = ReadBool(obj, "show_numbers", def.ShowNumbers),
            SizePreset = sizePreset,
            ColorPreset = colorPreset,
            YOffset = Math.Clamp(ReadFloat(obj, "y_offset", def.YOffset), -200f, 200f),
        };
    }

    private static FrameBoostConfig ParseFrameBoost(JsonElement mods)
    {
        var def = new FrameBoostConfig();
        if (!mods.TryGetProperty("frame_boost", out var obj) || obj.ValueKind != JsonValueKind.Object)
        {
            return def;
        }

        var qualityPreset = ReadString(obj, "quality_preset", def.QualityPreset).ToLowerInvariant();
        if (qualityPreset is not ("original" or "balanced" or "performance"))
        {
            qualityPreset = def.QualityPreset;
        }
        var targetFps = ReadInt(obj, "target_fps", def.TargetFps);
        if (targetFps < 0)
        {
            targetFps = 0;
        }
        else if (targetFps > 0)
        {
            targetFps = Math.Clamp(targetFps, 30, 360);
        }

        return new FrameBoostConfig
        {
            Enabled = ReadBool(obj, "enabled", def.Enabled),
            TargetFps = targetFps,
            DisableVsync = ReadBool(obj, "disable_vsync", def.DisableVsync),
            QualityPreset = qualityPreset,
            ShowFpsPill = ReadBool(obj, "show_fps_pill", def.ShowFpsPill),
        };
    }

    private static SummonHpOverlayConfig ParseSummonHpOverlay(JsonElement mods)
    {
        var def = new SummonHpOverlayConfig();
        if (!mods.TryGetProperty("summon_hp_overlay", out var obj) || obj.ValueKind != JsonValueKind.Object)
        {
            return def;
        }

        return new SummonHpOverlayConfig
        {
            Enabled = ReadBool(obj, "enabled", def.Enabled),
            AutoYieldHexbody = ReadBool(obj, "auto_yield_hexbody", def.AutoYieldHexbody),
        };
    }

    private static CameraZoomConfig ParseCameraZoom(JsonElement mods)
    {
        var def = new CameraZoomConfig();
        if (!mods.TryGetProperty("camera_zoom", out var obj) || obj.ValueKind != JsonValueKind.Object)
        {
            return def;
        }

        var minScale = Math.Clamp(ReadFloat(obj, "min_scale", def.MinScale), 0.75f, 2.0f);
        var maxScale = Math.Clamp(ReadFloat(obj, "max_scale", def.MaxScale), minScale, 3.5f);
        var defaultScale = Math.Clamp(ReadFloat(obj, "default_scale", def.DefaultScale), minScale, maxScale);

        return new CameraZoomConfig
        {
            Enabled = ReadBool(obj, "enabled", def.Enabled),
            DefaultScale = defaultScale,
            MinScale = minScale,
            MaxScale = maxScale,
        };
    }

    private static CinemaModeConfig ParseCinemaMode(JsonElement mods)
    {
        var def = new CinemaModeConfig();
        if (!mods.TryGetProperty("cinema_mode", out var obj) || obj.ValueKind != JsonValueKind.Object)
        {
            return def;
        }

        var hotkey = ReadString(obj, "hotkey", def.Hotkey);
        if (string.IsNullOrWhiteSpace(hotkey) || hotkey.Length > 32)
        {
            hotkey = def.Hotkey;
        }

        return new CinemaModeConfig
        {
            Enabled = ReadBool(obj, "enabled", def.Enabled),
            Hotkey = hotkey.Trim(),
            Letterbox219 = ReadBool(obj, "letterbox_21_9", def.Letterbox219),
            HideHud = ReadBool(obj, "hide_hud", def.HideHud),
        };
    }

    private static bool TryReadBool(JsonElement obj, string name, out bool value)
    {
        if (obj.TryGetProperty(name, out var prop))
        {
            if (prop.ValueKind == JsonValueKind.True)
            {
                value = true;
                return true;
            }
            if (prop.ValueKind == JsonValueKind.False)
            {
                value = false;
                return true;
            }
        }
        value = false;
        return false;
    }

    private static bool ReadBool(JsonElement obj, string name, bool fallback) =>
        TryReadBool(obj, name, out var value) ? value : fallback;

    private static int ReadInt(JsonElement obj, string name, int fallback)
    {
        if (obj.TryGetProperty(name, out var prop) && prop.ValueKind == JsonValueKind.Number && prop.TryGetInt32(out var val))
        {
            return val;
        }
        return fallback;
    }

    private static float ReadFloat(JsonElement obj, string name, float fallback)
    {
        if (obj.TryGetProperty(name, out var prop) && prop.ValueKind == JsonValueKind.Number && prop.TryGetSingle(out var val) && float.IsFinite(val))
        {
            return val;
        }
        return fallback;
    }

    private static string ReadString(JsonElement obj, string name, string fallback)
    {
        if (obj.TryGetProperty(name, out var prop) && prop.ValueKind == JsonValueKind.String)
        {
            return prop.GetString() ?? fallback;
        }
        return fallback;
    }
}

internal sealed class BuiltinModulesSettings
{
    public EnemyHpBarsConfig EnemyHpBars { get; init; } = new();
    public FrameBoostConfig FrameBoost { get; init; } = new();
    public SummonHpOverlayConfig SummonHpOverlay { get; init; } = new();
    public CameraZoomConfig CameraZoom { get; init; } = new();
    public CinemaModeConfig CinemaMode { get; init; } = new();
}

internal sealed class EnemyHpBarsConfig
{
    public bool Enabled { get; init; } = true;
    public bool ShowBoss { get; init; } = true;
    public bool ShowNumbers { get; init; } = true;
    public string SizePreset { get; init; } = "standard";
    public string ColorPreset { get; init; } = "crimson";
    public float YOffset { get; init; } = 0.0f;
}

internal sealed class FrameBoostConfig
{
    public bool Enabled { get; init; } = false;
    public int TargetFps { get; init; } = 144;
    public bool DisableVsync { get; init; } = true;
    public string QualityPreset { get; init; } = "original";
    public bool ShowFpsPill { get; init; } = false;
}

internal sealed class SummonHpOverlayConfig
{
    public bool Enabled { get; init; } = false;
    public bool AutoYieldHexbody { get; init; } = true;
}

internal sealed class CameraZoomConfig
{
    public bool Enabled { get; init; } = false;
    public float DefaultScale { get; init; } = 1.0f;
    public float MinScale { get; init; } = 1.0f;
    public float MaxScale { get; init; } = 3.0f;
}

internal sealed class CinemaModeConfig
{
    public bool Enabled { get; init; } = false;
    public string Hotkey { get; init; } = "Alt+M";
    public bool Letterbox219 { get; init; } = true;
    public bool HideHud { get; init; } = false;
}
