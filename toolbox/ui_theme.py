"""Warm studio paper surfaces, crisp hairline borders, and WCAG-verified terracotta accents.

Single source of truth for colors, stepped single-DPI typography, cached Tk font
objects (M-04), and unified ttk styling across the Lost Castle 2 Toolbox.
"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
from typing import Any
import weakref


# ---------------------------------------------------------------------------
# Color tokens (all primary foreground/background pairs verified >= 4.5:1 WCAG AA)
# ---------------------------------------------------------------------------

# Core light studio-paper surfaces (legacy exported names preserved)
BG = "#F7F4EE"
SURFACE = "#FFFDF9"
SURFACE_ALT = "#F2EDE4"
SIDEBAR = "#EFEAE0"
SIDEBAR_HOVER = "#E5DDD0"
BORDER = "#DFD6C7"
BORDER_STRONG = "#C9BEA9"

# Ink hierarchy
TEXT = "#2B2621"
TEXT_SECONDARY = "#524A42"
MUTED = "#665D53"

# Brand accent (restrained terracotta; #FFFDF9 on #B95232 = 4.79:1, hover = 6.01:1)
ACCENT = "#B95232"
ACCENT_HOVER = "#A34527"
ACCENT_TEXT = "#FFFDF9"
ACCENT_SOFT = "#F3DFCE"
ACCENT_SOFT_HOVER = "#E9CEB7"
ACCENT_SOFT_TEXT = "#6B2F19"
SELECTION = "#F2DFCE"

# Semantic colors & tinted pill surfaces
GREEN = "#236949"
GREEN_BG = "#E3F2EA"
GREEN_BORDER = "#B6DAC7"

AMBER = "#8B500E"
AMBER_BG = "#FAF0DB"
AMBER_BORDER = "#E5C999"

RED = "#A8322A"
RED_BG = "#FAE7E5"
RED_BORDER = "#E6BBB6"

BLUE = "#2B5B78"
BLUE_BG = "#E5EFF6"
BLUE_BORDER = "#B9D3E3"

GOLD = "#8F502E"
GOLD_BG = "#F7EAE0"

# Combat & vital bars
HP_COLOR = "#B84C3E"
MP_COLOR = "#346C8C"
SHIELD_COLOR = "#536D8A"
SHIELD_BG = "#E6EEF5"

# Disabled controls
DISABLED_BG = "#EFEAE2"
DISABLED_FG = "#9A9186"

# Translucent dark-warm HUD tokens (high readability over dark dungeon gameplay)
HUD_DARK_BG = "#1C2026"
HUD_DARK_SURFACE = "#252B33"
HUD_DARK_SURFACE_ALT = "#2E3540"
HUD_DARK_BORDER = "#3E4754"
HUD_DARK_TEXT = "#F5F0E8"
HUD_DARK_MUTED = "#B2B8C2"
HUD_DARK_ACCENT = "#E08963"
HUD_DARK_SELECTION = "#3A312A"
HUD_DARK_GREEN = "#6AD09D"
HUD_DARK_AMBER = "#F0BA67"
HUD_DARK_RED = "#EB7A70"
HUD_DARK_BLUE = "#78B8DB"
HUD_DARK_SHIELD = "#9AB4D6"

# Unified fallback author string for community/imported MODs without metadata
UNKNOWN_AUTHOR_LABEL = "社区未署名"

# Spacing scale (logical px at 96 DPI)
SPACE_XS = 4
SPACE_SM = 8
SPACE_MD = 12
SPACE_LG = 16
SPACE_XL = 20

RADIUS_SM = 8
RADIUS_MD = 12
RADIUS_LG = 16


# ---------------------------------------------------------------------------
# Typography & single-DPI scaling helpers
# ---------------------------------------------------------------------------

FONT_FAMILY = "Microsoft YaHei UI"
FONT_NUMERIC = "Segoe UI"

# Semantic typography ladder: (family, logical_pt, weight)
FONT_ROLES: dict[str, tuple[str, float, str]] = {
    "app_title": (FONT_FAMILY, 17.5, "bold"),
    "page_title": (FONT_FAMILY, 16.5, "bold"),
    "card_title": (FONT_FAMILY, 13.0, "bold"),
    "section": (FONT_FAMILY, 11.5, "bold"),
    "nav": (FONT_FAMILY, 11.5, "normal"),
    "nav_active": (FONT_FAMILY, 11.5, "bold"),
    "body": (FONT_FAMILY, 11.0, "normal"),
    "body_bold": (FONT_FAMILY, 11.0, "bold"),
    "button": (FONT_FAMILY, 10.5, "bold"),
    "caption": (FONT_FAMILY, 9.5, "normal"),
    "caption_bold": (FONT_FAMILY, 9.5, "bold"),
    "badge": (FONT_FAMILY, 9.0, "bold"),
    "metric_lg": (FONT_NUMERIC, 22.0, "bold"),
    "metric_md": (FONT_NUMERIC, 15.0, "bold"),
    "metric_sm": (FONT_NUMERIC, 11.5, "bold"),
}


def clamp_dpi(dpi: int | float) -> int:
    return max(72, min(384, int(round(dpi))))


def dpi_scale(dpi: int | float = 96) -> float:
    """Return single display density multiplier (1.0 at 96 DPI, 1.5 at 144 DPI)."""
    return clamp_dpi(dpi) / 96.0


def px(logical_px: float, dpi: int | float = 96, scale: float = 1.0) -> int:
    """Convert logical pixels to physical pixels using a single DPI pass."""
    return max(1, round(float(logical_px) * dpi_scale(dpi) * float(scale)))


def pixel_font_size(
    logical_pt: float,
    *,
    dpi: int | float = 96,
    scale: float = 1.0,
    min_px: int = 11,
) -> int:
    """Return a negative Tk pixel size so Tk never double-scales fonts on HiDPI."""
    pixels = round(float(logical_pt) * float(scale) * clamp_dpi(dpi) / 72.0)
    return -max(int(min_px), pixels)


def font_spec(
    role: str = "body",
    *,
    dpi: int | float = 96,
    scale: float = 1.0,
    weight: str | None = None,
    family: str | None = None,
    size_pt: float | None = None,
    slant: str = "roman",
) -> tuple[str, int, str, str]:
    """Return a DPI-scaled pixel font tuple for a semantic UI role."""
    base_family, base_pt, base_weight = FONT_ROLES.get(role, FONT_ROLES["body"])
    resolved_family = family or base_family
    resolved_pt = base_pt if size_pt is None else float(size_pt)
    resolved_weight = weight or base_weight
    return (
        resolved_family,
        pixel_font_size(resolved_pt, dpi=dpi, scale=scale),
        resolved_weight,
        slant,
    )


def theme_dict() -> dict[str, str]:
    """Return all light warm-studio color tokens as a lowercase dictionary."""
    return {
        "bg": BG,
        "surface": SURFACE,
        "surface_alt": SURFACE_ALT,
        "sidebar": SIDEBAR,
        "sidebar_hover": SIDEBAR_HOVER,
        "border": BORDER,
        "border_strong": BORDER_STRONG,
        "text": TEXT,
        "text_secondary": TEXT_SECONDARY,
        "muted": MUTED,
        "accent": ACCENT,
        "accent_hover": ACCENT_HOVER,
        "accent_text": ACCENT_TEXT,
        "accent_soft": ACCENT_SOFT,
        "accent_soft_hover": ACCENT_SOFT_HOVER,
        "accent_soft_text": ACCENT_SOFT_TEXT,
        "selection": SELECTION,
        "green": GREEN,
        "green_bg": GREEN_BG,
        "green_border": GREEN_BORDER,
        "amber": AMBER,
        "amber_bg": AMBER_BG,
        "amber_border": AMBER_BORDER,
        "red": RED,
        "red_bg": RED_BG,
        "red_border": RED_BORDER,
        "blue": BLUE,
        "blue_bg": BLUE_BG,
        "blue_border": BLUE_BORDER,
        "gold": GOLD,
        "gold_bg": GOLD_BG,
        "hp": HP_COLOR,
        "mp": MP_COLOR,
        "shield": SHIELD_COLOR,
        "shield_bg": SHIELD_BG,
        "disabled_bg": DISABLED_BG,
        "disabled_fg": DISABLED_FG,
    }


# ---------------------------------------------------------------------------
# Cached tkfont.Font pool (M-04: prevents per-tick/per-resize Tcl font leaks)
# ---------------------------------------------------------------------------

_FONT_CACHE: weakref.WeakKeyDictionary[
    tk.Misc, dict[tuple[str, int, str, str], tkfont.Font]
] = weakref.WeakKeyDictionary()


def _root_for(widget: tk.Misc) -> tk.Misc:
    root = getattr(widget, "_root", None)
    if callable(root):
        try:
            return root()
        except tk.TclError:
            pass
    try:
        return widget.winfo_toplevel()
    except tk.TclError:
        return widget


def _normalize_font_key(
    root: tk.Misc, font_value: Any
) -> tuple[str, int, str, str]:
    if isinstance(font_value, tkfont.Font):
        return (
            str(font_value.actual("family")),
            int(font_value.cget("size")),
            str(font_value.actual("weight")),
            str(font_value.actual("slant")),
        )
    if isinstance(font_value, (tuple, list)) and len(font_value) >= 2:
        family = str(font_value[0])
        size = int(font_value[1])
        weight = "normal"
        slant = "roman"
        for token in font_value[2:]:
            for part in str(token).split():
                lowered = part.lower()
                if lowered in {"bold", "normal"}:
                    weight = lowered
                elif lowered in {"italic", "roman"}:
                    slant = lowered
        return (family, size, weight, slant)
    temp = tkfont.Font(root=root, font=font_value)
    return (
        str(temp.actual("family")),
        int(temp.cget("size")),
        str(temp.actual("weight")),
        str(temp.actual("slant")),
    )


def get_cached_font(
    widget: tk.Misc,
    font_value: Any = None,
    *,
    family: str | None = None,
    size: int | None = None,
    weight: str = "normal",
    slant: str = "roman",
) -> tkfont.Font:
    """Return a cached tkfont.Font bound to the Tk root (eliminates M-04 font churn)."""
    tk_root = _root_for(widget)
    pool = _FONT_CACHE.get(tk_root)
    if pool is None:
        pool = {}
        _FONT_CACHE[tk_root] = pool
    if family is not None and size is not None:
        key = (str(family), int(size), str(weight), str(slant))
    elif font_value is not None:
        key = _normalize_font_key(tk_root, font_value)
    else:
        key = (FONT_FAMILY, -14, "normal", "roman")
    cached = pool.get(key)
    if cached is not None:
        try:
            cached.metrics("linespace")
            return cached
        except tk.TclError:
            pool.pop(key, None)
    created = tkfont.Font(
        root=tk_root,
        family=key[0],
        size=key[1],
        weight=key[2],
        slant=key[3],
    )
    pool[key] = created
    return created


def measure_text(widget: tk.Misc, text: str, font_value: Any) -> int:
    """Measure single-line text pixel width using the cached font pool."""
    if not text:
        return 0
    return int(get_cached_font(widget, font_value).measure(text))


def truncate_text(
    widget: tk.Misc,
    text: str,
    font_value: Any,
    max_width: int,
    *,
    ellipsis: str = "…",
) -> str:
    """Truncate text cleanly with an ellipsis using binary search on cached font metrics."""
    if not text or max_width <= 0:
        return ""
    font = get_cached_font(widget, font_value)
    if font.measure(text) <= max_width:
        return text
    ellipsis_w = font.measure(ellipsis)
    if ellipsis_w >= max_width:
        return ellipsis
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if font.measure(text[:mid]) + ellipsis_w <= max_width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + ellipsis


def clear_font_cache(widget: tk.Misc | None = None) -> None:
    """Clear cached fonts for a Tk root (or all roots if None)."""
    if widget is None:
        _FONT_CACHE.clear()
    else:
        _FONT_CACHE.pop(_root_for(widget), None)


# ---------------------------------------------------------------------------
# Unified ttk style configuration (single DPI scaling)
# ---------------------------------------------------------------------------

def configure_ttk_styles(
    root: tk.Misc,
    *,
    dpi: int | float = 96,
    scale: float = 1.0,
) -> ttk.Style:
    """Configure consistent warm-studio clam ttk styles using single DPI scaling."""
    density = dpi_scale(dpi)
    effective = max(0.85, float(scale))
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    body_font = font_spec("body", dpi=dpi, scale=effective)
    heading_font = font_spec("caption_bold", dpi=dpi, scale=effective)
    row_height = max(24, round(30 * density * effective))

    style.configure(
        "Toolbox.Treeview",
        background=SURFACE,
        fieldbackground=SURFACE,
        foreground=TEXT,
        rowheight=row_height,
        bordercolor=BORDER,
        lightcolor=BORDER,
        darkcolor=BORDER,
        borderwidth=1,
        font=body_font,
    )
    style.configure(
        "Toolbox.Treeview.Heading",
        background=SURFACE_ALT,
        foreground=TEXT_SECONDARY,
        bordercolor=BORDER,
        relief="flat",
        padding=(px(8, dpi, effective), px(5, dpi, effective)),
        font=heading_font,
    )
    style.map(
        "Toolbox.Treeview",
        background=[("selected", SELECTION)],
        foreground=[("selected", TEXT)],
    )
    style.map(
        "Toolbox.Treeview.Heading",
        background=[("active", SIDEBAR_HOVER)],
    )

    style.configure(
        "TCombobox",
        background=SURFACE_ALT,
        fieldbackground=SURFACE,
        foreground=TEXT,
        arrowcolor=TEXT_SECONDARY,
        bordercolor=BORDER,
        lightcolor=BORDER,
        darkcolor=BORDER,
        padding=(px(6, dpi, effective), px(4, dpi, effective)),
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", SURFACE), ("disabled", DISABLED_BG)],
        foreground=[("readonly", TEXT), ("disabled", DISABLED_FG)],
        bordercolor=[("focus", ACCENT), ("active", BORDER_STRONG)],
        selectbackground=[("readonly", SURFACE)],
        selectforeground=[("readonly", TEXT)],
    )
    style.configure(
        "Toolbox.TCombobox",
        background=SURFACE_ALT,
        fieldbackground=SURFACE,
        foreground=TEXT,
        arrowcolor=TEXT_SECONDARY,
        bordercolor=BORDER,
        lightcolor=BORDER,
        darkcolor=BORDER,
        padding=(px(6, dpi, effective), px(4, dpi, effective)),
    )
    style.map(
        "Toolbox.TCombobox",
        fieldbackground=[("readonly", SURFACE), ("disabled", DISABLED_BG)],
        foreground=[("readonly", TEXT), ("disabled", DISABLED_FG)],
        bordercolor=[("focus", ACCENT), ("active", BORDER_STRONG)],
        selectbackground=[("readonly", SURFACE)],
        selectforeground=[("readonly", TEXT)],
    )

    for orientation in ("Vertical", "Horizontal"):
        for prefix in ("", "Toolbox."):
            style_name = f"{prefix}{orientation}.TScrollbar"
            style.configure(
                style_name,
                background=BORDER,
                troughcolor=SURFACE_ALT,
                bordercolor=SURFACE_ALT,
                lightcolor=BORDER,
                darkcolor=BORDER,
                arrowcolor=MUTED,
                gripcount=0,
                arrowsize=px(10, dpi),
            )
            style.map(
                style_name,
                background=[("active", BORDER_STRONG), ("pressed", MUTED)],
            )

    style.configure(
        "Toolbox.Horizontal.TProgressbar",
        background=ACCENT,
        troughcolor=SURFACE_ALT,
        bordercolor=BORDER,
        lightcolor=ACCENT,
        darkcolor=ACCENT,
    )
    style.configure(
        "Toolbox.Horizontal.TScale",
        background=SURFACE,
        troughcolor=BORDER,
        bordercolor=BORDER,
        lightcolor=ACCENT,
        darkcolor=ACCENT,
    )
    style.configure("TNotebook", background=BG, borderwidth=0)
    style.configure(
        "TNotebook.Tab",
        background=SURFACE_ALT,
        foreground=MUTED,
        bordercolor=BORDER,
        padding=(px(12, dpi, effective), px(6, dpi, effective)),
        font=font_spec("button", dpi=dpi, scale=effective),
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", ACCENT_SOFT), ("active", SURFACE)],
        foreground=[("selected", ACCENT_SOFT_TEXT)],
    )
    try:
        root.winfo_toplevel().option_add("*TCombobox*Listbox.font", body_font)
        root.winfo_toplevel().option_add("*TCombobox*Listbox.background", SURFACE)
        root.winfo_toplevel().option_add("*TCombobox*Listbox.foreground", TEXT)
        root.winfo_toplevel().option_add("*TCombobox*Listbox.selectBackground", SELECTION)
        root.winfo_toplevel().option_add("*TCombobox*Listbox.selectForeground", TEXT)
    except tk.TclError:
        pass
    return style


__all__ = [
    "BG",
    "SURFACE",
    "SURFACE_ALT",
    "SIDEBAR",
    "SIDEBAR_HOVER",
    "BORDER",
    "BORDER_STRONG",
    "TEXT",
    "TEXT_SECONDARY",
    "MUTED",
    "ACCENT",
    "ACCENT_HOVER",
    "ACCENT_TEXT",
    "ACCENT_SOFT",
    "ACCENT_SOFT_HOVER",
    "ACCENT_SOFT_TEXT",
    "SELECTION",
    "GREEN",
    "GREEN_BG",
    "GREEN_BORDER",
    "AMBER",
    "AMBER_BG",
    "AMBER_BORDER",
    "RED",
    "RED_BG",
    "RED_BORDER",
    "BLUE",
    "BLUE_BG",
    "BLUE_BORDER",
    "GOLD",
    "GOLD_BG",
    "HP_COLOR",
    "MP_COLOR",
    "SHIELD_COLOR",
    "SHIELD_BG",
    "DISABLED_BG",
    "DISABLED_FG",
    "HUD_DARK_BG",
    "HUD_DARK_SURFACE",
    "HUD_DARK_SURFACE_ALT",
    "HUD_DARK_BORDER",
    "HUD_DARK_TEXT",
    "HUD_DARK_MUTED",
    "HUD_DARK_ACCENT",
    "HUD_DARK_SELECTION",
    "HUD_DARK_GREEN",
    "HUD_DARK_AMBER",
    "HUD_DARK_RED",
    "HUD_DARK_BLUE",
    "HUD_DARK_SHIELD",
    "UNKNOWN_AUTHOR_LABEL",
    "SPACE_XS",
    "SPACE_SM",
    "SPACE_MD",
    "SPACE_LG",
    "SPACE_XL",
    "RADIUS_SM",
    "RADIUS_MD",
    "RADIUS_LG",
    "FONT_FAMILY",
    "FONT_NUMERIC",
    "FONT_ROLES",
    "clamp_dpi",
    "dpi_scale",
    "px",
    "pixel_font_size",
    "font_spec",
    "theme_dict",
    "get_cached_font",
    "measure_text",
    "truncate_text",
    "clear_font_cache",
    "configure_ttk_styles",
]
