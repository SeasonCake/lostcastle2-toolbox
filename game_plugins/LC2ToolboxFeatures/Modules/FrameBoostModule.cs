using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Rendering.Universal;

namespace LC2ToolboxFeatures.Modules;

internal sealed class FrameBoostModule : IBuiltinModule
{
    public string Name => "frame_boost";

    private bool _capturedOriginals;
    private bool _currentlyApplied;
    private int _origTargetFps;
    private int _origVSyncCount;
    private bool _origSoftParticles;
    private float _origLodBias;

    private UniversalRenderPipelineAsset _capturedUrp;
    private float _origRenderScale = 1f;
    private int _origMsaa = 1;
    private float _origShadowDistance = 50f;
    private bool _origSupportsHdr = true;
    private bool _origSupportsSoftShadows = true;

    private int _lastAppliedFps = int.MinValue;
    private bool _lastAppliedDisableVsync;
    private string _lastAppliedPreset = "";
    private float _enforceTimer;

    private float _smoothedDelta = 1f / 60f;
    private GUIStyle _pillStyle;

    public void OnUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
        var cfg = settings.BuiltinModules.FrameBoost;

        if (unscaledDeltaTime > 0.0001f && unscaledDeltaTime < 0.5f)
        {
            _smoothedDelta = Mathf.Lerp(_smoothedDelta, unscaledDeltaTime, 0.08f);
        }

        if (!cfg.Enabled)
        {
            if (_currentlyApplied)
            {
                RestoreOriginalSettings();
            }
            return;
        }

        if (!_capturedOriginals)
        {
            CaptureOriginalSettings();
        }

        _enforceTimer -= unscaledDeltaTime;
        var configChanged =
            !_currentlyApplied
            || _lastAppliedFps != cfg.TargetFps
            || _lastAppliedDisableVsync != cfg.DisableVsync
            || !string.Equals(_lastAppliedPreset, cfg.QualityPreset, StringComparison.Ordinal);

        if (configChanged || _enforceTimer <= 0f)
        {
            ApplySettings(cfg, applyQuality: configChanged);
            _enforceTimer = 1.0f;
        }
    }

    public void OnLateUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
    }

    public void OnGui(ToolboxSettings settings)
    {
        var cfg = settings.BuiltinModules.FrameBoost;
        if (!cfg.Enabled || !cfg.ShowFpsPill)
        {
            return;
        }
        if (Event.current == null || Event.current.type != EventType.Repaint)
        {
            return;
        }

        _pillStyle ??= new GUIStyle(GUI.skin.label)
        {
            alignment = TextAnchor.MiddleCenter,
            fontSize = 12,
            fontStyle = FontStyle.Bold,
            wordWrap = false,
        };

        var fps = _smoothedDelta > 0.0001f ? Mathf.RoundToInt(1f / _smoothedDelta) : 0;
        var ms = _smoothedDelta * 1000f;
        var text = $"{fps} FPS · {ms:0.0} ms";

        const float pillW = 136f;
        const float pillH = 24f;
        var rect = new Rect(Screen.width - pillW - 14f, 12f, pillW, pillH);

        GuiPrimitives.DrawSolidRect(rect, new Color(0.08f, 0.09f, 0.11f, 0.78f));
        GuiPrimitives.DrawRectOutline(rect, 1f, new Color(0.92f, 0.65f, 0.36f, 0.72f));

        var color = fps >= 90
            ? new Color(0.45f, 0.92f, 0.62f, 0.98f)
            : fps >= 55
                ? new Color(0.98f, 0.92f, 0.72f, 0.98f)
                : new Color(0.98f, 0.48f, 0.42f, 0.98f);
        GuiPrimitives.DrawOutlinedLabel(rect, text, _pillStyle, color, new Color(0f, 0f, 0f, 0.85f));
    }

    public void OnDisableModule()
    {
        if (_currentlyApplied)
        {
            RestoreOriginalSettings();
        }
    }

    private void CaptureOriginalSettings()
    {
        _origTargetFps = Application.targetFrameRate;
        _origVSyncCount = QualitySettings.vSyncCount;
        _origSoftParticles = QualitySettings.softParticles;
        _origLodBias = QualitySettings.lodBias;

        var urp = GetCurrentUrpAsset();
        if (urp != null && urp.Pointer != IntPtr.Zero)
        {
            _capturedUrp = urp;
            _origRenderScale = urp.renderScale;
            _origMsaa = urp.msaaSampleCount;
            _origShadowDistance = urp.shadowDistance;
            _origSupportsHdr = urp.supportsHDR;
            _origSupportsSoftShadows = urp.supportsSoftShadows;
        }
        _capturedOriginals = true;
    }

    private void ApplySettings(FrameBoostConfig cfg, bool applyQuality)
    {
        QualitySettings.vSyncCount = cfg.DisableVsync ? 0 : _origVSyncCount;
        Application.targetFrameRate = cfg.TargetFps <= 0 ? -1 : Mathf.Clamp(cfg.TargetFps, 30, 360);

        if (applyQuality)
        {
            ApplyQualityPreset(cfg.QualityPreset);
        }

        _currentlyApplied = true;
        _lastAppliedFps = cfg.TargetFps;
        _lastAppliedDisableVsync = cfg.DisableVsync;
        _lastAppliedPreset = cfg.QualityPreset;
    }

    private void ApplyQualityPreset(string preset)
    {
        var urp = GetCurrentUrpAsset();
        if (urp != null && urp.Pointer != IntPtr.Zero && _capturedUrp == null)
        {
            _capturedUrp = urp;
            _origRenderScale = urp.renderScale;
            _origMsaa = urp.msaaSampleCount;
            _origShadowDistance = urp.shadowDistance;
            _origSupportsHdr = urp.supportsHDR;
            _origSupportsSoftShadows = urp.supportsSoftShadows;
        }

        switch (preset)
        {
            case "balanced":
                QualitySettings.softParticles = false;
                QualitySettings.lodBias = _origLodBias;
                if (urp != null && urp.Pointer != IntPtr.Zero)
                {
                    urp.renderScale = Mathf.Min(_origRenderScale, 0.90f);
                    urp.msaaSampleCount = Mathf.Min(_origMsaa, 2);
                    urp.shadowDistance = Mathf.Min(_origShadowDistance, 28f);
                    urp.supportsHDR = _origSupportsHdr;
                    urp.supportsSoftShadows = _origSupportsSoftShadows;
                }
                break;

            case "performance":
                QualitySettings.softParticles = false;
                QualitySettings.lodBias = Mathf.Min(_origLodBias, 0.80f);
                if (urp != null && urp.Pointer != IntPtr.Zero)
                {
                    urp.renderScale = Mathf.Min(_origRenderScale, 0.80f);
                    urp.msaaSampleCount = 1;
                    urp.shadowDistance = Mathf.Min(_origShadowDistance, 16f);
                    urp.supportsHDR = false;
                    urp.supportsSoftShadows = false;
                }
                break;

            default:
                RestoreQualityOnly(urp);
                break;
        }
    }

    private void RestoreQualityOnly(UniversalRenderPipelineAsset urp)
    {
        QualitySettings.softParticles = _origSoftParticles;
        QualitySettings.lodBias = _origLodBias;
        var target = (urp != null && urp.Pointer != IntPtr.Zero) ? urp : _capturedUrp;
        if (target != null && target.Pointer != IntPtr.Zero)
        {
            try
            {
                target.renderScale = _origRenderScale;
                target.msaaSampleCount = _origMsaa;
                target.shadowDistance = _origShadowDistance;
                target.supportsHDR = _origSupportsHdr;
                target.supportsSoftShadows = _origSupportsSoftShadows;
            }
            catch
            {
            }
        }
    }

    private void RestoreOriginalSettings()
    {
        if (!_capturedOriginals)
        {
            _currentlyApplied = false;
            return;
        }
        try
        {
            QualitySettings.vSyncCount = _origVSyncCount;
            Application.targetFrameRate = _origTargetFps;
            RestoreQualityOnly(GetCurrentUrpAsset());
        }
        finally
        {
            _currentlyApplied = false;
            _capturedOriginals = false;
            _capturedUrp = null;
            _lastAppliedFps = int.MinValue;
            _lastAppliedPreset = "";
        }
    }

    private static UniversalRenderPipelineAsset GetCurrentUrpAsset()
    {
        try
        {
            var rp = QualitySettings.renderPipeline ?? GraphicsSettings.currentRenderPipeline;
            return rp?.TryCast<UniversalRenderPipelineAsset>();
        }
        catch
        {
            return null;
        }
    }
}
