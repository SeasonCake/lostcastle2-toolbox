"""Reusable, dependency-free pure-Tk widgets for the Lost Castle 2 Toolbox.

All widgets honor single-DPI scaling from ``toolbox.ui_theme`` and avoid fixed
character widths that clip CJK labels or cause double-DPI height inflation.
"""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Iterable, Sequence

from .ui_theme import (
    ACCENT,
    ACCENT_HOVER,
    ACCENT_SOFT,
    ACCENT_SOFT_HOVER,
    ACCENT_SOFT_TEXT,
    ACCENT_TEXT,
    AMBER,
    AMBER_BG,
    AMBER_BORDER,
    BG,
    BLUE,
    BLUE_BG,
    BLUE_BORDER,
    BORDER,
    BORDER_STRONG,
    DISABLED_BG,
    DISABLED_FG,
    GREEN,
    GREEN_BG,
    GREEN_BORDER,
    MUTED,
    RADIUS_MD,
    RED,
    RED_BG,
    RED_BORDER,
    SELECTION,
    SIDEBAR,
    SIDEBAR_HOVER,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    TEXT_SECONDARY,
    dpi_scale,
    font_spec,
    px,
    truncate_text,
)
from .windows_windowing import (
    clamp_window_position,
    nearest_monitor_work_area,
    place_tk_window,
    tk_geometry as _windowing_tk_geometry,
    window_dpi,
)


# ---------------------------------------------------------------------------
# Multi-monitor geometry helpers (H-01: safe for negative virtual coordinates)
# ---------------------------------------------------------------------------

def tk_geometry(width: int, height: int, x: int, y: int) -> str:
    """Format a Tk geometry string safely for negative multi-monitor coordinates."""
    return _windowing_tk_geometry(width, height, x, y)


def center_window_over(
    window: tk.Toplevel,
    parent: tk.Misc | None,
    width: int,
    height: int,
) -> tuple[int, int]:
    """Center a toplevel over parent and clamp inside the nearest monitor work area."""
    ref = parent if parent is not None else window
    try:
        ref.update_idletasks()
        ref_x = int(ref.winfo_rootx())
        ref_y = int(ref.winfo_rooty())
        ref_w = max(1, int(ref.winfo_width()))
        ref_h = max(1, int(ref.winfo_height()))
    except tk.TclError:
        ref_x, ref_y = 0, 0
        ref_w = window.winfo_screenwidth()
        ref_h = window.winfo_screenheight()

    work = nearest_monitor_work_area(
        ref_x,
        ref_y,
        ref_w,
        ref_h,
        fallback_width=window.winfo_screenwidth(),
        fallback_height=window.winfo_screenheight(),
    )
    clamped_w = min(max(1, int(width)), max(200, work[2] - work[0] - 24))
    clamped_h = min(max(1, int(height)), max(160, work[3] - work[1] - 48))
    target_x = ref_x + (ref_w - clamped_w) // 2
    target_y = ref_y + (ref_h - clamped_h) // 2
    x, y = clamp_window_position(target_x, target_y, clamped_w, clamped_h, work)
    place_tk_window(window, clamped_w, clamped_h, x, y)
    return x, y


def matches_multi_keyword(query: str, *fields: str) -> bool:
    """Return True when every space-separated keyword matches somewhere in fields."""
    tokens = [token for token in query.strip().casefold().split() if token]
    if not tokens:
        return True
    haystack = "\n".join(part for part in fields if part).casefold()
    return all(token in haystack for token in tokens)


# ---------------------------------------------------------------------------
# RoundedPanel (auto-height by default; zero double-DPI inflation)
# ---------------------------------------------------------------------------

class RoundedPanel(tk.Canvas):
    """Dependency-free rounded card surface with optional accent bar and hover outline."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        fill: str = SURFACE,
        outline: str = BORDER,
        radius: int = RADIUS_MD,
        height: int | None = None,
        content_padx: int = 12,
        content_pady: int = 10,
        accent_bar: str | None = None,
        accent_side: str = "top",
        hover_outline: str | None = None,
    ) -> None:
        try:
            parent_bg = str(parent.cget("bg"))
        except tk.TclError:
            parent_bg = BG
        super().__init__(
            parent,
            bg=parent_bg,
            highlightthickness=0,
            bd=0,
            height=height or 1,
        )
        self._fill = fill
        self._outline = outline
        self._active_outline = outline
        self._hover_outline = hover_outline
        self._radius = max(4, int(radius))
        self._inset = max(4, min(10, self._radius // 2))
        self._auto_height = height is None
        self._accent_bar = accent_bar
        self._accent_side = accent_side
        self._resize_job: str | None = None
        self._destroying = False

        self.content = tk.Frame(
            self,
            bg=fill,
            padx=content_padx,
            pady=content_pady,
        )
        self._content_window = self.create_window(
            self._inset,
            self._inset,
            anchor="nw",
            window=self.content,
            tags=("content",),
        )
        self.bind("<Configure>", self._redraw)
        if self._auto_height:
            self.content.bind("<Configure>", self._resize_to_content)
        if hover_outline is not None:
            self.bind("<Enter>", self._on_enter, add="+")
            self.bind("<Leave>", self._on_leave, add="+")
            self.content.bind("<Enter>", self._on_enter, add="+")
            self.content.bind("<Leave>", self._on_leave, add="+")

    def set_colors(
        self,
        *,
        fill: str | None = None,
        outline: str | None = None,
        accent_bar: str | None = None,
        parent_bg: str | None = None,
    ) -> None:
        if parent_bg is not None:
            super().configure(bg=parent_bg)
        if fill is not None:
            self._fill = fill
            self.content.configure(bg=fill)
        if outline is not None:
            self._outline = outline
            self._active_outline = outline
        if accent_bar is not None:
            self._accent_bar = accent_bar
        self._draw_surface(self.winfo_width(), self.winfo_height())

    def _on_enter(self, _event: Any = None) -> None:
        if self._hover_outline and not self._destroying:
            self._active_outline = self._hover_outline
            self._draw_surface(self.winfo_width(), self.winfo_height())

    def _on_leave(self, _event: Any = None) -> None:
        if self._hover_outline and not self._destroying:
            self._active_outline = self._outline
            self._draw_surface(self.winfo_width(), self.winfo_height())

    def _resize_to_content(self, _event: tk.Event[Any] | None = None) -> None:
        if self._destroying:
            return
        extra_top = 3 if self._accent_bar and self._accent_side == "top" else 0
        target = max(2, self.content.winfo_reqheight() + self._inset * 2 + extra_top)
        try:
            if int(float(self.cget("height"))) != target:
                self.configure(height=target)
        except tk.TclError:
            pass

    def _draw_surface(self, width: int, height: int) -> None:
        if self._destroying or width < 4 or height < 4:
            return
        radius = min(self._radius, width // 2, height // 2)
        self.delete("surface")
        points = (
            radius, 1,
            radius, 1,
            width - radius, 1,
            width - radius, 1,
            width - 1, 1,
            width - 1, radius,
            width - 1, height - radius,
            width - 1, height - 1,
            width - radius, height - 1,
            radius, height - 1,
            1, height - 1,
            1, height - radius,
            1, radius,
            1, 1,
            radius, 1,
        )
        surface = self.create_polygon(
            points,
            smooth=True,
            splinesteps=20,
            fill=self._fill,
            outline=self._active_outline,
            width=1,
            tags=("surface",),
        )
        if self._accent_bar:
            if self._accent_side == "left":
                self.create_line(
                    3,
                    max(radius, 6),
                    3,
                    max(radius + 1, height - max(radius, 6)),
                    fill=self._accent_bar,
                    width=3,
                    capstyle="round",
                    tags=("surface",),
                )
            else:
                self.create_line(
                    max(radius, 8),
                    2,
                    max(radius + 1, width - max(radius, 8)),
                    2,
                    fill=self._accent_bar,
                    width=2,
                    capstyle="round",
                    tags=("surface",),
                )
        self.tag_lower(surface)

    def _redraw(self, event: tk.Event[Any]) -> None:
        if self._destroying:
            return
        width = max(2, int(event.width))
        height = max(2, int(event.height))
        self._draw_surface(width, height)
        extra_left = 4 if self._accent_bar and self._accent_side == "left" else 0
        extra_top = 3 if self._accent_bar and self._accent_side == "top" else 0
        self.coords(self._content_window, self._inset + extra_left, self._inset + extra_top)
        dimensions: dict[str, int] = {
            "width": max(1, width - self._inset * 2 - extra_left),
        }
        if not self._auto_height:
            dimensions["height"] = max(1, height - self._inset * 2 - extra_top)
        self.itemconfigure(self._content_window, **dimensions)
        if self._auto_height and self._resize_job is None:
            self._resize_job = self.after_idle(self._finish_content_resize)

    def _finish_content_resize(self) -> None:
        self._resize_job = None
        self._resize_to_content()

    def destroy(self) -> None:
        self._destroying = True
        if self._resize_job is not None:
            try:
                self.after_cancel(self._resize_job)
            except tk.TclError:
                pass
            self._resize_job = None
        super().destroy()


# ---------------------------------------------------------------------------
# ActionButton (auto-sizing tk.Button subclass — zero CJK clipping!)
# ---------------------------------------------------------------------------

BUTTON_VARIANTS: dict[str, dict[str, str]] = {
    "primary": {
        "bg": ACCENT,
        "hover": ACCENT_HOVER,
        "fg": ACCENT_TEXT,
        "border": ACCENT,
        "disabled_bg": DISABLED_BG,
        "disabled_fg": DISABLED_FG,
    },
    "secondary": {
        "bg": SURFACE_ALT,
        "hover": SIDEBAR_HOVER,
        "fg": TEXT,
        "border": BORDER,
        "disabled_bg": DISABLED_BG,
        "disabled_fg": DISABLED_FG,
    },
    "soft": {
        "bg": ACCENT_SOFT,
        "hover": ACCENT_SOFT_HOVER,
        "fg": ACCENT_SOFT_TEXT,
        "border": ACCENT_SOFT,
        "disabled_bg": DISABLED_BG,
        "disabled_fg": DISABLED_FG,
    },
    "danger": {
        "bg": RED_BG,
        "hover": RED,
        "fg": RED,
        "hover_fg": ACCENT_TEXT,
        "border": RED_BORDER,
        "disabled_bg": DISABLED_BG,
        "disabled_fg": DISABLED_FG,
    },
    "subtle": {
        "bg": SURFACE,
        "hover": SURFACE_ALT,
        "fg": TEXT_SECONDARY,
        "border": BORDER,
        "disabled_bg": SURFACE,
        "disabled_fg": DISABLED_FG,
    },
    "ghost": {
        "bg": BG,
        "hover": SURFACE_ALT,
        "fg": TEXT_SECONDARY,
        "border": BG,
        "disabled_bg": BG,
        "disabled_fg": DISABLED_FG,
    },
    "ok": {
        "bg": GREEN_BG,
        "hover": GREEN_BORDER,
        "fg": GREEN,
        "border": GREEN_BORDER,
        "disabled_bg": DISABLED_BG,
        "disabled_fg": DISABLED_FG,
    },
}


class ActionButton(tk.Button):
    """Auto-width themed tk.Button with crisp hover transitions and variant switching."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], Any] | None = None,
        *,
        variant: str = "secondary",
        compact: bool = False,
        dpi: int | float | None = None,
        scale: float = 1.0,
        width: int = 0,
        font: Any = None,
    ) -> None:
        resolved_dpi = window_dpi(parent) if dpi is None else dpi
        self._variant = variant if variant in BUTTON_VARIANTS else "secondary"
        self._compact = compact
        self._dpi = resolved_dpi
        self._scale = scale
        self._hovered = False
        self._ghost_bg = self._parent_bg(parent)

        palette = self._palette()
        pad_x = px(10 if compact else 14, resolved_dpi, scale)
        pad_y = px(4 if compact else 6, resolved_dpi, scale)
        resolved_font = font or font_spec(
            "caption_bold" if compact else "button",
            dpi=resolved_dpi,
            scale=scale,
        )
        super().__init__(
            parent,
            text=text,
            command=command,
            width=width,
            bg=palette["bg"],
            fg=palette["fg"],
            activebackground=palette["hover"],
            activeforeground=palette.get("hover_fg", palette["fg"]),
            disabledforeground=palette["disabled_fg"],
            relief="flat",
            bd=0,
            highlightthickness=1 if self._variant in {"secondary", "danger", "subtle", "ok"} else 0,
            highlightbackground=palette["border"],
            highlightcolor=ACCENT,
            takefocus=True,
            padx=pad_x,
            pady=pad_y,
            cursor="hand2",
            font=resolved_font,
        )
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")

    @staticmethod
    def _parent_bg(parent: tk.Misc) -> str:
        try:
            return str(parent.cget("bg"))
        except tk.TclError:
            return BG

    def _palette(self) -> dict[str, str]:
        base = dict(BUTTON_VARIANTS.get(self._variant, BUTTON_VARIANTS["secondary"]))
        if self._variant == "ghost":
            base["bg"] = self._ghost_bg
            base["border"] = self._ghost_bg
            base["disabled_bg"] = self._ghost_bg
        return base

    def set_variant(self, variant: str) -> None:
        self._variant = variant if variant in BUTTON_VARIANTS else "secondary"
        self._apply_colors()

    def set_dpi(self, dpi: int | float, scale: float = 1.0) -> None:
        self._dpi = dpi
        self._scale = scale
        super().configure(
            padx=px(10 if self._compact else 14, dpi, scale),
            pady=px(4 if self._compact else 6, dpi, scale),
            font=font_spec("caption_bold" if self._compact else "button", dpi=dpi, scale=scale),
        )

    def _apply_colors(self) -> None:
        palette = self._palette()
        disabled = str(self.cget("state")) == "disabled"
        if disabled:
            bg = palette["disabled_bg"]
            fg = palette["disabled_fg"]
            border = BORDER if self._variant in {"secondary", "danger", "subtle", "ok"} else bg
        elif self._hovered:
            bg = palette["hover"]
            fg = palette.get("hover_fg", palette["fg"])
            border = palette["hover"] if self._variant == "danger" else palette["border"]
        else:
            bg = palette["bg"]
            fg = palette["fg"]
            border = palette["border"]
        super().configure(
            bg=bg,
            fg=fg,
            activebackground=palette["hover"],
            activeforeground=palette.get("hover_fg", palette["fg"]),
            highlightthickness=1 if self._variant in {"secondary", "danger", "subtle", "ok"} else 0,
            highlightbackground=border,
            cursor="arrow" if disabled else "hand2",
        )

    def configure(self, cnf: Any = None, **kw: Any) -> Any:
        result = super().configure(cnf, **kw)
        if "state" in kw or (isinstance(cnf, dict) and "state" in cnf):
            self._apply_colors()
        return result

    config = configure

    def _on_enter(self, _event: Any = None) -> None:
        self._hovered = True
        self._apply_colors()

    def _on_leave(self, _event: Any = None) -> None:
        self._hovered = False
        self._apply_colors()


# ---------------------------------------------------------------------------
# StatusPill (semantic tinted status & hotkey badge)
# ---------------------------------------------------------------------------

PILL_KINDS: dict[str, tuple[str, str, str]] = {
    "ok": (GREEN_BG, GREEN, GREEN_BORDER),
    "warn": (AMBER_BG, AMBER, AMBER_BORDER),
    "error": (RED_BG, RED, RED_BORDER),
    "conflict": (RED_BG, RED, RED),
    "info": (BLUE_BG, BLUE, BLUE_BORDER),
    "accent": (ACCENT_SOFT, ACCENT_SOFT_TEXT, ACCENT_SOFT_HOVER),
    "neutral": (SURFACE_ALT, MUTED, BORDER),
}


class StatusPill(tk.Label):
    """Tinted inline status/hotkey/compatibility badge."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str = "",
        *,
        kind: str = "neutral",
        dpi: int | float | None = None,
        scale: float = 1.0,
        font: Any = None,
    ) -> None:
        resolved_dpi = window_dpi(parent) if dpi is None else dpi
        bg, fg, border = PILL_KINDS.get(kind, PILL_KINDS["neutral"])
        super().__init__(
            parent,
            text=text,
            bg=bg,
            fg=fg,
            highlightthickness=1,
            highlightbackground=border,
            highlightcolor=border,
            padx=px(8, resolved_dpi, scale),
            pady=px(2, resolved_dpi, scale),
            font=font or font_spec("badge", dpi=resolved_dpi, scale=scale),
        )
        self._kind = kind

    def set_status(self, text: str, kind: str | None = None) -> None:
        if kind is not None:
            self._kind = kind
        bg, fg, border = PILL_KINDS.get(self._kind, PILL_KINDS["neutral"])
        self.configure(
            text=text,
            bg=bg,
            fg=fg,
            highlightbackground=border,
            highlightcolor=border,
        )


# ---------------------------------------------------------------------------
# ToggleSwitch (pure-Tk pill switch — eliminates orange unchecked checkboxes!)
# ---------------------------------------------------------------------------

class ToggleSwitch(tk.Canvas):
    """Pure-Tk pill toggle switch with unmistakable ON/OFF visual affordance."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        value: bool = False,
        variable: tk.BooleanVar | None = None,
        command: Callable[[bool], Any] | None = None,
        dpi: int | float | None = None,
        scale: float = 1.0,
        active_color: str = GREEN,
        inactive_color: str = BORDER_STRONG,
        knob_color: str = SURFACE,
        state: str = "normal",
    ) -> None:
        resolved_dpi = window_dpi(parent) if dpi is None else dpi
        try:
            parent_bg = str(parent.cget("bg"))
        except tk.TclError:
            parent_bg = SURFACE
        self._dpi = resolved_dpi
        self._scale = scale
        self._active_color = active_color
        self._inactive_color = inactive_color
        self._knob_color = knob_color
        self._command = command
        self._variable = variable
        self._state = state
        self._value = bool(variable.get()) if variable is not None else bool(value)
        self._trace_id: str | None = None
        self._syncing_var = False

        w = px(40, resolved_dpi, scale)
        h = px(22, resolved_dpi, scale)
        super().__init__(
            parent,
            width=w,
            height=h,
            bg=parent_bg,
            bd=0,
            highlightthickness=0,
            takefocus=True,
            cursor="hand2" if state == "normal" else "arrow",
        )
        self.bind("<Button-1>", self._on_click)
        self.bind("<space>", self._on_click)
        self.bind("<Return>", self._on_click)
        self.bind("<Configure>", lambda _e: self._draw())
        if self._variable is not None:
            self._trace_id = self._variable.trace_add("write", self._on_var_changed)
        self._draw()

    def get(self) -> bool:
        return self._value

    def set(self, value: bool, *, notify: bool = False) -> None:
        next_val = bool(value)
        if next_val == self._value:
            self._draw()
            return
        self._value = next_val
        if self._variable is not None and not self._syncing_var:
            self._syncing_var = True
            try:
                if bool(self._variable.get()) != next_val:
                    self._variable.set(next_val)
            finally:
                self._syncing_var = False
        self._draw()
        if notify and self._command is not None:
            self._command(self._value)

    def toggle(self) -> None:
        if self._state == "disabled":
            return
        self.set(not self._value, notify=True)

    def set_state(self, state: str) -> None:
        self._state = "disabled" if state == "disabled" else "normal"
        super().configure(cursor="arrow" if self._state == "disabled" else "hand2")
        self._draw()

    def set_dpi(self, dpi: int | float, scale: float = 1.0) -> None:
        self._dpi = dpi
        self._scale = scale
        super().configure(width=px(40, dpi, scale), height=px(22, dpi, scale))
        self._draw()

    def _on_var_changed(self, *_args: Any) -> None:
        if self._syncing_var or self._variable is None:
            return
        self._value = bool(self._variable.get())
        self._draw()

    def _on_click(self, _event: Any = None) -> str:
        self.toggle()
        return "break"

    def _draw(self) -> None:
        try:
            w = max(20, int(float(self.cget("width"))))
            h = max(12, int(float(self.cget("height"))))
        except tk.TclError:
            return
        self.delete("all")
        r = h / 2.0
        disabled = self._state == "disabled"
        track = (
            DISABLED_BG
            if disabled
            else (self._active_color if self._value else self._inactive_color)
        )
        # Pill track
        self.create_oval(1, 1, h - 1, h - 1, fill=track, outline=track)
        self.create_oval(w - h + 1, 1, w - 1, h - 1, fill=track, outline=track)
        self.create_rectangle(r, 1, w - r, h - 1, fill=track, outline=track)
        # Knob
        pad = max(2, round(h * 0.14))
        knob_d = max(6, h - pad * 2)
        knob_x = (w - pad - knob_d) if self._value else pad
        knob_fill = DISABLED_FG if disabled else self._knob_color
        self.create_oval(
            knob_x,
            pad,
            knob_x + knob_d,
            pad + knob_d,
            fill=knob_fill,
            outline="",
        )

    def destroy(self) -> None:
        if self._variable is not None and self._trace_id is not None:
            try:
                self._variable.trace_remove("write", self._trace_id)
            except tk.TclError:
                pass
            self._trace_id = None
        super().destroy()


# ---------------------------------------------------------------------------
# SegmentedControl (replaces harsh clam ttk.Notebook & unhighlighted presets)
# ---------------------------------------------------------------------------

class SegmentedControl(tk.Frame):
    """Warm-studio segmented pill bar for tabs, view modes, and exclusive presets."""

    def __init__(
        self,
        parent: tk.Misc,
        options: Sequence[tuple[str, str]],
        *,
        value: str | None = None,
        command: Callable[[str], Any] | None = None,
        dpi: int | float | None = None,
        scale: float = 1.0,
        compact: bool = False,
        uniform: bool = False,
    ) -> None:
        resolved_dpi = window_dpi(parent) if dpi is None else dpi
        super().__init__(
            parent,
            bg=SURFACE_ALT,
            highlightthickness=1,
            highlightbackground=BORDER,
            padx=px(3, resolved_dpi, scale),
            pady=px(3, resolved_dpi, scale),
        )
        self._dpi = resolved_dpi
        self._scale = scale
        self._compact = compact
        self._uniform = uniform
        self._command = command
        self._items: list[tuple[str, str]] = []
        self._value: str = ""
        self.buttons: dict[str, tk.Button] = {}
        self.set_options(options, selected=value)

    def set_options(
        self,
        options: Sequence[tuple[str, str]],
        *,
        selected: str | None = None,
    ) -> None:
        for child in self.winfo_children():
            child.destroy()
        self.buttons.clear()
        self._items = [(str(k), str(label)) for k, label in options]
        keys = [k for k, _ in self._items]
        if selected in keys:
            self._value = str(selected)
        elif self._value not in keys:
            self._value = keys[0] if keys else ""

        pad_x = px(10 if self._compact else 14, self._dpi, self._scale)
        pad_y = px(4 if self._compact else 6, self._dpi, self._scale)
        for idx, (key, label) in enumerate(self._items):
            if self._uniform:
                self.columnconfigure(idx, weight=1, uniform="seg")
            btn = tk.Button(
                self,
                text=label,
                command=lambda k=key: self.set(k, notify=True),
                relief="flat",
                bd=0,
                highlightthickness=0,
                padx=pad_x,
                pady=pad_y,
                cursor="hand2",
                takefocus=True,
            )
            if self._uniform:
                btn.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 2, 0))
            else:
                btn.pack(side="left", padx=(0 if idx == 0 else 2, 0))
            self.buttons[key] = btn
        self._apply_styles()

    def get(self) -> str:
        return self._value

    def set(self, key: str, *, notify: bool = False) -> None:
        if key not in self.buttons:
            return
        changed = key != self._value
        self._value = key
        self._apply_styles()
        if notify and changed and self._command is not None:
            self._command(key)

    def select(self, index_or_key: int | str) -> None:
        """Notebook-compatible tab selector by index or key."""
        if isinstance(index_or_key, int):
            if 0 <= index_or_key < len(self._items):
                self.set(self._items[index_or_key][0], notify=True)
        else:
            self.set(str(index_or_key), notify=True)

    def set_dpi(self, dpi: int | float, scale: float = 1.0) -> None:
        self._dpi = dpi
        self._scale = scale
        pad_x = px(10 if self._compact else 14, dpi, scale)
        pad_y = px(4 if self._compact else 6, dpi, scale)
        for btn in self.buttons.values():
            btn.configure(padx=pad_x, pady=pad_y)
        self._apply_styles()

    def _apply_styles(self) -> None:
        active_font = font_spec(
            "caption_bold" if self._compact else "button",
            dpi=self._dpi,
            scale=self._scale,
        )
        idle_font = font_spec(
            "caption" if self._compact else "body",
            dpi=self._dpi,
            scale=self._scale,
        )
        for key, btn in self.buttons.items():
            selected = key == self._value
            btn.configure(
                bg=ACCENT_SOFT if selected else SURFACE_ALT,
                fg=ACCENT_SOFT_TEXT if selected else MUTED,
                activebackground=ACCENT_SOFT_HOVER if selected else SIDEBAR_HOVER,
                activeforeground=ACCENT_SOFT_TEXT if selected else TEXT,
                font=active_font if selected else idle_font,
            )


# ---------------------------------------------------------------------------
# SearchInput (bordered clearable multi-keyword search well)
# ---------------------------------------------------------------------------

class SearchInput(tk.Frame):
    """Styled search input with leading icon, placeholder text, and inline clear button."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        variable: tk.StringVar | None = None,
        placeholder: str = "搜索…（支持空格多关键词）",
        on_change: Callable[[str], Any] | None = None,
        dpi: int | float | None = None,
        scale: float = 1.0,
    ) -> None:
        resolved_dpi = window_dpi(parent) if dpi is None else dpi
        super().__init__(
            parent,
            bg=SURFACE,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            padx=px(8, resolved_dpi, scale),
            pady=px(3, resolved_dpi, scale),
        )
        self._dpi = resolved_dpi
        self._scale = scale
        self._placeholder = placeholder
        self._on_change = on_change
        self.var = variable if variable is not None else tk.StringVar(value="")
        self._trace_id: str | None = None

        self._icon = tk.Label(
            self,
            text="⌕",
            bg=SURFACE,
            fg=MUTED,
            font=font_spec("body", dpi=resolved_dpi, scale=scale),
        )
        self._icon.pack(side="left", padx=(0, px(4, resolved_dpi, scale)))

        self._clear_btn = tk.Button(
            self,
            text="×",
            command=self.clear,
            bg=SURFACE,
            fg=MUTED,
            activebackground=SURFACE_ALT,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=px(4, resolved_dpi, scale),
            pady=0,
            cursor="hand2",
            font=font_spec("body_bold", dpi=resolved_dpi, scale=scale),
        )

        self.entry = tk.Entry(
            self,
            textvariable=self.var,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            selectbackground=SELECTION,
            selectforeground=TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=font_spec("body", dpi=resolved_dpi, scale=scale),
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=px(2, resolved_dpi, scale))

        self._placeholder_label = tk.Label(
            self.entry,
            text=placeholder,
            bg=SURFACE,
            fg=DISABLED_FG,
            anchor="w",
            font=font_spec("caption", dpi=resolved_dpi, scale=scale),
            cursor="xterm",
        )
        self._placeholder_label.bind("<Button-1>", lambda _e: self.focus_input())

        self.entry.bind("<FocusIn>", self._on_focus_in, add="+")
        self.entry.bind("<FocusOut>", self._on_focus_out, add="+")
        self.entry.bind("<Escape>", lambda _e: self.clear())
        self._trace_id = self.var.trace_add("write", self._handle_change)
        self._sync_chrome()

    def get(self) -> str:
        return str(self.var.get())

    def clear(self) -> None:
        if self.var.get():
            self.var.set("")
        self.focus_input()

    def focus_input(self) -> None:
        self.entry.focus_set()

    def set_dpi(self, dpi: int | float, scale: float = 1.0) -> None:
        self._dpi = dpi
        self._scale = scale
        self._icon.configure(font=font_spec("body", dpi=dpi, scale=scale))
        self.entry.configure(font=font_spec("body", dpi=dpi, scale=scale))
        self._placeholder_label.configure(font=font_spec("caption", dpi=dpi, scale=scale))
        self._clear_btn.configure(font=font_spec("body_bold", dpi=dpi, scale=scale))

    def _on_focus_in(self, _event: Any = None) -> None:
        self.configure(highlightbackground=ACCENT)

    def _on_focus_out(self, _event: Any = None) -> None:
        self.configure(highlightbackground=BORDER)

    def _handle_change(self, *_args: Any) -> None:
        self._sync_chrome()
        if self._on_change is not None:
            self._on_change(self.get())

    def _sync_chrome(self) -> None:
        has_text = bool(self.var.get())
        if has_text:
            self._placeholder_label.place_forget()
            if not self._clear_btn.winfo_manager():
                self._clear_btn.pack(side="right", padx=(px(4, self._dpi, self._scale), 0))
        else:
            if self._clear_btn.winfo_manager():
                self._clear_btn.pack_forget()
            self._placeholder_label.place(relx=0.0, rely=0.5, anchor="w", x=2)

    def destroy(self) -> None:
        if self._trace_id is not None:
            try:
                self.var.trace_remove("write", self._trace_id)
            except tk.TclError:
                pass
            self._trace_id = None
        super().destroy()


# ---------------------------------------------------------------------------
# CollapsibleGroup (Codex-style sidebar groups & detail accordions)
# ---------------------------------------------------------------------------

class CollapsibleGroup(tk.Frame):
    """Collapsible section with chevron header, optional badge, and smooth body toggle."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        *,
        expanded: bool = True,
        bg: str | None = None,
        hover_bg: str | None = None,
        fg: str = MUTED,
        badge: str = "",
        on_toggle: Callable[[bool], Any] | None = None,
        dpi: int | float | None = None,
        scale: float = 1.0,
    ) -> None:
        resolved_bg = bg if bg is not None else self._parent_bg(parent)
        resolved_dpi = window_dpi(parent) if dpi is None else dpi
        super().__init__(parent, bg=resolved_bg)
        self._bg = resolved_bg
        self._hover_bg = hover_bg or (SIDEBAR_HOVER if resolved_bg == SIDEBAR else SURFACE_ALT)
        self._title = title
        self._on_toggle = on_toggle
        self.expanded = bool(expanded)

        self.header = tk.Frame(self, bg=resolved_bg, cursor="hand2")
        self.header.pack(fill="x")

        self.chevron = tk.Label(
            self.header,
            text="▾" if self.expanded else "▸",
            bg=resolved_bg,
            fg=fg,
            font=font_spec("badge", dpi=resolved_dpi, scale=scale),
            cursor="hand2",
        )
        self.chevron.pack(side="left", padx=(px(4, resolved_dpi, scale), px(4, resolved_dpi, scale)))

        self.title_label = tk.Label(
            self.header,
            text=title,
            bg=resolved_bg,
            fg=fg,
            anchor="w",
            font=font_spec("badge", dpi=resolved_dpi, scale=scale),
            cursor="hand2",
        )
        self.title_label.pack(side="left", fill="x", expand=True, pady=px(4, resolved_dpi, scale))

        self.badge_label = tk.Label(
            self.header,
            text=badge,
            bg=resolved_bg,
            fg=MUTED,
            font=font_spec("badge", dpi=resolved_dpi, scale=scale),
            cursor="hand2",
        )
        if badge:
            self.badge_label.pack(side="right", padx=px(4, resolved_dpi, scale))

        for widget in (self.header, self.chevron, self.title_label, self.badge_label):
            widget.bind("<Button-1>", lambda _e: self.toggle(), add="+")
            widget.bind("<Enter>", self._on_enter, add="+")
            widget.bind("<Leave>", self._on_leave, add="+")

        self.body = tk.Frame(self, bg=resolved_bg)
        if self.expanded:
            self.body.pack(fill="x")

    @staticmethod
    def _parent_bg(parent: tk.Misc) -> str:
        try:
            return str(parent.cget("bg"))
        except tk.TclError:
            return BG

    def _on_enter(self, _event: Any = None) -> None:
        for widget in (self.header, self.chevron, self.title_label, self.badge_label):
            widget.configure(bg=self._hover_bg)

    def _on_leave(self, _event: Any = None) -> None:
        for widget in (self.header, self.chevron, self.title_label, self.badge_label):
            widget.configure(bg=self._bg)

    def set_badge(self, text: str) -> None:
        self.badge_label.configure(text=text)
        if text and not self.badge_label.winfo_manager():
            self.badge_label.pack(side="right", padx=4)
        elif not text and self.badge_label.winfo_manager():
            self.badge_label.pack_forget()

    def set_expanded(self, expanded: bool, *, notify: bool = False) -> None:
        next_state = bool(expanded)
        if next_state == self.expanded:
            return
        self.expanded = next_state
        self.chevron.configure(text="▾" if self.expanded else "▸")
        if self.expanded:
            self.body.pack(fill="x")
        else:
            self.body.pack_forget()
        if notify and self._on_toggle is not None:
            self._on_toggle(self.expanded)

    def toggle(self) -> None:
        self.set_expanded(not self.expanded, notify=True)


# ---------------------------------------------------------------------------
# Tooltip (multi-monitor safe hover tip + custom rich/QR popup support)
# ---------------------------------------------------------------------------

class Tooltip:
    """Delayed hover tooltip supporting plain text or custom rich content (e.g. hover QR)."""

    def __init__(
        self,
        widget: tk.Misc,
        text: str | Callable[[], str] = "",
        *,
        delay_ms: int = 320,
        max_width: int = 340,
        content_factory: Callable[[tk.Frame], None] | None = None,
        interactive: bool = False,
    ) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = max(0, int(delay_ms))
        self.max_width = max(120, int(max_width))
        self.content_factory = content_factory
        self.interactive = interactive
        self._popup: tk.Toplevel | None = None
        self._show_job: str | None = None
        self._hide_job: str | None = None
        widget.bind("<Enter>", self._schedule_show, add="+")
        widget.bind("<Leave>", self._schedule_hide, add="+")
        widget.bind("<ButtonPress>", self._hide_now, add="+")
        widget.bind("<Destroy>", self._on_destroy, add="+")

    def set_text(self, text: str | Callable[[], str]) -> None:
        self.text = text

    def _resolved_text(self) -> str:
        value = self.text() if callable(self.text) else self.text
        return str(value or "").strip()

    def _schedule_show(self, _event: Any = None) -> None:
        self._cancel_hide()
        self._cancel_show()
        try:
            self._show_job = self.widget.after(self.delay_ms, self.show)
        except tk.TclError:
            self._show_job = None

    def _schedule_hide(self, _event: Any = None) -> None:
        self._cancel_show()
        self._cancel_hide()
        delay = 180 if self.interactive else 60
        try:
            self._hide_job = self.widget.after(delay, self.hide)
        except tk.TclError:
            self.hide()

    def _hide_now(self, _event: Any = None) -> None:
        if not self.interactive:
            self.hide()

    def _cancel_show(self) -> None:
        if self._show_job is not None:
            try:
                self.widget.after_cancel(self._show_job)
            except tk.TclError:
                pass
            self._show_job = None

    def _cancel_hide(self) -> None:
        if self._hide_job is not None:
            try:
                self.widget.after_cancel(self._hide_job)
            except tk.TclError:
                pass
            self._hide_job = None

    def show(self) -> None:
        self._show_job = None
        text = self._resolved_text()
        if not text and self.content_factory is None:
            return
        self.hide()
        try:
            if not self.widget.winfo_exists() or not self.widget.winfo_ismapped():
                return
            dpi = window_dpi(self.widget)
            popup = tk.Toplevel(self.widget)
            self._popup = popup
            popup.overrideredirect(True)
            popup.attributes("-topmost", True)
            frame = tk.Frame(
                popup,
                bg=SURFACE,
                highlightthickness=1,
                highlightbackground=BORDER_STRONG,
                padx=px(10, dpi),
                pady=px(7, dpi),
            )
            frame.pack(fill="both", expand=True)
            if self.content_factory is not None:
                self.content_factory(frame)
            else:
                tk.Label(
                    frame,
                    text=text,
                    bg=SURFACE,
                    fg=TEXT,
                    justify="left",
                    anchor="w",
                    wraplength=px(self.max_width, dpi),
                    font=font_spec("caption", dpi=dpi),
                ).pack(anchor="w")
            if self.interactive:
                self._bind_hover_tree(popup)
            popup.update_idletasks()
            w = popup.winfo_reqwidth()
            h = popup.winfo_reqheight()
            wx = self.widget.winfo_rootx()
            wy = self.widget.winfo_rooty()
            wh = self.widget.winfo_height()
            work = nearest_monitor_work_area(
                wx,
                wy,
                self.widget.winfo_width(),
                wh,
                fallback_width=popup.winfo_screenwidth(),
                fallback_height=popup.winfo_screenheight(),
            )
            y = wy + wh + 6
            if y + h > work[3] - 8:
                y = wy - h - 6
            x, y = clamp_window_position(wx, y, w, h, work)
            place_tk_window(popup, w, h, x, y)
        except tk.TclError:
            self.hide()

    def _bind_hover_tree(self, widget: tk.Misc) -> None:
        widget.bind("<Enter>", lambda _e: self._cancel_hide(), add="+")
        widget.bind("<Leave>", self._schedule_hide, add="+")
        for child in widget.winfo_children():
            self._bind_hover_tree(child)

    def hide(self) -> None:
        self._cancel_show()
        self._cancel_hide()
        popup = self._popup
        self._popup = None
        if popup is not None:
            try:
                popup.destroy()
            except tk.TclError:
                pass

    def _on_destroy(self, _event: Any = None) -> None:
        self.hide()


def bind_ellipsis_label(
    label: tk.Label,
    full_text_getter: Callable[[], str],
    *,
    attach_tooltip: bool = True,
) -> Callable[[Any], None]:
    """Keep a single-line tk.Label cleanly truncated with an ellipsis + optional hover tooltip."""
    tip: Tooltip | None = None
    if attach_tooltip:
        tip = Tooltip(
            label,
            lambda: full_text_getter() if label.cget("text") != full_text_getter() else "",
        )

    def fit(_event: Any = None) -> None:
        try:
            avail = max(1, int(label.winfo_width()) - 6)
            full = str(full_text_getter() or "")
            shown = truncate_text(label, full, label.cget("font"), avail)
            if label.cget("text") != shown:
                label.configure(text=shown)
        except tk.TclError:
            pass

    label.bind("<Configure>", fit, add="+")
    label._ellipsis_tooltip = tip  # type: ignore[attr-defined]
    return fit


# ---------------------------------------------------------------------------
# VitalMeter (reusable proportional HP / MP / Shield progress meter)
# ---------------------------------------------------------------------------

def vital_fraction(value: Any, maximum: Any) -> float | None:
    if (
        any(
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(item)
            for item in (value, maximum)
        )
        or maximum <= 0
    ):
        return None
    return min(1.0, max(0.0, float(value) / float(maximum)))


class VitalMeter(tk.Frame):
    """Exact numeric readout paired with a crisp proportional progress bar."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        color: str,
        *,
        bg: str = SURFACE,
        track_color: str = BORDER,
        text_color: str = TEXT,
        muted_color: str = MUTED,
        dpi: int | float | None = None,
        scale: float = 1.0,
    ) -> None:
        super().__init__(parent, bg=bg)
        resolved_dpi = window_dpi(parent) if dpi is None else dpi
        self._dpi = resolved_dpi
        self._scale = scale
        self.color = color
        self.track_color = track_color
        self._text_color = text_color
        self._muted_color = muted_color
        self.fraction: float | None = None

        header = tk.Frame(self, bg=bg)
        header.pack(fill="x")
        self.title_label = tk.Label(
            header,
            text=title,
            bg=bg,
            fg=muted_color,
            anchor="w",
            font=font_spec("caption", dpi=resolved_dpi, scale=scale),
        )
        self.title_label.pack(side="left")
        self.value_label = tk.Label(
            header,
            text="—",
            bg=bg,
            fg=text_color,
            anchor="e",
            font=font_spec("metric_sm", dpi=resolved_dpi, scale=scale),
        )
        self.value_label.pack(side="right")
        self.bar = tk.Canvas(
            self,
            bg=bg,
            height=max(5, px(6, resolved_dpi, scale)),
            bd=0,
            highlightthickness=0,
        )
        self.bar.pack(fill="x", pady=(px(4, resolved_dpi, scale), 0))
        self.bar.bind("<Configure>", self._draw)

    def set_values(self, value: Any, maximum: Any, *, formatter: Callable[[Any], str] | None = None) -> None:
        fraction = vital_fraction(value, maximum)
        known = all(
            isinstance(item, (int, float))
            and not isinstance(item, bool)
            and math.isfinite(item)
            for item in (value, maximum)
        )
        if known:
            fmt = formatter or (lambda v: f"{v:,.0f}")
            text = f"{fmt(value)} / {fmt(maximum)}"
            fg = self._text_color
        else:
            text = "未同步"
            fg = self._muted_color
        self.value_label.configure(text=text, fg=fg)
        if fraction != self.fraction:
            self.fraction = fraction
            self._draw()

    def set_dpi(self, dpi: int | float, scale: float = 1.0) -> None:
        self._dpi = dpi
        self._scale = scale
        self.title_label.configure(font=font_spec("caption", dpi=dpi, scale=scale))
        self.value_label.configure(font=font_spec("metric_sm", dpi=dpi, scale=scale))
        self.bar.configure(height=max(5, px(6, dpi, scale)))
        self._draw()

    def _draw(self, _event: Any = None) -> None:
        self.bar.delete("all")
        height = max(3, self.bar.winfo_height())
        width = max(height + 2, self.bar.winfo_width())
        left = height / 2.0
        right = max(left, width - height / 2.0)
        y = height / 2.0
        self.bar.create_line(
            left, y, right, y, width=height, fill=self.track_color, capstyle="round"
        )
        if self.fraction is not None and self.fraction > 0:
            self.bar.create_line(
                left,
                y,
                left + (right - left) * self.fraction,
                y,
                width=height,
                fill=self.color,
                capstyle="round",
            )


# ---------------------------------------------------------------------------
# Layout helpers (ScrollablePage & responsive_pair)
# ---------------------------------------------------------------------------

def responsive_pair(
    row: tk.Frame,
    copy: tk.Frame,
    controls: tk.Frame,
    *,
    wrap_controls: bool = False,
) -> None:
    """Keep descriptions readable by moving actions below them when horizontal space runs out."""
    state: dict[str, Any] = {}
    copy.pack_forget()
    controls.pack_forget()

    def layout(_event: Any = None) -> None:
        try:
            if not (row.winfo_exists() and copy.winfo_exists() and controls.winfo_exists()):
                return
            width = max(1, row.winfo_width())
            buttons = controls.winfo_children() if wrap_controls else []
            controls_width = controls.winfo_reqwidth()
        except tk.TclError:
            return
        if buttons:
            max_btn = max(1, max(button.winfo_reqwidth() for button in buttons) + 6)
            columns = max(1, min(len(buttons), width // max_btn))
            controls_width = max(
                sum(button.winfo_reqwidth() + 6 for button in buttons[start : start + columns]) - 6
                for start in range(0, len(buttons), columns)
            )
            if state.get("columns") != columns:
                state["columns"] = columns
                for button in buttons:
                    button.pack_forget()
                for index, button in enumerate(buttons):
                    button.grid(
                        row=index // columns,
                        column=index % columns,
                        padx=(0 if index % columns == 0 else 6, 0),
                        pady=(0 if index < columns else 6, 0),
                        sticky="ew",
                    )
        stacked = copy.winfo_reqwidth() + controls_width + 18 > width
        if state.get("stacked") == stacked:
            return
        state["stacked"] = stacked
        row.columnconfigure(0, weight=1)
        row.columnconfigure(1, weight=0)
        copy.grid(row=0, column=0, columnspan=2 if stacked else 1, sticky="ew")
        controls.grid(
            row=1 if stacked else 0,
            column=0 if stacked else 1,
            columnspan=2 if stacked else 1,
            sticky="e",
            pady=(8, 0) if stacked else 0,
        )

    for widget in (row, copy, controls):
        widget.bind("<Configure>", layout, add="+")
    row.after_idle(layout)


class ScrollablePage(tk.Frame):
    """Scrollable vertical container that preserves nested list/tree scrolling."""

    def __init__(self, parent: tk.Misc, *, bg: str = BG) -> None:
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar = ttk.Scrollbar(
            self, orient="vertical", command=self.canvas.yview, style="Toolbox.Vertical.TScrollbar"
        )
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.content = tk.Frame(self.canvas, bg=bg)
        self._window = self.canvas.create_window(0, 0, anchor="nw", window=self.content)
        self._dimensions = (0, 0)
        self._overflow = False
        self.canvas.bind("<Configure>", self._sync)
        self.content.bind("<Configure>", self._sync)
        self.content.bind("<Unmap>", self._sync)
        self.content.bind("<Map>", self._sync)
        self.winfo_toplevel().bind("<MouseWheel>", self._wheel, add="+")

    def _sync(self, _event: Any = None) -> None:
        width, viewport = self.canvas.winfo_width(), self.canvas.winfo_height()
        height = max(viewport, self.content.winfo_reqheight())
        dimensions = (width, height)
        if dimensions != self._dimensions:
            self._dimensions = dimensions
            self.canvas.itemconfigure(self._window, width=width)
            self.canvas.configure(scrollregion=(0, 0, width, height))
        overflow = height > viewport + 1
        if overflow != self._overflow:
            self._overflow = overflow
            if overflow:
                self.scrollbar.pack(side="right", fill="y")
            else:
                self.scrollbar.pack_forget()
                self.canvas.yview_moveto(0)

    def _wheel(self, event: Any) -> str | None:
        if not self._overflow or not self.winfo_ismapped():
            return None
        widget = event.widget
        if isinstance(widget, (tk.Listbox, tk.Text, ttk.Treeview, ttk.Combobox, tk.Spinbox)):
            return None
        while widget is not None and widget is not self:
            widget = getattr(widget, "master", None)
        if widget is self:
            self.canvas.yview_scroll(-int(event.delta / 120), "units")
            return "break"
        return None

    def reveal(self, widget: tk.Misc) -> None:
        """Scroll to keep focused navigation reachable when larger text overflows."""
        self.update_idletasks()
        if not self._overflow:
            return
        height = self._dimensions[1]
        viewport = self.canvas.winfo_height()
        top = widget.winfo_rooty() - self.content.winfo_rooty()
        start = self.canvas.yview()[0] * height
        if top < start:
            self.canvas.yview_moveto(max(0, top - 8) / height)
        elif top + widget.winfo_height() > start + viewport:
            self.canvas.yview_moveto((top + widget.winfo_height() - viewport + 8) / height)


__all__ = [
    "tk_geometry",
    "center_window_over",
    "matches_multi_keyword",
    "RoundedPanel",
    "ActionButton",
    "StatusPill",
    "ToggleSwitch",
    "SegmentedControl",
    "SearchInput",
    "CollapsibleGroup",
    "Tooltip",
    "bind_ellipsis_label",
    "VitalMeter",
    "vital_fraction",
    "responsive_pair",
    "ScrollablePage",
]
