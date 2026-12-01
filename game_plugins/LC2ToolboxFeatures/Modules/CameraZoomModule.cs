using LC2;
using UnityEngine;

namespace LC2ToolboxFeatures.Modules;

internal sealed class CameraZoomModule : IBuiltinModule
{
    public string Name => "camera_zoom";

    private float _targetScale = 1.0f;
    private float _appliedScale = 1.0f;
    private float _lastConfigDefault = 1.0f;
    private bool _initializedScale;

    private CameraCtrl _boundCamCtrl;
    private float _savedCustomOffsetZ;
    private bool _hasSavedOffset;
    private float _toastTimer;
    private GUIStyle _toastStyle;

    public void OnUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
        var cfg = settings.BuiltinModules.CameraZoom;
        if (!cfg.Enabled)
        {
            RestoreCamera();
            _initializedScale = false;
            _toastTimer = 0f;
            return;
        }

        if (!_initializedScale || Math.Abs(_lastConfigDefault - cfg.DefaultScale) > 0.001f)
        {
            _targetScale = Mathf.Clamp(cfg.DefaultScale, cfg.MinScale, cfg.MaxScale);
            _lastConfigDefault = cfg.DefaultScale;
            _initializedScale = true;
        }
        else
        {
            _targetScale = Mathf.Clamp(_targetScale, cfg.MinScale, cfg.MaxScale);
        }

        if (_toastTimer > 0f)
        {
            _toastTimer = Mathf.Max(0f, _toastTimer - unscaledDeltaTime);
        }

        if (!Application.isFocused || ShouldYieldCamera())
        {
            return;
        }

        var altHeld = Input.GetKey(KeyCode.LeftAlt) || Input.GetKey(KeyCode.RightAlt);
        if (!altHeld)
        {
            return;
        }

        if (Input.GetKeyDown(KeyCode.L))
        {
            _targetScale = Mathf.Clamp(cfg.DefaultScale, cfg.MinScale, cfg.MaxScale);
            _toastTimer = 1.6f;
            return;
        }

        var scrollY = Input.mouseScrollDelta.y;
        if (Mathf.Abs(scrollY) > 0.01f)
        {
            // Scroll down zooms out (wider view > 100%), scroll up zooms in toward 100%
            var delta = -Mathf.Sign(scrollY) * 0.15f;
            var next = Mathf.Clamp(_targetScale + delta, cfg.MinScale, cfg.MaxScale);
            if (Mathf.Abs(next - _targetScale) > 0.001f)
            {
                _targetScale = (float)Math.Round(next, 2);
                _toastTimer = 1.6f;
            }
        }
    }

    public void OnLateUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
        var cfg = settings.BuiltinModules.CameraZoom;
        if (!cfg.Enabled)
        {
            return;
        }

        var camCtrl = GlobalManager.CamCtrl;
        if (camCtrl == null || camCtrl.Pointer == IntPtr.Zero)
        {
            _boundCamCtrl = null;
            _hasSavedOffset = false;
            return;
        }

        if (_boundCamCtrl == null || _boundCamCtrl.Pointer != camCtrl.Pointer)
        {
            _boundCamCtrl = camCtrl;
            _savedCustomOffsetZ = SafeReadCustomOffsetZ(camCtrl);
            _hasSavedOffset = true;
            _appliedScale = 1.0f;
        }

        var desiredScale = ShouldYieldCamera(camCtrl) ? 1.0f : _targetScale;
        _appliedScale = Mathf.MoveTowards(_appliedScale, desiredScale, Mathf.Max(0.01f, unscaledDeltaTime) * 6.0f);

        ApplyZoomToCameraCtrl(camCtrl, _appliedScale);
    }

    public void OnGui(ToolboxSettings settings)
    {
        var cfg = settings.BuiltinModules.CameraZoom;
        if (!cfg.Enabled || _toastTimer <= 0f)
        {
            return;
        }
        if (Event.current == null || Event.current.type != EventType.Repaint)
        {
            return;
        }

        _toastStyle ??= new GUIStyle(GUI.skin.label)
        {
            alignment = TextAnchor.MiddleCenter,
            fontSize = 12,
            fontStyle = FontStyle.Bold,
            wordWrap = false,
        };

        var pct = Mathf.RoundToInt(_targetScale * 100f);
        var text = $"视距缩放 {pct}% (Alt+滚轮 / Alt+L 重置)";
        const float w = 236f;
        const float h = 26f;
        var rect = new Rect((Screen.width - w) * 0.5f, 48f, w, h);
        var alpha = Mathf.Clamp01(_toastTimer / 0.35f);

        GuiPrimitives.DrawSolidRect(rect, new Color(0.08f, 0.09f, 0.11f, 0.80f * alpha));
        GuiPrimitives.DrawRectOutline(rect, 1f, new Color(0.92f, 0.65f, 0.36f, 0.72f * alpha));
        GuiPrimitives.DrawOutlinedLabel(
            rect,
            text,
            _toastStyle,
            new Color(0.98f, 0.94f, 0.86f, 0.98f * alpha),
            new Color(0f, 0f, 0f, 0.85f * alpha));
    }

    public void OnDisableModule()
    {
        RestoreCamera();
    }

    private void ApplyZoomToCameraCtrl(CameraCtrl camCtrl, float scale)
    {
        if (!_hasSavedOffset)
        {
            return;
        }
        if (Mathf.Abs(scale - 1.0f) < 0.002f)
        {
            camCtrl.SetCameraOffsetZ(_savedCustomOffsetZ);
            return;
        }

        var baseDistance = 18f;
        try
        {
            var defZ = Mathf.Abs(camCtrl._defaultOffsetZ);
            if (float.IsFinite(defZ) && defZ > 2f && defZ < 100f)
            {
                baseDistance = defZ;
            }
        }
        catch
        {
        }

        var sign = -1f;
        try
        {
            var cam = camCtrl.MainCam;
            if (cam != null && cam.Pointer != IntPtr.Zero)
            {
                sign = cam.transform.forward.z >= 0f ? -1f : 1f;
            }
        }
        catch
        {
        }

        var extraOffset = sign * baseDistance * (scale - 1.0f);
        camCtrl.SetCameraOffsetZ(_savedCustomOffsetZ + extraOffset);
    }

    private void RestoreCamera()
    {
        if (_hasSavedOffset && _boundCamCtrl != null && _boundCamCtrl.Pointer != IntPtr.Zero)
        {
            try
            {
                _boundCamCtrl.SetCameraOffsetZ(_savedCustomOffsetZ);
            }
            catch
            {
            }
        }
        _boundCamCtrl = null;
        _hasSavedOffset = false;
        _appliedScale = 1.0f;
    }

    private static float SafeReadCustomOffsetZ(CameraCtrl camCtrl)
    {
        try
        {
            var val = camCtrl.CustomOffsetZ;
            return float.IsFinite(val) ? val : 0f;
        }
        catch
        {
            return 0f;
        }
    }

    private static bool ShouldYieldCamera(CameraCtrl camCtrl = null)
    {
        try
        {
            camCtrl ??= GlobalManager.CamCtrl;
            if (camCtrl != null && camCtrl.Pointer != IntPtr.Zero)
            {
                if (camCtrl.FocusMode != CameraCtrl.CameraFocusMode.FocusOnHeros)
                {
                    return true;
                }
                if (camCtrl._isStartCameraFocus)
                {
                    return true;
                }
            }

            return GuiPrimitives.IsBlockingUiVisible(includePlayerPanel: true, includeBossEnter: true);
        }
        catch
        {
        }
        return false;
    }
}
