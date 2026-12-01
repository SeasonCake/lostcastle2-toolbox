from __future__ import annotations

import json
from pathlib import Path
import re
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

from .game_features import GameFeatureError, feature_value
from .ui_theme import (
    ACCENT_SOFT,
    ACCENT_SOFT_TEXT,
    AMBER,
    AMBER_BG,
    BG,
    BORDER,
    BORDER_STRONG,
    FONT_FAMILY,
    GREEN,
    GREEN_BG,
    HP_COLOR,
    MP_COLOR,
    MUTED,
    RED,
    RED_BG,
    SELECTION,
    SHIELD_COLOR,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    TEXT_SECONDARY,
    truncate_text,
)
from .ui_widgets import (
    ActionButton,
    SearchInput,
    SegmentedControl,
    StatusPill,
    ToggleSwitch,
    Tooltip,
    VitalMeter,
    matches_multi_keyword,
    responsive_pair,
)


ITEM_KIND_LABELS = {
    "Weapon": "武器",
    "Armor": "护甲",
    "PassiveProps": "宝藏",
    "ActiveProps": "道具",
    "AlchemyMix": "炼金",
}
GEM_KIND_LABELS = {"Triangle": "三角", "Square": "方形", "Circle": "圆形"}

_RICH_TEXT_TAG_RE = re.compile(r"<[^>]{1,64}>")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]+")


def inline_name(value: str) -> str:
    return " / ".join(part.strip() for part in str(value or "").splitlines() if part.strip())


def sanitize_nickname(value: Any, *, fallback: str = "玩家") -> str:
    """Strip Unity rich-text markup, control chars, and extra whitespace from nicknames."""
    raw = str(value or "")
    cleaned = _RICH_TEXT_TAG_RE.sub("", raw)
    cleaned = _CONTROL_CHAR_RE.sub(" ", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned or fallback


def _extract_shield(player: dict[str, Any]) -> tuple[Any, Any]:
    """Read optional shield/barrier fields from snapshot payload when available."""
    for val_key, max_key in (
        ("shield", "max_shield"),
        ("armor_shield", "max_armor_shield"),
        ("barrier", "max_barrier"),
    ):
        if val_key in player or max_key in player:
            return player.get(val_key), player.get(max_key)
    return None, None


class FeaturePages:
    """Toolbox-owned views; all data/actions go through the optional feature service."""

    def __init__(self, shell: Any, theme: dict[str, str], panel_factory: Any) -> None:
        self.shell = shell
        self.service = shell.game_features
        self.theme = {
            "bg": BG,
            "surface": SURFACE,
            "surface_alt": SURFACE_ALT,
            "border": BORDER,
            "text": TEXT,
            "muted": MUTED,
            "green": GREEN,
            "red": RED,
            "selection": SELECTION,
            **theme,
        }
        self.panel_factory = panel_factory
        self.buttons: dict[str, tk.Misc] = {}
        self.switches: dict[str, ToggleSwitch] = {}
        self.status: dict[str, tk.Label] = {}
        self.status_pills: dict[str, StatusPill] = {}

        # Team state
        self.selected_slot: int | None = None
        self._roster: list[dict[str, Any]] = []
        self._roster_full_labels: list[str] = []
        self._team_identity = ""
        self._roster_identity = ""
        self._inventory_identity = ""
        self._inventory_tooltips: dict[str, str] = {}
        self._team_stacked = False
        self._team_layout_scale = 1.0

        # Loadout state
        self._catalog_identity = ""
        self._loadout: dict[str, Any] = {}
        self._equipped_weapon = ""
        self._equipped_armor = ""
        self._equipment_rows: list[dict[str, Any]] = []
        self._enchantment_rows: list[dict[str, Any]] = []
        self._gem_rows: list[dict[str, Any]] = []
        self._result_identity = ""
        self._pending_request_started_at: float | None = None
        self._pending_request_id: str | None = None
        self._local_presets: dict[str, dict[str, Any]] = {}
        self._preset_names: list[str] = []

        self._build_team()
        self._build_enhancement()
        self._build_loadout()

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    def _label(
        self,
        parent: tk.Misc,
        text: str = "",
        *,
        muted: bool = False,
        size: int = 11,
        bold: bool = False,
        fg: str | None = None,
    ) -> tk.Label:
        color = fg if fg is not None else (MUTED if muted else TEXT)
        return tk.Label(
            parent,
            text=text,
            bg=parent.cget("bg"),
            fg=color,
            anchor="w",
            justify="left",
            font=(FONT_FAMILY, size, "bold" if bold else "normal"),
        )

    def _panel(self, parent: tk.Misc, *, padx: int = 14, pady: int = 10) -> Any:
        return self.panel_factory(parent, height=None, content_padx=padx, content_pady=pady)

    def _heading_bar(
        self,
        page: tk.Frame,
        title: str,
        subtitle: str,
        key: str,
        *,
        extra_actions: list[tuple[str, Any, str]] | None = None,
    ) -> tk.Frame:
        self.shell._page_heading(page, title, subtitle)
        bar = self._panel(page, padx=12, pady=8)
        bar.pack(fill="x", pady=(0, 10))

        right = tk.Frame(bar.content, bg=SURFACE)
        right.pack(side="right", padx=(10, 0))

        toggle_label = ActionButton(
            right,
            "开启",
            lambda k=key: self._toggle(k),
            variant="primary",
            compact=True,
            dpi=96,
        )
        switch = ToggleSwitch(
            right,
            value=False,
            command=lambda _val, k=key: self._toggle(k),
            dpi=96,
        )
        switch.pack(side="right", padx=(8, 0))
        toggle_label.pack(side="right", padx=(6, 0))
        self.switches[key] = switch
        self.buttons[key] = toggle_label

        if extra_actions:
            for caption, cmd, variant in extra_actions:
                btn = ActionButton(right, caption, cmd, variant=variant, compact=True, dpi=96)
                btn.pack(side="right", padx=(6, 0))

        left = tk.Frame(bar.content, bg=SURFACE)
        left.pack(side="left", fill="x", expand=True)
        pill = StatusPill(left, "未开启", kind="neutral", dpi=96)
        pill.pack(side="left", padx=(0, 8))
        self.status_pills[key] = pill
        status_lbl = self._label(left, "默认关闭 · 按需开启", size=11, bold=True)
        status_lbl.pack(side="left", fill="x", expand=True)
        self.status[key] = status_lbl
        return bar.content

    # ------------------------------------------------------------------
    # Team Status Page
    # ------------------------------------------------------------------

    def _build_team(self) -> None:
        page = self.shell._new_page("team")
        extra = []
        if hasattr(self.shell, "_toggle_team_mini"):
            extra.append(("弹出队伍小窗", self.shell._toggle_team_mini, "soft"))
        self._heading_bar(
            page,
            "队伍状态",
            "实时查看队友装备、生命法力、资源与背包刻印。",
            "team_enabled",
            extra_actions=extra,
        )

        # Reserve compact note at bottom before expanding body
        footer_row = tk.Frame(page, bg=BG)
        footer_row.pack(side="bottom", fill="x", pady=(8, 0))
        note = self._label(
            footer_row,
            "队友信息以游戏同步数据为准；客户端未同步的资源会显示“未同步”。",
            muted=True,
            size=9,
        )
        note.pack(side="left", fill="x", expand=True)
        note.bind("<Configure>", lambda e: note.configure(wraplength=max(120, e.width)))

        body = tk.Frame(page, bg=BG)
        self.team_body = body
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=0, minsize=220)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        # Left: Roster panel
        left = self._panel(body, padx=10, pady=10)
        self.team_roster_panel = left
        left.configure(width=220)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        roster_head = tk.Frame(left.content, bg=SURFACE)
        roster_head.pack(fill="x", pady=(0, 6))
        self._label(roster_head, "队伍成员", size=11, bold=True).pack(side="left")
        self.roster_count_pill = StatusPill(roster_head, "0 人", kind="neutral", dpi=96)
        self.roster_count_pill.pack(side="right")

        self.roster = tk.Listbox(
            left.content,
            width=18,
            bg=SURFACE,
            fg=TEXT,
            selectbackground=SELECTION,
            selectforeground=TEXT,
            exportselection=False,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=(FONT_FAMILY, 10),
            activestyle="none",
        )
        self.roster.pack(fill="both", expand=True)
        self.roster.bind("<<ListboxSelect>>", self._select_player)
        self.roster.bind("<Configure>", self._fit_roster_entries)
        self._roster_hover_text = ""
        self._roster_tooltip = Tooltip(self.roster, lambda: self._roster_hover_text)
        self.roster.bind("<Motion>", self._on_roster_hover, add="+")
        self.roster.bind("<Leave>", lambda _e: self._set_roster_hover(""), add="+")

        # Right: Player details
        right = self._panel(body, padx=14, pady=10)
        self.team_details_panel = right
        right.grid(row=0, column=1, sticky="nsew")
        body.bind("<Configure>", lambda _e: self._layout_team())

        title_row = tk.Frame(right.content, bg=SURFACE)
        title_row.pack(fill="x", pady=(0, 6))
        self.player_title = self._label(title_row, "开启后选择一位队友", size=13, bold=True)
        self.player_title.pack(side="left", fill="x", expand=True)
        self.player_role_pill = StatusPill(title_row, "", kind="accent", dpi=96)

        # Equipped weapon + armor chips
        equip_row = tk.Frame(right.content, bg=SURFACE)
        equip_row.pack(fill="x", pady=(0, 8))
        self.team_weapon_chip = self._build_info_chip(equip_row, "武器", "未同步")
        self.team_weapon_chip[0].pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.team_armor_chip = self._build_info_chip(equip_row, "护甲", "未同步")
        self.team_armor_chip[0].pack(side="left", fill="x", expand=True)

        # Visual HP / MP / Shield meters
        meters_row = tk.Frame(right.content, bg=SURFACE)
        meters_row.pack(fill="x", pady=(0, 8))
        meters_row.columnconfigure((0, 1, 2), weight=1, uniform="team_vitals")
        self.team_hp_meter = VitalMeter(meters_row, "生命值", HP_COLOR, bg=SURFACE, dpi=96)
        self.team_hp_meter.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.team_mp_meter = VitalMeter(meters_row, "法力值", MP_COLOR, bg=SURFACE, dpi=96)
        self.team_mp_meter.grid(row=0, column=1, sticky="nsew", padx=(0, 8))
        self.team_shield_meter = VitalMeter(meters_row, "护盾", SHIELD_COLOR, bg=SURFACE, dpi=96)
        self.team_shield_meter.grid(row=0, column=2, sticky="nsew")

        # Hidden-compact plain summary labels for QA telemetry compatibility
        self.player_vitals = self._label(right.content, "生命 —    法力 —", muted=True, size=9)
        self.player_resources = self._label(
            right.content, "金币 —    魂晶 —    魔铁锭 —    虚灵硬币 —", muted=True, size=9
        )

        # 4-tile resource chips with explicit "未同步" badges
        res_row = tk.Frame(right.content, bg=SURFACE)
        res_row.pack(fill="x", pady=(0, 8))
        self._resource_tiles: dict[str, tuple[tk.Frame, tk.Label, tk.Label]] = {}
        for idx, (res_key, res_label) in enumerate(
            (("gold", "金币"), ("crystal", "魂晶"), ("iron", "魔铁锭"), ("coins", "虚灵硬币"))
        ):
            res_row.columnconfigure(idx, weight=1, uniform="res_tiles")
            tile = tk.Frame(
                res_row,
                bg=SURFACE_ALT,
                highlightthickness=1,
                highlightbackground=BORDER,
                padx=8,
                pady=4,
            )
            tile.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 6, 0))
            k_lbl = tk.Label(
                tile, text=res_label, bg=SURFACE_ALT, fg=MUTED, anchor="w", font=(FONT_FAMILY, 9)
            )
            k_lbl.pack(fill="x")
            v_lbl = tk.Label(
                tile, text="—", bg=SURFACE_ALT, fg=TEXT, anchor="w", font=(FONT_FAMILY, 10, "bold")
            )
            v_lbl.pack(fill="x")
            self._resource_tiles[res_key] = (tile, k_lbl, v_lbl)

        # Backpack & inscriptions treeview + hover tooltip
        tree_wrap = tk.Frame(right.content, bg=SURFACE)
        tree_wrap.pack(fill="both", expand=True)
        self.inventory = ttk.Treeview(
            tree_wrap,
            columns=("detail",),
            show="tree headings",
            style="Toolbox.Treeview",
            selectmode="browse",
            height=6,
        )
        self.inventory.heading("#0", text="背包 / 刻印")
        self.inventory.heading("detail", text="数量 / 效果")
        self.inventory.column("#0", width=230, minwidth=130)
        self.inventory.column("detail", width=240, minwidth=120)
        self.inventory.bind("<Configure>", self._size_inventory_columns)
        scroll = ttk.Scrollbar(
            tree_wrap, orient="vertical", command=self.inventory.yview, style="Toolbox.Vertical.TScrollbar"
        )
        self.inventory.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.inventory.pack(fill="both", expand=True)

        self._inv_hover_text = ""
        self._inv_tooltip = Tooltip(self.inventory, lambda: self._inv_hover_text)
        self.inventory.bind("<Motion>", self._on_inventory_hover, add="+")
        self.inventory.bind("<Leave>", lambda _e: self._set_inventory_hover(""), add="+")

    def _build_info_chip(self, parent: tk.Misc, label: str, initial: str) -> tuple[tk.Frame, tk.Label]:
        chip = tk.Frame(
            parent,
            bg=SURFACE_ALT,
            highlightthickness=1,
            highlightbackground=BORDER,
            padx=8,
            pady=4,
        )
        tk.Label(
            chip, text=f"{label}：", bg=SURFACE_ALT, fg=MUTED, font=(FONT_FAMILY, 9)
        ).pack(side="left")
        val = tk.Label(
            chip, text=initial, bg=SURFACE_ALT, fg=TEXT, anchor="w", font=(FONT_FAMILY, 10, "bold")
        )
        val.pack(side="left", fill="x", expand=True)
        return chip, val

    def _set_roster_hover(self, text: str) -> None:
        self._roster_hover_text = text

    def _on_roster_hover(self, event: Any) -> None:
        idx = self.roster.nearest(event.y)
        if 0 <= idx < len(self._roster):
            player = self._roster[idx]
            name = sanitize_nickname(player.get("name"))
            eq = player.get("equipment") if isinstance(player.get("equipment"), dict) else {}
            weapon = inline_name(eq.get("weapon") or "") or "未同步"
            armor = inline_name(eq.get("armor") or "") or "未同步"
            self._roster_hover_text = f"{name}\n武器：{weapon}  ·  护甲：{armor}"
        else:
            self._roster_hover_text = ""

    def _set_inventory_hover(self, text: str) -> None:
        self._inv_hover_text = text

    def _on_inventory_hover(self, event: Any) -> None:
        iid = self.inventory.identify_row(event.y)
        self._inv_hover_text = self._inventory_tooltips.get(iid, "")

    def _fit_roster_entries(self, _event: Any = None) -> None:
        if not self._roster_full_labels:
            return
        try:
            avail = max(80, int(self.roster.winfo_width()) - 18)
            font = self.roster.cget("font")
        except tk.TclError:
            return
        selected = self.roster.curselection()
        sel_idx = selected[0] if selected else None
        self.roster.delete(0, "end")
        for full in self._roster_full_labels:
            self.roster.insert("end", truncate_text(self.roster, full, font, avail))
        if sel_idx is not None and sel_idx < len(self._roster_full_labels):
            self.roster.selection_set(sel_idx)

    # ------------------------------------------------------------------
    # Enhancement Page (backward-compatible standalone entry)
    # ------------------------------------------------------------------

    def _build_enhancement(self) -> None:
        page = self.shell._new_page("enhancement")
        self.shell._page_heading(page, "LC 增强计划", "按自己的玩法开启战斗、掉落与便利调节。")
        panel = self._panel(page)
        panel.pack(fill="x", pady=(0, 12))
        self.enhancement_title = self._label(panel.content, "LC2 增强计划", size=13, bold=True)
        self.enhancement_title.pack(fill="x")
        self.enhancement_author = self._label(panel.content, "", muted=True, size=9)
        self.enhancement_author.pack(fill="x", pady=(4, 10))
        self.enhancement_summary = self._label(panel.content, "", size=11)
        self.enhancement_summary.pack(fill="x", pady=(0, 8))
        self.enhancement_usage = self._label(panel.content, "", muted=True, size=9)
        self.enhancement_usage.pack(fill="x", pady=(0, 12))
        for label in (self.enhancement_summary, self.enhancement_usage):
            label.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(120, e.width)))
        actions = tk.Frame(panel.content, bg=SURFACE)
        actions.pack(fill="x")
        self.enhancement_install = ActionButton(
            actions, "启用 / 安装", lambda: self.shell._configure_mod("enhancement-plan"), variant="primary", dpi=96
        )
        self.enhancement_install.pack(side="left")
        self.enhancement_open = ActionButton(
            actions, "打开游戏面板", lambda: self.shell._launch_selected_mod("enhancement-plan"), variant="soft", dpi=96
        )
        self.enhancement_open.pack(side="left", padx=8)
        self.enhancement_remove = ActionButton(
            actions, "关闭 / 卸载", lambda: self.shell._remove_mod("enhancement-plan"), variant="danger", dpi=96
        )
        self.enhancement_remove.pack(side="left")
        self.enhancement_state = self._label(page, "默认关闭；安装后需重启游戏。", muted=True, size=10)
        self.enhancement_state.pack(fill="x", pady=(4, 6))
        self._label(
            page,
            "增强计划保留原作者；工具箱统一管理安装、更新和打开面板。",
            muted=True,
            size=9,
        ).pack(fill="x")

    # ------------------------------------------------------------------
    # Camp Loadout Assistant Page
    # ------------------------------------------------------------------

    def _build_loadout(self) -> None:
        page = self.shell._new_page("loadout")
        self._heading_bar(
            page,
            "配装助手",
            "在营地快速整理装备、武器附魔、灵魂石与配装方案。",
            "loadout_enabled",
        )

        # Pinned bottom feedback banner — packed FIRST with side="bottom" so it NEVER slices off-screen!
        feedback_bar = tk.Frame(
            page,
            bg=SURFACE_ALT,
            highlightthickness=1,
            highlightbackground=BORDER,
            padx=12,
            pady=6,
        )
        feedback_bar.pack(side="bottom", fill="x", pady=(8, 0))
        self.loadout_feedback_pill = StatusPill(feedback_bar, "提示", kind="neutral", dpi=96)
        self.loadout_feedback_pill.pack(side="left", padx=(0, 8))
        self.loadout_feedback = self._label(
            feedback_bar, "启用后进入营地，目录会自动出现。", muted=True, size=10
        )
        self.loadout_feedback.configure(bg=SURFACE_ALT)
        self.loadout_feedback.pack(side="left", fill="x", expand=True)
        self.loadout_feedback.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(140, e.width - 6))
        )

        # Current equipment + camp readiness row
        eq_row = tk.Frame(page, bg=BG)
        eq_row.pack(fill="x", pady=(0, 8))
        self.camp_status_pill = StatusPill(eq_row, "等待游戏连接", kind="neutral", dpi=96)
        self.camp_status_pill.pack(side="right", padx=(8, 0))
        self.current_equipment = self._label(eq_row, "当前装备：等待游戏连接", muted=True, size=10)
        self.current_equipment.pack(side="left", fill="x", expand=True)

        # Loadout Presets Bar (保存方案 / 一键应用 / 导出 / 导入 / 删除 — wraps cleanly on compact!)
        preset_panel = self._panel(page, padx=10, pady=6)
        preset_panel.pack(fill="x", pady=(0, 8))
        p_row = preset_panel.content
        preset_left = tk.Frame(p_row, bg=SURFACE)
        self._label(preset_left, "配装方案", size=10, bold=True).pack(side="left", padx=(0, 8))
        self.preset_var = tk.StringVar(value="")
        self.preset_combo = ttk.Combobox(
            preset_left,
            textvariable=self.preset_var,
            state="readonly",
            width=12,
            style="Toolbox.TCombobox",
            font=(FONT_FAMILY, 10),
        )
        self.preset_combo.pack(side="left", fill="x", expand=True)

        preset_actions = tk.Frame(p_row, bg=SURFACE)
        ActionButton(preset_actions, "保存", self._save_preset, variant="soft", compact=True, dpi=96).pack(
            side="left", padx=(0, 4)
        )
        self.preset_apply_btn = ActionButton(
            preset_actions, "一键应用", self._apply_preset, variant="primary", compact=True, dpi=96
        )
        self.preset_apply_btn.pack(side="left", padx=(0, 4))
        ActionButton(preset_actions, "导出", self._export_preset, variant="subtle", compact=True, dpi=96).pack(
            side="left", padx=(0, 4)
        )
        ActionButton(preset_actions, "导入", self._import_preset, variant="subtle", compact=True, dpi=96).pack(
            side="left", padx=(0, 4)
        )
        ActionButton(preset_actions, "删除", self._delete_preset, variant="danger", compact=True, dpi=96).pack(
            side="left"
        )
        responsive_pair(p_row, preset_left, preset_actions, wrap_controls=True)

        # SegmentedControl tab switcher replacing harsh clam ttk.Notebook
        tab_bar_row = tk.Frame(page, bg=BG)
        tab_bar_row.pack(fill="x", pady=(0, 8))
        self.tabs = SegmentedControl(
            tab_bar_row,
            options=(
                ("equipment", "装备自选"),
                ("enchantment", "武器附魔"),
                ("gems", "刻印与灵魂石"),
            ),
            value="equipment",
            command=self._switch_loadout_tab,
            dpi=96,
            uniform=True,
        )
        self.tabs.pack(fill="x")

        # Main tab host card (flexible bordered frame so Treeview shrinks cleanly on compact without overflow!)
        tab_card = tk.Frame(
            page,
            bg=SURFACE,
            highlightthickness=1,
            highlightbackground=BORDER,
            padx=12,
            pady=10,
        )
        tab_card.pack(fill="both", expand=True)
        self._loadout_tab_host = tab_card
        self._loadout_views: dict[str, tk.Frame] = {}

        # --- Tab 1: Equipment ---
        equipment = tk.Frame(self._loadout_tab_host, bg=SURFACE)
        self._loadout_views["equipment"] = equipment
        eq_actions = tk.Frame(equipment, bg=SURFACE)
        eq_actions.pack(side="bottom", fill="x", pady=(8, 0))
        self.equipment_count_label = self._label(eq_actions, "0 件装备", muted=True, size=9)
        self.equipment_count_label.pack(side="left")
        self.equipment_apply = ActionButton(
            eq_actions, "获得所选装备", self._request_equipment, variant="primary", dpi=96
        )
        self.equipment_apply.pack(side="right")

        eq_filter_row = tk.Frame(equipment, bg=SURFACE)
        eq_filter_row.pack(fill="x", pady=(0, 8))
        self.equipment_kind_seg = SegmentedControl(
            eq_filter_row,
            options=(("all", "全部"), ("武器", "武器"), ("护甲", "护甲")),
            value="all",
            command=lambda _v: self._filter_equipment(),
            dpi=96,
            compact=True,
        )
        self.equipment_kind_seg.pack(side="left", padx=(0, 8))
        self.equipment_query = tk.StringVar(value="")
        self.equipment_search = SearchInput(
            eq_filter_row,
            variable=self.equipment_query,
            placeholder="搜索武器或护甲名称（空格多关键词）",
            on_change=lambda _q: self._filter_equipment(),
            dpi=96,
        )
        self.equipment_search.pack(side="left", fill="x", expand=True)

        eq_list_wrap = tk.Frame(equipment, bg=SURFACE)
        eq_list_wrap.pack(fill="both", expand=True)
        self.equipment_list = ttk.Treeview(
            eq_list_wrap,
            columns=("kind", "badge"),
            show="tree headings",
            style="Toolbox.Treeview",
            selectmode="browse",
            height=3,
        )
        self.equipment_list.heading("#0", text="装备名称")
        self.equipment_list.heading("kind", text="类型")
        self.equipment_list.heading("badge", text="状态")
        self.equipment_list.column("#0", width=260, minwidth=120, stretch=True)
        self.equipment_list.column("kind", width=88, minwidth=68, stretch=False, anchor="center")
        self.equipment_list.column("badge", width=148, minwidth=110, stretch=False, anchor="center")
        self.equipment_list.bind("<Configure>", self._size_equipment_columns)
        self.equipment_list.tag_configure("equipped", background=ACCENT_SOFT, foreground=ACCENT_SOFT_TEXT)
        eq_scroll = ttk.Scrollbar(
            eq_list_wrap,
            orient="vertical",
            command=self.equipment_list.yview,
            style="Toolbox.Vertical.TScrollbar",
        )
        self.equipment_list.configure(yscrollcommand=eq_scroll.set)
        eq_scroll.pack(side="right", fill="y")
        self.equipment_list.pack(fill="both", expand=True)
        self.equipment_list.bind("<Double-1>", lambda _e: self._request_equipment())

        # --- Tab 2: Enchantment (searchable filterable list!) ---
        enchantment = tk.Frame(self._loadout_tab_host, bg=SURFACE)
        self._loadout_views["enchantment"] = enchantment
        ench_actions = tk.Frame(enchantment, bg=SURFACE)
        ench_actions.pack(side="bottom", fill="x", pady=(8, 0))
        self.enchantment_count_label = self._label(ench_actions, "0 条附魔", muted=True, size=9)
        self.enchantment_count_label.pack(side="left")
        self.enchantment_apply = ActionButton(
            ench_actions, "应用所选附魔", self._request_enchantment, variant="primary", dpi=96
        )
        self.enchantment_apply.pack(side="right")

        ench_head = tk.Frame(enchantment, bg=SURFACE)
        ench_head.pack(fill="x", pady=(0, 8))
        self.enchantment_query = tk.StringVar(value="")
        self.enchantment_search = SearchInput(
            ench_head,
            variable=self.enchantment_query,
            placeholder="搜索附魔名称或效果（空格多关键词）",
            on_change=lambda _q: self._filter_enchantments(),
            dpi=96,
        )
        self.enchantment_search.pack(fill="x")

        ench_list_wrap = tk.Frame(enchantment, bg=SURFACE)
        ench_list_wrap.pack(fill="both", expand=True)
        self.enchantment_tree = ttk.Treeview(
            ench_list_wrap,
            columns=("detail",),
            show="tree headings",
            style="Toolbox.Treeview",
            selectmode="browse",
            height=3,
        )
        self.enchantment_tree.heading("#0", text="武器附魔")
        self.enchantment_tree.heading("detail", text="说明 / 编号")
        self.enchantment_tree.column("#0", width=260, minwidth=120, stretch=True)
        self.enchantment_tree.column("detail", width=220, minwidth=100, stretch=True)
        self.enchantment_tree.bind("<Configure>", self._size_enchantment_columns)
        ench_scroll = ttk.Scrollbar(
            ench_list_wrap,
            orient="vertical",
            command=self.enchantment_tree.yview,
            style="Toolbox.Vertical.TScrollbar",
        )
        self.enchantment_tree.configure(yscrollcommand=ench_scroll.set)
        ench_scroll.pack(side="right", fill="y")
        self.enchantment_tree.pack(fill="both", expand=True)
        self.enchantment_tree.bind("<Double-1>", lambda _e: self._request_enchantment())

        # --- Tab 3: Inscriptions & Soul Stones (searchable 606-gem Treeview!) ---
        gems = tk.Frame(self._loadout_tab_host, bg=SURFACE)
        self._loadout_views["gems"] = gems

        gem_actions = tk.Frame(gems, bg=SURFACE)
        gem_actions.pack(side="bottom", fill="x", pady=(8, 0))
        self.gem_description = self._label(
            gem_actions, "点选下方灵魂石查看完整主/副属性。", muted=True, size=9
        )
        self.gem_description.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.gem_description.bind(
            "<Configure>", lambda e: e.widget.configure(wraplength=max(120, e.width - 4))
        )
        self.gem_apply = ActionButton(
            gem_actions, "装备灵魂石", self._request_gem, variant="primary", dpi=96
        )
        self.gem_apply.pack(side="right")

        slot_grid = tk.Frame(gems, bg=SURFACE)
        slot_grid.pack(fill="x", pady=(0, 8))
        slot_grid.columnconfigure(0, weight=1)
        slot_grid.columnconfigure(1, weight=1)
        self._label(slot_grid, "选择刻印", muted=True, size=9).grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self._label(slot_grid, "已解锁刻印槽", muted=True, size=9).grid(
            row=0, column=1, sticky="w"
        )
        self.inscription = ttk.Combobox(
            slot_grid, state="readonly", style="Toolbox.TCombobox", font=(FONT_FAMILY, 10)
        )
        self.inscription.grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(2, 0))
        self.inscription.bind("<<ComboboxSelected>>", lambda _e: self._update_slots())
        self.gem_slot = ttk.Combobox(
            slot_grid, state="readonly", style="Toolbox.TCombobox", font=(FONT_FAMILY, 10)
        )
        self.gem_slot.grid(row=1, column=1, sticky="ew", pady=(2, 0))
        self.gem_slot.bind("<<ComboboxSelected>>", lambda _e: self._filter_gems())

        gem_search_row = tk.Frame(gems, bg=SURFACE)
        gem_search_row.pack(fill="x", pady=(0, 6))
        self.gem_query = tk.StringVar(value="")
        self.gem_search = SearchInput(
            gem_search_row,
            variable=self.gem_query,
            placeholder="搜索灵魂石名称、主属性或副属性（如：攻击 暴击）",
            on_change=lambda _q: self._filter_gems(),
            dpi=96,
        )
        self.gem_search.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.gem_count_label = self._label(gem_search_row, "0 颗", muted=True, size=9)
        self.gem_count_label.pack(side="right")

        gem_list_wrap = tk.Frame(gems, bg=SURFACE)
        gem_list_wrap.pack(fill="both", expand=True)
        self.gem_tree = ttk.Treeview(
            gem_list_wrap,
            columns=("shape", "attrs"),
            show="tree headings",
            style="Toolbox.Treeview",
            selectmode="browse",
            height=3,
        )
        self.gem_tree.heading("#0", text="灵魂石")
        self.gem_tree.heading("shape", text="形状")
        self.gem_tree.heading("attrs", text="主属性 / 副属性")
        self.gem_tree.column("#0", width=210, minwidth=110, stretch=False)
        self.gem_tree.column("shape", width=88, minwidth=68, stretch=False, anchor="center")
        self.gem_tree.column("attrs", width=260, minwidth=140, stretch=True)
        self.gem_tree.bind("<Configure>", self._size_gem_columns)
        gem_scroll = ttk.Scrollbar(
            gem_list_wrap,
            orient="vertical",
            command=self.gem_tree.yview,
            style="Toolbox.Vertical.TScrollbar",
        )
        self.gem_tree.configure(yscrollcommand=gem_scroll.set)
        gem_scroll.pack(side="right", fill="y")
        self.gem_tree.pack(fill="both", expand=True)
        self.gem_tree.bind("<<TreeviewSelect>>", lambda _e: self._show_gem_description())
        self.gem_tree.bind("<Double-1>", lambda _e: self._request_gem())

        self._switch_loadout_tab("equipment")
        self._refresh_presets_combo()

    def _switch_loadout_tab(self, tab_key: str) -> None:
        for key, frame in self._loadout_views.items():
            if key == tab_key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()

    def _set_loadout_feedback(self, text: str, kind: str = "neutral") -> None:
        pill_text = {
            "ok": "成功",
            "warn": "提示",
            "error": "失败",
            "info": "进行中",
            "neutral": "提示",
        }.get(kind, "提示")
        fg = {
            "ok": GREEN,
            "warn": AMBER,
            "error": RED,
            "info": TEXT,
            "neutral": MUTED,
        }.get(kind, MUTED)
        self.loadout_feedback_pill.set_status(pill_text, kind)
        self.loadout_feedback.configure(text=text, fg=fg)

    # ------------------------------------------------------------------
    # Scaling & responsive layout
    # ------------------------------------------------------------------

    def set_ui_scale(self, scale: float) -> None:
        self._team_layout_scale = scale
        dpi = int(getattr(self.shell, "_monitor_dpi", 96))
        ui_scale = float(getattr(self.shell, "main_ui_scale", 1.0))
        self.tabs.set_dpi(dpi, ui_scale)
        self.equipment_kind_seg.set_dpi(dpi, ui_scale)
        for sw in self.switches.values():
            sw.set_dpi(dpi, ui_scale)
        for meter in (self.team_hp_meter, self.team_mp_meter, self.team_shield_meter):
            meter.set_dpi(dpi, ui_scale)
        for search in (self.equipment_search, self.enchantment_search, self.gem_search):
            search.set_dpi(dpi, ui_scale)
        self._layout_team(force=True)
        self._fit_roster_entries()

    def _size_equipment_columns(self, event: Any) -> None:
        width = max(240, int(event.width) - 4)
        scale = max(1.0, self._team_layout_scale)
        kind_w = min(round(78 * scale), round(width * 0.16))
        badge_w = min(round(135 * scale), round(width * 0.28))
        name_w = max(110, width - kind_w - badge_w)
        self.equipment_list.column("#0", width=name_w, minwidth=100)
        self.equipment_list.column("kind", width=kind_w, minwidth=56)
        self.equipment_list.column("badge", width=badge_w, minwidth=90)

    def _size_enchantment_columns(self, event: Any) -> None:
        width = max(220, int(event.width) - 4)
        first = round(width * 0.56)
        self.enchantment_tree.column("#0", width=first, minwidth=100)
        self.enchantment_tree.column("detail", width=max(90, width - first), minwidth=80)

    def _size_gem_columns(self, event: Any) -> None:
        width = max(260, int(event.width) - 4)
        scale = max(1.0, self._team_layout_scale)
        shape_w = min(round(76 * scale), round(width * 0.16))
        name_w = min(round(190 * scale), round(width * 0.34))
        attrs_w = max(120, width - shape_w - name_w)
        self.gem_tree.column("#0", width=name_w, minwidth=96)
        self.gem_tree.column("shape", width=shape_w, minwidth=56)
        self.gem_tree.column("attrs", width=attrs_w, minwidth=110)

    def _layout_team(self, *, force: bool = False) -> None:
        scale = self._team_layout_scale
        stacked = self.team_body.winfo_width() < round(760 * scale)
        if not force and stacked == self._team_stacked:
            return
        self._team_stacked = stacked
        roster_w = round(220 * scale)
        self.team_roster_panel.configure(width=roster_w)
        self.team_body.columnconfigure(
            0, weight=1 if stacked else 0, minsize=0 if stacked else roster_w
        )
        self.team_body.columnconfigure(1, weight=0 if stacked else 1)
        self.team_body.rowconfigure(0, weight=0 if stacked else 1)
        self.team_body.rowconfigure(1, weight=1 if stacked else 0)
        self.roster.configure(height=3 if stacked else 10)
        self.team_roster_panel.grid_configure(
            row=0,
            column=0,
            padx=0 if stacked else (0, round(10 * scale)),
            pady=(0, round(10 * scale)) if stacked else 0,
        )
        self.team_details_panel.grid_configure(
            row=1 if stacked else 0, column=0 if stacked else 1
        )

    def _size_inventory_columns(self, event: Any) -> None:
        width = max(200, int(event.width) - 4)
        first = round(width * 0.52)
        self.inventory.column("#0", width=first, minwidth=100)
        self.inventory.column("detail", width=max(100, width - first), minwidth=100)

    def qa_widgets(self) -> dict[str, tk.Misc]:
        return {
            **{f"feature_{key}_status": widget for key, widget in self.status.items()},
            **{f"feature_{key}_toggle": widget for key, widget in self.buttons.items()},
            "team_name": self.player_title,
            "team_vitals": self.player_vitals,
            "team_resources": self.player_resources,
            "team_roster": self.roster,
            "team_inventory": self.inventory,
            "loadout_current": self.current_equipment,
            "loadout_feedback": self.loadout_feedback,
            "loadout_equipment_action": self.equipment_apply,
            "loadout_enchantment_action": self.enchantment_apply,
            "loadout_gem_action": self.gem_apply,
            "loadout_gem_description": self.gem_description,
            "enhancement_title": self.enhancement_title,
            "enhancement_author": self.enhancement_author,
            "enhancement_install": self.enhancement_install,
            "enhancement_open": self.enhancement_open,
            "enhancement_remove": self.enhancement_remove,
        }

    # ------------------------------------------------------------------
    # Feature toggles & team selection
    # ------------------------------------------------------------------

    def _toggle(self, key: str) -> None:
        if self.service is None:
            return
        enabled = self.service.settings().get(key, False)
        if not enabled and not getattr(self.service, "is_demo", False) and not self.shell.ensure_game_runtime():
            self.switches[key].set(False)
            return
        try:
            self.service.set_enabled(key, not enabled)
        except GameFeatureError as error:
            messagebox.showerror("无法切换功能", str(error), parent=self.shell.root)
            self.switches[key].set(enabled)
        self._team_identity = ""
        self._catalog_identity = ""
        self.refresh()

    def _select_player(self, _event: Any = None) -> None:
        selected = self.roster.curselection()
        if selected and selected[0] < len(self._roster):
            self.selected_slot = self._roster[selected[0]]["slot"]
        self._show_player()

    def _show_player(self) -> None:
        player = next((p for p in self._roster if p["slot"] == self.selected_slot), None)
        if player is None:
            self.player_title.configure(text="开启后选择一位队友")
            self.player_role_pill.pack_forget()
            self.team_weapon_chip[1].configure(text="未同步", fg=MUTED)
            self.team_armor_chip[1].configure(text="未同步", fg=MUTED)
            self.team_hp_meter.set_values(None, None)
            self.team_mp_meter.set_values(None, None)
            self.team_shield_meter.set_values(None, None)
            self.player_vitals.configure(text="生命 —    法力 —")
            self.player_resources.configure(text="金币 —    魂晶 —    魔铁锭 —    虚灵硬币 —")
            for _tile, _k, v_lbl in self._resource_tiles.values():
                v_lbl.configure(text="—", fg=MUTED)
            for item in self.inventory.get_children(""):
                self.inventory.delete(item)
            self._inventory_tooltips.clear()
            self._inventory_identity = ""
            return

        clean_name = sanitize_nickname(player.get("name"))
        labels = ["自己"] if player.get("is_local") else []
        if player.get("is_host"):
            labels.append("房主")
        self.player_title.configure(text=clean_name)
        if labels:
            self.player_role_pill.set_status(" / ".join(labels), "accent")
            if not self.player_role_pill.winfo_manager():
                self.player_role_pill.pack(side="right", padx=(8, 0))
        else:
            self.player_role_pill.pack_forget()

        # Equipment weapon + armor
        eq = player.get("equipment") if isinstance(player.get("equipment"), dict) else None
        if eq is not None:
            w_name = inline_name(eq.get("weapon") or "")
            a_name = inline_name(eq.get("armor") or "")
            self.team_weapon_chip[1].configure(
                text=w_name or "未装备", fg=TEXT if w_name else MUTED
            )
            self.team_armor_chip[1].configure(
                text=a_name or "未装备", fg=TEXT if a_name else MUTED
            )
        else:
            self.team_weapon_chip[1].configure(text="未同步", fg=MUTED)
            self.team_armor_chip[1].configure(text="未同步", fg=MUTED)

        # Vitals (HP, MP, Shield)
        self.team_hp_meter.set_values(player.get("hp"), player.get("max_hp"), formatter=feature_value)
        self.team_mp_meter.set_values(player.get("mp"), player.get("max_mp"), formatter=feature_value)
        shield_val, shield_max = _extract_shield(player)
        self.team_shield_meter.set_values(shield_val, shield_max, formatter=feature_value)
        self.player_vitals.configure(
            text=(
                f"生命 {feature_value(player.get('hp'))} / {feature_value(player.get('max_hp'))}    "
                f"法力 {feature_value(player.get('mp'))} / {feature_value(player.get('max_mp'))}"
            )
        )

        # Resources with explicit "未同步" badges
        r = player.get("resources", {}) if isinstance(player.get("resources"), dict) else {}
        synced = player.get("resources_state") == "ready"
        res_summary_parts = []
        for key, label in (("gold", "金币"), ("crystal", "魂晶"), ("iron", "魔铁锭"), ("coins", "虚灵硬币")):
            raw_val = r.get(key) if synced else None
            formatted = feature_value(raw_val)
            res_summary_parts.append(f"{label} {formatted}")
            tile, _k, v_lbl = self._resource_tiles[key]
            if formatted == "未同步":
                tile.configure(bg=SURFACE_ALT, highlightbackground=BORDER)
                _k.configure(bg=SURFACE_ALT)
                v_lbl.configure(text="未同步", bg=SURFACE_ALT, fg=MUTED)
            else:
                tile.configure(bg=SURFACE, highlightbackground=BORDER_STRONG)
                _k.configure(bg=SURFACE)
                v_lbl.configure(text=formatted, bg=SURFACE, fg=TEXT)
        self.player_resources.configure(text="    ".join(res_summary_parts))

        # Inventory & inscriptions
        identity = json.dumps(
            [self.selected_slot, player.get("inventory_state"), player.get("items"), player.get("inscriptions")],
            ensure_ascii=False,
            sort_keys=True,
        )
        if identity == self._inventory_identity:
            return
        self._inventory_identity = identity
        previous_open = {
            item: bool(self.inventory.item(item, "open")) for item in self.inventory.get_children("")
        }
        scroll_position = self.inventory.yview()[0]
        for item in self.inventory.get_children(""):
            self.inventory.delete(item)
        self._inventory_tooltips.clear()

        bag = self.inventory.insert("", "end", iid="bag", text="随身背包", open=previous_open.get("bag", True))
        if player.get("inventory_state") != "ready":
            self.inventory.insert(bag, "end", text="背包暂不可读（等待游戏同步）")
        elif not player.get("items"):
            self.inventory.insert(bag, "end", text="未发现已同步物品")
        for idx, item in enumerate(player.get("items", [])):
            if not isinstance(item, dict):
                continue
            item_text = f"{ITEM_KIND_LABELS.get(item.get('kind'), '物品')} · {inline_name(item.get('name', '未命名物品'))}"
            detail_text = f"× {feature_value(item.get('count'))}"
            iid = f"bag-item-{idx}"
            self.inventory.insert(bag, "end", iid=iid, text=item_text, values=(detail_text,))
            self._inventory_tooltips[iid] = f"{item_text}  {detail_text}"

        for index, inscription in enumerate(player.get("inscriptions", [])):
            if not isinstance(inscription, dict):
                continue
            iid = f"inscription-{index}"
            ins_name = inline_name(inscription.get("name", ""))
            node = self.inventory.insert(
                "", "end", iid=iid, text=f"刻印 · {ins_name}", open=previous_open.get(iid, True)
            )
            for g_idx, gem in enumerate(inscription.get("gems", [])):
                if isinstance(gem, dict):
                    gem_name = inline_name(gem.get("name", "灵魂石"))
                    attrs = " / ".join(
                        inline_name(s) for s in (gem.get("main", ""), gem.get("sub", "")) if s
                    )
                    giid = f"{iid}-gem-{g_idx}"
                    self.inventory.insert(node, "end", iid=giid, text=gem_name, values=(attrs,))
                    self._inventory_tooltips[giid] = f"{gem_name}\n{attrs}" if attrs else gem_name
        self.inventory.yview_moveto(scroll_position)

    # ------------------------------------------------------------------
    # Loadout filtering (equipment, enchantments, 606+ gems)
    # ------------------------------------------------------------------

    def _filter_equipment(self) -> None:
        selected = self.equipment_list.selection()
        previous = selected[0] if selected else None
        query = self.equipment_query.get()
        kind = self.equipment_kind_seg.get()
        self._equipment_rows = []
        for row in self._loadout.get("equipment", []):
            kind_label = ITEM_KIND_LABELS.get(row.get("kind"), "")
            if kind != "all" and kind_label != kind:
                continue
            if not matches_multi_keyword(query, str(row.get("name", "")), str(row.get("id", "")), kind_label):
                continue
            self._equipment_rows.append(row)

        for iid in self.equipment_list.get_children(""):
            self.equipment_list.delete(iid)
        for row in self._equipment_rows:
            row_id = str(row.get("id", ""))
            name = inline_name(row.get("name", ""))
            kind_label = ITEM_KIND_LABELS.get(row.get("kind"), "")
            is_equipped = (
                (row.get("kind") == "Weapon" and name and name == self._equipped_weapon)
                or (row.get("kind") == "Armor" and name and name == self._equipped_armor)
            )
            badge = "★ 当前装备" if is_equipped else ""
            tags = ("equipped",) if is_equipped else ()
            self.equipment_list.insert("", "end", iid=row_id, text=name, values=(kind_label, badge), tags=tags)
        if previous and self.equipment_list.exists(previous):
            self.equipment_list.selection_set(previous)
            self.equipment_list.see(previous)
        total = len(self._loadout.get("equipment", []))
        self.equipment_count_label.configure(
            text=f"显示 {len(self._equipment_rows)} / {total} 件"
        )

    def _filter_enchantments(self) -> None:
        selected = self.enchantment_tree.selection()
        previous = selected[0] if selected else None
        query = self.enchantment_query.get()
        self._enchantment_rows = []
        for row in self._loadout.get("enchantments", []):
            name = inline_name(row.get("name", ""))
            desc = inline_name(row.get("description", "") or row.get("desc", ""))
            if not matches_multi_keyword(query, name, desc, str(row.get("id", ""))):
                continue
            self._enchantment_rows.append(row)

        for iid in self.enchantment_tree.get_children(""):
            self.enchantment_tree.delete(iid)
        for row in self._enchantment_rows:
            iid = str(row.get("id"))
            name = inline_name(row.get("name", ""))
            detail = inline_name(row.get("description", "") or row.get("desc", "")) or f"ID #{row.get('id')}"
            self.enchantment_tree.insert("", "end", iid=iid, text=name, values=(detail,))
        if previous and self.enchantment_tree.exists(previous):
            self.enchantment_tree.selection_set(previous)
            self.enchantment_tree.see(previous)
        total = len(self._loadout.get("enchantments", []))
        self.enchantment_count_label.configure(
            text=f"显示 {len(self._enchantment_rows)} / {total} 条"
        )

    @staticmethod
    def _set_choices(combo: ttk.Combobox, labels: list[str]) -> None:
        previous = combo.get()
        combo.configure(values=labels)
        if previous in labels:
            combo.set(previous)
        elif labels:
            combo.current(0)
        else:
            combo.set("")

    def _update_slots(self) -> None:
        idx = self.inscription.current()
        rows = self._loadout.get("inscriptions", [])
        if 0 <= idx < len(rows):
            self._set_choices(
                self.gem_slot,
                [
                    f"槽位 {s['slot'] + 1} · {GEM_KIND_LABELS.get(s.get('kind'), s.get('kind', ''))} · {inline_name(s.get('name', ''))}"
                    for s in rows[idx].get("slots", [])
                ],
            )
        else:
            self._set_choices(self.gem_slot, [])
        self._filter_gems()

    def _filter_gems(self) -> None:
        selected = self.gem_tree.selection()
        previous_id = selected[0] if selected else None
        inscriptions = self._loadout.get("inscriptions", [])
        i, s = self.inscription.current(), self.gem_slot.current()
        kind = (
            inscriptions[i]["slots"][s].get("kind")
            if 0 <= i < len(inscriptions) and 0 <= s < len(inscriptions[i].get("slots", []))
            else None
        )
        query = self.gem_query.get()
        all_gems = self._loadout.get("gems", [])
        self._gem_rows = [
            row
            for row in all_gems
            if (kind is None or row.get("kind") == kind)
            and matches_multi_keyword(
                query,
                str(row.get("name", "")),
                str(row.get("main", "")),
                str(row.get("sub", "")),
                GEM_KIND_LABELS.get(row.get("kind"), ""),
            )
        ]

        for iid in self.gem_tree.get_children(""):
            self.gem_tree.delete(iid)
        for row in self._gem_rows:
            iid = str(row["id"])
            name = inline_name(row.get("name", ""))
            shape = GEM_KIND_LABELS.get(row.get("kind"), str(row.get("kind", "")))
            main_txt = inline_name(row.get("main", ""))
            sub_txt = inline_name(row.get("sub", ""))
            attrs = " / ".join(part for part in (main_txt, sub_txt) if part) or "无附加属性"
            self.gem_tree.insert("", "end", iid=iid, text=name, values=(shape, attrs))

        if previous_id and self.gem_tree.exists(previous_id):
            self.gem_tree.selection_set(previous_id)
            self.gem_tree.see(previous_id)
        elif self._gem_rows:
            first_id = str(self._gem_rows[0]["id"])
            self.gem_tree.selection_set(first_id)
        self.gem_count_label.configure(text=f"{len(self._gem_rows)} / {len(all_gems)} 颗")
        self._show_gem_description()

    def _selected_gem_row(self) -> dict[str, Any] | None:
        selected = self.gem_tree.selection()
        if not selected:
            return None
        target = selected[0]
        return next((row for row in self._gem_rows if str(row.get("id")) == target), None)

    def _show_gem_description(self) -> None:
        row = self._selected_gem_row()
        if row is not None:
            self.gem_description.configure(
                text=f"主属性：{inline_name(row.get('main', '')) or '无'}  ·  副属性：{inline_name(row.get('sub', '')) or '无'}"
            )
        else:
            self.gem_description.configure(text="当前筛选没有可用灵魂石。")

    # ------------------------------------------------------------------
    # Loadout Presets (wired to GameFeatureService.list_presets / save_preset / etc.)
    # ------------------------------------------------------------------

    def _list_presets(self) -> list[dict[str, Any]]:
        if self.service is not None:
            for method_name in ("list_presets", "list_loadout_presets"):
                fn = getattr(self.service, method_name, None)
                if callable(fn):
                    try:
                        rows = fn()
                        if isinstance(rows, list):
                            return [r for r in rows if isinstance(r, dict)]
                    except (GameFeatureError, OSError, ValueError):
                        pass
        return [dict(v, name=k, id=v.get("id", k)) for k, v in self._local_presets.items()]

    def _selected_preset(self) -> dict[str, Any] | None:
        name = self.preset_var.get().strip()
        if not name:
            return None
        return next(
            (p for p in self._list_presets() if str(p.get("name", "")).strip() == name),
            None,
        )

    def _refresh_presets_combo(self, *, select_name: str | None = None) -> None:
        presets = self._list_presets()
        self._preset_names = [
            str(p.get("name", "")).strip() for p in presets if str(p.get("name", "")).strip()
        ]
        self.preset_combo.configure(values=self._preset_names)
        if select_name and select_name in self._preset_names:
            self.preset_var.set(select_name)
        elif self.preset_var.get() not in self._preset_names:
            self.preset_var.set(self._preset_names[0] if self._preset_names else "")

    def _current_preset_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        eq_sel = self.equipment_list.selection()
        if eq_sel:
            row = next((r for r in self._equipment_rows if str(r.get("id")) == eq_sel[0]), None)
            if row is not None:
                if row.get("kind") == "Armor":
                    payload["armor_id"] = row["id"]
                    payload["armor_name"] = inline_name(row.get("name", ""))
                else:
                    payload["weapon_id"] = row["id"]
                    payload["weapon_name"] = inline_name(row.get("name", ""))
        ench_sel = self.enchantment_tree.selection()
        if ench_sel:
            row = next((r for r in self._enchantment_rows if str(r.get("id")) == ench_sel[0]), None)
            if row is not None:
                payload["enchantment_id"] = row["id"]
                payload["enchantment_name"] = inline_name(row.get("name", ""))
        gem_row = self._selected_gem_row()
        i, s = self.inscription.current(), self.gem_slot.current()
        inscriptions = self._loadout.get("inscriptions", [])
        if (
            gem_row is not None
            and 0 <= i < len(inscriptions)
            and 0 <= s < len(inscriptions[i].get("slots", []))
        ):
            payload["inscription_id"] = inscriptions[i]["id"]
            payload["inscription_name"] = inline_name(inscriptions[i].get("name", ""))
            payload["gems"] = [
                {
                    "slot": inscriptions[i]["slots"][s]["slot"],
                    "gem_id": gem_row["id"],
                    "name": inline_name(gem_row.get("name", "")),
                    "main": inline_name(gem_row.get("main", "")),
                    "sub": inline_name(gem_row.get("sub", "")),
                }
            ]
        return payload

    def _save_preset(self) -> None:
        payload = self._current_preset_payload()
        if not payload:
            self._set_loadout_feedback("请先选择至少一件装备、附魔或灵魂石再保存方案。", "warn")
            return
        name = simpledialog.askstring("保存配装方案", "请输入方案名称：", parent=self.shell.root)
        if not name or not name.strip():
            self._set_loadout_feedback("已取消保存配装方案。", "neutral")
            return
        clean = name.strip()
        try:
            save_fn = getattr(self.service, "save_preset", None) or getattr(
                self.service, "save_loadout_preset", None
            )
            if callable(save_fn):
                save_fn(clean, payload)
            else:
                self._local_presets[clean] = {"id": clean, "name": clean, **payload}
        except (GameFeatureError, OSError, ValueError) as error:
            self._set_loadout_feedback(f"保存方案失败：{error}", "error")
            return
        self._refresh_presets_combo(select_name=clean)
        self._set_loadout_feedback(f"已保存配装方案「{clean}」。", "ok")

    def _apply_preset(self) -> None:
        preset = self._selected_preset()
        if preset is None:
            self._set_loadout_feedback("请先选择或保存一个配装方案。", "warn")
            return
        name = str(preset.get("name", "")).strip()
        if not self._check_camp_ready("应用配装方案"):
            return
        actions: list[tuple[str, dict[str, Any]]] = []
        for eq_key in ("weapon_id", "armor_id", "item_id"):
            if preset.get(eq_key):
                actions.append(("equipment", {"item_id": preset[eq_key]}))
        if preset.get("enchantment_id") is not None:
            actions.append(("enchantment", {"enchantment_id": preset["enchantment_id"]}))
        ins_id = preset.get("inscription_id")
        gems_list = preset.get("gems")
        if ins_id and isinstance(gems_list, list) and gems_list:
            first_gem = gems_list[0]
            if isinstance(first_gem, dict) and first_gem.get("slot") is not None and first_gem.get("gem_id") is not None:
                actions.append(
                    (
                        "gem",
                        {
                            "inscription_id": ins_id,
                            "slot": first_gem["slot"],
                            "gem_id": first_gem["gem_id"],
                        },
                    )
                )
        elif all(preset.get(k) is not None for k in ("inscription_id", "slot", "gem_id")):
            actions.append(
                (
                    "gem",
                    {
                        "inscription_id": preset["inscription_id"],
                        "slot": preset["slot"],
                        "gem_id": preset["gem_id"],
                    },
                )
            )
        if not actions:
            self._set_loadout_feedback(f"方案「{name}」不包含可应用的项目。", "warn")
            return
        if not messagebox.askyesno(
            "应用配装方案",
            f"将在营地为当前本地角色应用方案「{name}」（共 {len(actions)} 项）。\n\n是否继续？",
            parent=self.shell.root,
        ):
            return
        action, kwargs = actions[0]
        self._dispatch_request(action, confirm=False, **kwargs)
        if len(actions) > 1:
            self._set_loadout_feedback(
                f"已发送方案「{name}」首项请求；确认完成后可继续应用其余项目。", "info"
            )

    def _delete_preset(self) -> None:
        preset = self._selected_preset()
        if preset is None:
            self._set_loadout_feedback("请先选择要删除的配装方案。", "warn")
            return
        name = str(preset.get("name", "")).strip()
        preset_id = str(preset.get("id", name))
        if not messagebox.askyesno("删除方案", f"确定删除配装方案「{name}」吗？", parent=self.shell.root):
            return
        try:
            del_fn = getattr(self.service, "delete_preset", None) or getattr(
                self.service, "delete_loadout_preset", None
            )
            if callable(del_fn):
                del_fn(preset_id)
            else:
                self._local_presets.pop(name, None)
        except (GameFeatureError, OSError, ValueError) as error:
            self._set_loadout_feedback(f"删除失败：{error}", "error")
            return
        self._refresh_presets_combo()
        self._set_loadout_feedback(f"已删除配装方案「{name}」。", "ok")

    def _export_preset(self) -> None:
        preset = self._selected_preset()
        if preset is None:
            self._set_loadout_feedback("请先选择要导出的配装方案。", "warn")
            return
        name = str(preset.get("name", "")).strip()
        preset_id = str(preset.get("id", name))
        target = filedialog.asksaveasfilename(
            parent=self.shell.root,
            title=f"导出配装方案：{name}",
            defaultextension=".json",
            initialfile=f"{name}.json",
            filetypes=(("JSON 方案文件", "*.json"), ("所有文件", "*.*")),
        )
        if not target:
            return
        try:
            exp_fn = getattr(self.service, "export_preset", None) or getattr(
                self.service, "export_loadout_preset", None
            )
            if callable(exp_fn):
                exp_fn(preset_id, Path(target))
            else:
                Path(target).write_text(
                    json.dumps(preset, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
        except (GameFeatureError, OSError, ValueError) as error:
            self._set_loadout_feedback(f"导出失败：{error}", "error")
            return
        self._set_loadout_feedback(f"方案「{name}」已导出至 {Path(target).name}。", "ok")

    def _import_preset(self) -> None:
        source = filedialog.askopenfilename(
            parent=self.shell.root,
            title="导入配装方案",
            filetypes=(("JSON 方案文件", "*.json"), ("所有文件", "*.*")),
        )
        if not source:
            return
        try:
            imp_fn = getattr(self.service, "import_preset", None) or getattr(
                self.service, "import_loadout_preset", None
            )
            if callable(imp_fn):
                imported = imp_fn(Path(source))
                imported_name = imported.get("name") if isinstance(imported, dict) else str(imported)
            else:
                data = json.loads(Path(source).read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict) or not str(data.get("name", "")).strip():
                    raise GameFeatureError("方案文件缺少有效名称")
                imported_name = str(data["name"]).strip()
                self._local_presets[imported_name] = data
        except (GameFeatureError, OSError, ValueError, json.JSONDecodeError) as error:
            self._set_loadout_feedback(f"导入失败：{error}", "error")
            return
        self._refresh_presets_combo(select_name=imported_name)
        self._set_loadout_feedback(f"已导入配装方案「{imported_name}」。", "ok")

    # ------------------------------------------------------------------
    # Loadout requests with immediate inline feedback
    # ------------------------------------------------------------------

    def _check_camp_ready(self, action_label: str) -> bool:
        if self.service is None:
            self._set_loadout_feedback("配装服务暂不可用。", "error")
            return False
        if not self.service.settings().get("loadout_enabled", False):
            self._set_loadout_feedback(f"配装助手已关闭，请先开启后再{action_label}。", "warn")
            return False
        game_pid = (
            self.service.demo_pid
            if getattr(self.service, "is_demo", False)
            else self.shell.keyboard.game_process_id
        )
        if game_pid is None:
            self._set_loadout_feedback(f"游戏未运行，请先启动游戏并进入营地后再{action_label}。", "warn")
            return False
        snapshot = self.service.snapshot(game_pid)
        if snapshot.state != "ready" or snapshot.loadout is None:
            self._set_loadout_feedback(f"正在等待游戏同步目录（{snapshot.detail}）。", "warn")
            return False
        if snapshot.loadout.get("in_camp") is not True:
            self._set_loadout_feedback(f"需在营地内才能{action_label}；请返回营地后重试。", "warn")
            return False
        return True

    def _dispatch_request(self, action: str, *, confirm: bool = True, **selection: Any) -> None:
        if self.service is None:
            return
        game_pid = (
            self.service.demo_pid
            if getattr(self.service, "is_demo", False)
            else self.shell.keyboard.game_process_id
        )
        if game_pid is None:
            self._set_loadout_feedback("游戏未运行，需在营地内使用配装助手。", "warn")
            return
        if confirm and not messagebox.askyesno(
            "确认配装",
            "将对当前本地角色应用所选配装。仅在营地执行。\n\n是否继续？",
            parent=self.shell.root,
        ):
            self._set_loadout_feedback("已取消本次配装操作。", "neutral")
            return
        try:
            req_id = self.service.request(action, game_pid, **selection)
        except GameFeatureError as error:
            self._set_loadout_feedback(str(error), "error")
        else:
            self._pending_request_id = req_id
            self._pending_request_started_at = time.monotonic()
            self._result_identity = ""
            self._set_loadout_feedback("已发送配装请求，正在等待游戏确认（需在营地内）…", "info")

    def _request_equipment(self) -> None:
        selected = self.equipment_list.selection()
        if not selected:
            self._set_loadout_feedback("请先在装备列表中选择一件武器或护甲。", "warn")
            return
        if not self._check_camp_ready("获得所选装备"):
            return
        self._dispatch_request("equipment", item_id=selected[0])

    def _request_enchantment(self) -> None:
        selected = self.enchantment_tree.selection()
        if not selected:
            self._set_loadout_feedback("请先在附魔列表中选择一条附魔。", "warn")
            return
        row = next((r for r in self._enchantment_rows if str(r.get("id")) == selected[0]), None)
        if row is None:
            self._set_loadout_feedback("所选附魔已不在当前列表中，请重新选择。", "warn")
            return
        if not self._check_camp_ready("应用武器附魔"):
            return
        self._dispatch_request("enchantment", enchantment_id=row["id"])

    def _request_gem(self) -> None:
        row = self._selected_gem_row()
        if row is None:
            self._set_loadout_feedback("请先在列表中选择一颗已有灵魂石。", "warn")
            return
        i, s = self.inscription.current(), self.gem_slot.current()
        inscriptions = self._loadout.get("inscriptions", [])
        if not (0 <= i < len(inscriptions) and 0 <= s < len(inscriptions[i].get("slots", []))):
            self._set_loadout_feedback("请先选择有效的刻印与已解锁刻印槽。", "warn")
            return
        if not self._check_camp_ready("装备灵魂石"):
            return
        self._dispatch_request(
            "gem",
            inscription_id=inscriptions[i]["id"],
            slot=inscriptions[i]["slots"][s]["slot"],
            gem_id=row["id"],
        )

    # ------------------------------------------------------------------
    # Refresh loop
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        page = getattr(self.shell, "current_page", "home")
        if page == "enhancement":
            descriptor = self.shell.mod_manager.descriptor("enhancement-plan")
            status = self.shell.mod_manager.status("enhancement-plan")
            self.enhancement_title.configure(
                text=f"{descriptor.display.name}  v{descriptor.display.version}"
            )
            self.enhancement_author.configure(text=f"原作者：{descriptor.display.author}")
            self.enhancement_summary.configure(text=descriptor.display.summary)
            self.enhancement_usage.configure(text=descriptor.display.usage_hint)
            self.enhancement_state.configure(
                text="已启用 · 安装/升级后需重启游戏" if status.installed else "默认关闭 · 按需安装后启用"
            )
            self.enhancement_install.configure(
                text="更新 / 重装" if status.present else "启用 / 安装",
                state="disabled" if self.shell._mod_busy else "normal",
            )
            if isinstance(self.enhancement_install, ActionButton):
                self.enhancement_install.set_variant("secondary" if status.installed else "primary")
            if isinstance(self.enhancement_open, ActionButton):
                self.enhancement_open.set_variant("primary" if status.installed else "soft")
            self.enhancement_open.configure(
                state="normal" if status.installed and not self.shell._mod_busy else "disabled"
            )
            self.enhancement_remove.configure(
                state="normal" if status.present and not self.shell._mod_busy else "disabled"
            )
            return

        if self.service is None or page not in {"team", "loadout"}:
            return
        settings = self.service.settings()
        snapshot = self.service.snapshot(self.shell.keyboard.game_process_id)
        key = "team_enabled" if page == "team" else "loadout_enabled"
        enabled = bool(settings.get(key, False))

        self.switches[key].set(enabled)
        btn = self.buttons[key]
        if isinstance(btn, ActionButton):
            btn.configure(text="已开启" if enabled else "开启功能")
            btn.set_variant("subtle" if enabled else "primary")

        pill = self.status_pills[key]
        if not enabled:
            pill.set_status("已关闭", "neutral")
            self.status[key].configure(text="开启后自动与游戏同步", fg=MUTED)
        elif snapshot.state == "ready":
            pill.set_status("● 已同步", "ok")
            self.status[key].configure(text=snapshot.detail, fg=TEXT)
        elif snapshot.state in {"stale", "invalid"}:
            pill.set_status("▲ 同步异常", "warn")
            self.status[key].configure(text=snapshot.detail, fg=AMBER)
        else:
            pill.set_status("● 等待连接", "info")
            self.status[key].configure(text=snapshot.detail, fg=TEXT_SECONDARY)

        if page == "team":
            team = list(snapshot.team) if enabled and snapshot.state == "ready" else []
            self.roster_count_pill.set_status(f"{len(team)} 人", "ok" if team else "neutral")
            identity = json.dumps(team, ensure_ascii=False, sort_keys=True)
            if identity != self._team_identity:
                self._team_identity = identity
                old_selected = self.selected_slot
                self._roster = team
                roster_identity = json.dumps(
                    [(p["slot"], sanitize_nickname(p.get("name")), p.get("is_local")) for p in team],
                    ensure_ascii=False,
                )
                if roster_identity != self._roster_identity:
                    self._roster_identity = roster_identity
                    self._roster_full_labels = [
                        ("自己 · " if p.get("is_local") else f"P{p['slot'] + 1} · ")
                        + sanitize_nickname(p.get("name"))
                        for p in team
                    ]
                    self._fit_roster_entries()
                    matched_idx = next(
                        (i for i, p in enumerate(team) if p["slot"] == old_selected),
                        0 if team else None,
                    )
                    if matched_idx is not None:
                        self.roster.selection_clear(0, "end")
                        self.roster.selection_set(matched_idx)
                self._select_player()
            return

        # Loadout refresh
        usable = enabled and snapshot.state == "ready" and snapshot.loadout is not None
        in_camp = bool(usable and snapshot.loadout and snapshot.loadout.get("in_camp") is True)
        local = next((player for player in snapshot.team if player.get("is_local")), None)
        if enabled and local is not None and isinstance(local.get("equipment"), dict):
            eq = local["equipment"]
            self._equipped_weapon = inline_name(eq.get("weapon") or "")
            self._equipped_armor = inline_name(eq.get("armor") or "")
            self.current_equipment.configure(
                text=f"当前武器：{self._equipped_weapon or '未装备'}    当前护甲：{self._equipped_armor or '未装备'}"
            )
        else:
            self._equipped_weapon = ""
            self._equipped_armor = ""
            self.current_equipment.configure(
                text="当前装备：等待游戏连接" if enabled else "配装助手已关闭"
            )

        if not enabled:
            self.camp_status_pill.set_status("功能已关闭", "neutral")
        elif not usable:
            self.camp_status_pill.set_status("等待游戏目录", "neutral")
        elif in_camp:
            self.camp_status_pill.set_status("● 营地就绪", "ok")
        else:
            self.camp_status_pill.set_status("需在营地内", "warn")

        # Keep buttons clickable for immediate inline feedback; visually reflect camp readiness
        for action_btn in (self.equipment_apply, self.enchantment_apply, self.gem_apply, self.preset_apply_btn):
            if isinstance(action_btn, ActionButton):
                action_btn.set_variant("primary" if in_camp else "secondary")

        rows = snapshot.loadout if usable and snapshot.loadout is not None else {}
        identity = json.dumps(
            [rows, self._equipped_weapon, self._equipped_armor],
            ensure_ascii=False,
            sort_keys=True,
        )
        if identity != self._catalog_identity:
            self._catalog_identity = identity
            self._loadout = rows
            self._filter_equipment()
            self._filter_enchantments()
            self._set_choices(
                self.inscription, [inline_name(r.get("name", "")) for r in rows.get("inscriptions", [])]
            )
            self._update_slots()

        game_pid = (
            self.service.demo_pid
            if getattr(self.service, "is_demo", False)
            else self.shell.keyboard.game_process_id
        )
        if game_pid is not None:
            result = self.service.result(game_pid)
            if result and result.get("request_id") != self._result_identity:
                self._result_identity = str(result.get("request_id", ""))
                self._pending_request_started_at = None
                self._pending_request_id = None
                ok = result.get("state") == "complete"
                self._set_loadout_feedback(result.get("message", ""), "ok" if ok else "error")
            elif self._pending_request_started_at is not None:
                elapsed = time.monotonic() - self._pending_request_started_at
                if elapsed >= 30.0:
                    self._pending_request_started_at = None
                    self._set_loadout_feedback(
                        "已等待超过 30 秒仍未收到游戏回执（需在营地内且角色就绪），请先在游戏内核对结果。",
                        "warn",
                    )
                elif elapsed >= 10.0:
                    self._set_loadout_feedback(
                        f"仍在等待游戏确认（已等待 {int(elapsed)} 秒，请确认角色位于营地内）…",
                        "info",
                    )
