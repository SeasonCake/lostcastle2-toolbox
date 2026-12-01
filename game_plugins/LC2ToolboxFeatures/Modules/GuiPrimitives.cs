using LC2;
using UnityEngine;

namespace LC2ToolboxFeatures.Modules;

internal static class GuiPrimitives
{
    private static GUIStyle _solidStyle;

    private static GUIStyle SolidStyle
    {
        get
        {
            if (_solidStyle == null)
            {
                _solidStyle = new GUIStyle
                {
                    border = new RectOffset(0, 0, 0, 0),
                    margin = new RectOffset(0, 0, 0, 0),
                    padding = new RectOffset(0, 0, 0, 0),
                    overflow = new RectOffset(0, 0, 0, 0),
                };
                _solidStyle.normal.background = Texture2D.whiteTexture;
            }
            return _solidStyle;
        }
    }

    public static void DrawSolidRect(Rect rect, Color color)
    {
        if (rect.width <= 0f || rect.height <= 0f || color.a <= 0.001f)
        {
            return;
        }
        var prevColor = GUI.color;
        var prevBg = GUI.backgroundColor;
        GUI.color = Color.white;
        GUI.backgroundColor = color;
        SolidStyle.Draw(rect, false, false, false, false);
        GUI.backgroundColor = prevBg;
        GUI.color = prevColor;
    }

    public static void DrawRectOutline(Rect rect, float thickness, Color color)
    {
        DrawSolidRect(new Rect(rect.x, rect.y, rect.width, thickness), color);
        DrawSolidRect(new Rect(rect.x, rect.yMax - thickness, rect.width, thickness), color);
        DrawSolidRect(new Rect(rect.x, rect.y, thickness, rect.height), color);
        DrawSolidRect(new Rect(rect.xMax - thickness, rect.y, thickness, rect.height), color);
    }

    public static void DrawOutlinedLabel(Rect rect, string text, GUIStyle style, Color textColor, Color shadowColor)
    {
        if (string.IsNullOrEmpty(text))
        {
            return;
        }
        var prev = style.normal.textColor;
        style.normal.textColor = shadowColor;
        GUI.Label(new Rect(rect.x + 1f, rect.y + 1f, rect.width, rect.height), text, style);
        style.normal.textColor = textColor;
        GUI.Label(rect, text, style);
        style.normal.textColor = prev;
    }

    public static string FormatCompactHp(float cur, float max)
    {
        return $"{FormatCompactNumber(cur)}/{FormatCompactNumber(max)}";
    }

    public static string FormatCompactNumber(float value)
    {
        if (!float.IsFinite(value) || value < 0f)
        {
            return "0";
        }
        if (value >= 1_000_000f)
        {
            return $"{value / 1_000_000f:0.##}M";
        }
        if (value >= 10_000f)
        {
            return $"{value / 1_000f:0.#}k";
        }
        return Mathf.CeilToInt(value).ToString("N0");
    }

    public static bool IsBlockingUiVisible(bool includePlayerPanel = false, bool includeBossEnter = false)
    {
        try
        {
            var mainMenu = UIRoot.mMainMenuPanel;
            if (mainMenu != null && mainMenu.Pointer != IntPtr.Zero && mainMenu.gameObject.activeInHierarchy)
            {
                return true;
            }
            var loading = UIRoot.mLoadingMaskPanel;
            if (loading != null && loading.Pointer != IntPtr.Zero && loading.gameObject.activeInHierarchy)
            {
                return true;
            }
            if (includePlayerPanel)
            {
                var playerPanel = UIRoot.mUIPlayerPanel;
                if (playerPanel != null && playerPanel.Pointer != IntPtr.Zero && playerPanel.gameObject.activeInHierarchy)
                {
                    return true;
                }
                var uiRoot = UIRoot.Instance;
                if (uiRoot != null && uiRoot.Pointer != IntPtr.Zero
                    && uiRoot.mPauseSettingUI != null && uiRoot.mPauseSettingUI.gameObject.activeInHierarchy)
                {
                    return true;
                }
            }
            var gamePanel = UIRoot.mUIGamePanel;
            if (gamePanel != null && gamePanel.Pointer != IntPtr.Zero)
            {
                if (gamePanel.mGamePauseUI != null && gamePanel.mGamePauseUI.mIsShow)
                {
                    return true;
                }
                if (gamePanel.IsDialogueUIShowing || gamePanel.IsDialogueMaskShow)
                {
                    return true;
                }
                if (includeBossEnter && gamePanel.IsBossEnterShow)
                {
                    return true;
                }
            }
        }
        catch
        {
        }
        return false;
    }
}
