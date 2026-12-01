using LC2;
using UnityEngine;

namespace LC2ToolboxFeatures.Modules;

internal sealed class CinemaModeModule : IBuiltinModule
{
    public string Name => "cinema_mode";

    private sealed class HudBackup
    {
        public GameObject Target;
        public CanvasGroup Group;
        public bool CreatedGroup;
        public float OriginalAlpha;
        public bool OriginalInteractable;
        public bool OriginalBlocksRaycasts;
    }

    private bool _lastModuleEnabled;
    private bool _cinemaActive;
    private float _currentBarProgress;

    private string _cachedHotkeySpec = "";
    private bool _needAlt;
    private bool _needCtrl;
    private bool _needShift;
    private KeyCode _hotkeyKey = KeyCode.M;

    private readonly List<HudBackup> _hiddenHud = new();
    private bool _hudCurrentlyHidden;

    private float _toastTimer;
    private string _toastText = "";
    private GUIStyle _toastStyle;

    public void OnUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
        var cfg = settings.BuiltinModules.CinemaMode;

        if (!cfg.Enabled)
        {
            if (_lastModuleEnabled || _cinemaActive || _hudCurrentlyHidden)
            {
                _cinemaActive = false;
                _currentBarProgress = 0f;
                RestoreHud();
                _toastTimer = 0f;
            }
            _lastModuleEnabled = false;
            return;
        }

        if (!_lastModuleEnabled)
        {
            // Activate immediately when toggled on in Toolbox UI; hotkey can toggle in-game anytime.
            _lastModuleEnabled = true;
            _cinemaActive = true;
        }

        if (!string.Equals(_cachedHotkeySpec, cfg.Hotkey, StringComparison.Ordinal))
        {
            ParseHotkey(cfg.Hotkey);
            _cachedHotkeySpec = cfg.Hotkey;
        }

        if (_toastTimer > 0f)
        {
            _toastTimer = Mathf.Max(0f, _toastTimer - unscaledDeltaTime);
        }

        var pauseOrMenuOpen = IsMenuOrPauseOpen();
        if (Application.isFocused && !pauseOrMenuOpen && WasHotkeyPressed())
        {
            _cinemaActive = !_cinemaActive;
            _toastText = _cinemaActive ? $"电影模式已开启 ({cfg.Hotkey})" : $"电影模式已关闭 ({cfg.Hotkey})";
            _toastTimer = 1.5f;
        }

        var shouldShowBars = _cinemaActive && cfg.Letterbox219 && !pauseOrMenuOpen;
        var targetProgress = shouldShowBars ? 1f : 0f;
        _currentBarProgress = Mathf.MoveTowards(_currentBarProgress, targetProgress, Mathf.Max(0.01f, unscaledDeltaTime) * 4.5f);

        var shouldHideHud = _cinemaActive && cfg.HideHud && !pauseOrMenuOpen;
        if (shouldHideHud && !_hudCurrentlyHidden)
        {
            ApplyHideHud();
        }
        else if (!shouldHideHud && _hudCurrentlyHidden)
        {
            RestoreHud();
        }
    }

    public void OnLateUpdate(ToolboxSettings settings, float unscaledDeltaTime)
    {
    }

    public void OnGui(ToolboxSettings settings)
    {
        var cfg = settings.BuiltinModules.CinemaMode;
        if (!cfg.Enabled)
        {
            return;
        }
        if (Event.current == null || Event.current.type != EventType.Repaint)
        {
            return;
        }

        if (_currentBarProgress > 0.002f)
        {
            var screenW = (float)Screen.width;
            var screenH = (float)Screen.height;
            var targetContentH = screenW * (9f / 21f);
            var fullBarH = Mathf.Max(0f, (screenH - targetContentH) * 0.5f);
            if (fullBarH > 1f)
            {
                var barH = Mathf.Round(fullBarH * _currentBarProgress);
                var black = new Color(0f, 0f, 0f, 0.98f);
                GuiPrimitives.DrawSolidRect(new Rect(0f, 0f, screenW, barH), black);
                GuiPrimitives.DrawSolidRect(new Rect(0f, screenH - barH, screenW, barH), black);
            }
        }

        if (_toastTimer > 0f && !string.IsNullOrEmpty(_toastText))
        {
            _toastStyle ??= new GUIStyle(GUI.skin.label)
            {
                alignment = TextAnchor.MiddleCenter,
                fontSize = 12,
                fontStyle = FontStyle.Bold,
                wordWrap = false,
            };
            const float w = 220f;
            const float h = 26f;
            var rect = new Rect((Screen.width - w) * 0.5f, 80f, w, h);
            var alpha = Mathf.Clamp01(_toastTimer / 0.35f);
            GuiPrimitives.DrawSolidRect(rect, new Color(0.08f, 0.09f, 0.11f, 0.80f * alpha));
            GuiPrimitives.DrawRectOutline(rect, 1f, new Color(0.92f, 0.65f, 0.36f, 0.72f * alpha));
            GuiPrimitives.DrawOutlinedLabel(
                rect,
                _toastText,
                _toastStyle,
                new Color(0.98f, 0.94f, 0.86f, 0.98f * alpha),
                new Color(0f, 0f, 0f, 0.85f * alpha));
        }
    }

    public void OnDisableModule()
    {
        _cinemaActive = false;
        _currentBarProgress = 0f;
        _lastModuleEnabled = false;
        RestoreHud();
    }

    private void ApplyHideHud()
    {
        RestoreHud();
        var gamePanel = UIRoot.mUIGamePanel;
        if (gamePanel == null || gamePanel.Pointer == IntPtr.Zero)
        {
            return;
        }

        var pauseGo = gamePanel.mGamePauseUI?.gameObject;
        var dialogueGo = gamePanel.mDialogueUI?.gameObject;
        var maskGo = gamePanel.mDialogueMaskUI?.gameObject;

        var rootTransform = gamePanel.transform;
        if (rootTransform == null)
        {
            return;
        }

        for (int i = 0; i < rootTransform.childCount; i++)
        {
            var child = rootTransform.GetChild(i);
            if (child == null)
            {
                continue;
            }
            var go = child.gameObject;
            if (go == null || go.Pointer == IntPtr.Zero)
            {
                continue;
            }
            // Never touch pause menu, dialogue UI, or dialogue masks so Esc / NPC interactions always work.
            if (IsSameOrAncestor(go, pauseGo) || IsSameOrAncestor(go, dialogueGo) || IsSameOrAncestor(go, maskGo))
            {
                continue;
            }
            var nameLower = (go.name ?? "").ToLowerInvariant();
            if (nameLower.Contains("pause") || nameLower.Contains("dialog") || nameLower.Contains("setting") || nameLower.Contains("skip"))
            {
                continue;
            }

            var group = go.GetComponent<CanvasGroup>();
            var created = false;
            if (group == null)
            {
                group = go.AddComponent<CanvasGroup>();
                created = true;
            }
            if (group == null)
            {
                continue;
            }

            _hiddenHud.Add(new HudBackup
            {
                Target = go,
                Group = group,
                CreatedGroup = created,
                OriginalAlpha = group.alpha,
                OriginalInteractable = group.interactable,
                OriginalBlocksRaycasts = group.blocksRaycasts,
            });
            group.alpha = 0f;
            group.interactable = false;
            group.blocksRaycasts = false;
        }

        _hudCurrentlyHidden = _hiddenHud.Count > 0;
    }

    private void RestoreHud()
    {
        for (int i = 0; i < _hiddenHud.Count; i++)
        {
            var entry = _hiddenHud[i];
            try
            {
                if (entry.Group != null && entry.Group.Pointer != IntPtr.Zero)
                {
                    entry.Group.alpha = entry.OriginalAlpha;
                    entry.Group.interactable = entry.OriginalInteractable;
                    entry.Group.blocksRaycasts = entry.OriginalBlocksRaycasts;
                }
            }
            catch
            {
            }
        }
        _hiddenHud.Clear();
        _hudCurrentlyHidden = false;
    }

    private static bool IsSameOrAncestor(GameObject candidate, GameObject protectedTarget)
    {
        if (candidate == null || protectedTarget == null || protectedTarget.Pointer == IntPtr.Zero)
        {
            return false;
        }
        if (candidate.Pointer == protectedTarget.Pointer)
        {
            return true;
        }
        var current = protectedTarget.transform;
        while (current != null)
        {
            if (current.gameObject != null && current.gameObject.Pointer == candidate.Pointer)
            {
                return true;
            }
            current = current.parent;
        }
        return false;
    }

    private static bool IsMenuOrPauseOpen() =>
        GuiPrimitives.IsBlockingUiVisible(includePlayerPanel: true, includeBossEnter: false);

    private void ParseHotkey(string spec)
    {
        _needAlt = true;
        _needCtrl = false;
        _needShift = false;
        _hotkeyKey = KeyCode.M;

        if (string.IsNullOrWhiteSpace(spec))
        {
            return;
        }

        var parts = spec.Split('+', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
        if (parts.Length == 0)
        {
            return;
        }

        bool alt = false;
        bool ctrl = false;
        bool shift = false;
        KeyCode key = KeyCode.None;

        foreach (var part in parts)
        {
            var upper = part.ToUpperInvariant();
            if (upper is "ALT" or "MENU")
            {
                alt = true;
            }
            else if (upper is "CTRL" or "CONTROL")
            {
                ctrl = true;
            }
            else if (upper == "SHIFT")
            {
                shift = true;
            }
            else if (TryParseKeyCode(upper, out var parsed))
            {
                key = parsed;
            }
        }

        if (key != KeyCode.None)
        {
            _needAlt = alt;
            _needCtrl = ctrl;
            _needShift = shift;
            _hotkeyKey = key;
        }
    }

    private static bool TryParseKeyCode(string token, out KeyCode key)
    {
        if (token.Length == 1 && token[0] is >= '0' and <= '9')
        {
            return Enum.TryParse("Alpha" + token, ignoreCase: true, out key);
        }
        return Enum.TryParse(token, ignoreCase: true, out key) && key != KeyCode.None;
    }

    private bool WasHotkeyPressed()
    {
        if (!Input.GetKeyDown(_hotkeyKey))
        {
            return false;
        }
        var alt = Input.GetKey(KeyCode.LeftAlt) || Input.GetKey(KeyCode.RightAlt);
        var ctrl = Input.GetKey(KeyCode.LeftControl) || Input.GetKey(KeyCode.RightControl);
        var shift = Input.GetKey(KeyCode.LeftShift) || Input.GetKey(KeyCode.RightShift);
        return alt == _needAlt && ctrl == _needCtrl && shift == _needShift;
    }
}
