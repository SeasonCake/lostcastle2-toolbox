from __future__ import annotations

from typing import Any


MOD_CATEGORIES = {
    "all": "全部功能",
    "combat": "战斗与召唤",
    "loadout": "装备与刻印",
    "loot": "掉落与资源",
    "information": "信息与面板",
    "room": "房间与联机",
    "appearance": "外观与特效",
    "utility": "其他工具",
}

MOD_CATEGORY_IDS = {
    "loadout": {
        "soul-stone-trainer",
        "weapon-picker",
        "inscription-soulstone-manager",
        "all-inscriptions",
        "item-ban-freenix",
        "multi-resonance",
        "alchemy-capacity",
        "fire-dragon-synthesis",
        "unique-weapon-perks",
        "build-master",
        "hex-body-inscription",
        "pinned-first-inscription",
        "ethereal-toolbox",
        "midrun-inscription-switch",
        "midrun-weapon-pool",
        "random-equipment",
        "soul-inscription-limit",
    },
    "loot": {
        "gold-editor-f5",
        "resource-transfer-f1",
        "loot-combat-enhancement",
        "chest-drop-enhancement",
        "no-soulstone-drops",
        "entrance-free-refresh",
        "curse-coin",
        "monster-treasure",
        "hex-body-curse-reverse",
        "hex-body-treasure",
        "camp-black-market",
        "chest-multiplier",
        "start-backpack-drop",
        "stage-shop-optimizer",
        "treasure-enhance-mix",
        "cursed-coin-weight-ban",
    },
    "information": {
        "player-live-stats",
        "inventory-source-panel",
        "unified-tools",
        "damage-meter",
        "evil-spirit-stack",
        "team-stats",
        "treasure-drop-weight",
    },
    "room": {
        "max-players-16",
        "multiplayer-room-fix",
        "room-type-reforger",
        "room-prefix",
        "welcome-message",
        "stage-countdown",
        "boss-cinematic-free",
    },
    "appearance": {
        "hide-weapon-fx",
        "purple-critical-damage",
        "armor-transmog",
        "staff-skin-swap",
        "nightmare-doll-skin",
        "hand-color-white",
        "summon-model-swap",
        "smile-forever",
        "werewolf-music",
        "flashing-color-name",
        "little-dinosaur-stage",
    },
    "utility": {
        "enhancement-plan",
        "camp-cannon-anywhere",
    },
    "combat": {
        "player-auto-reborn",
        "lightning-enhance-plate",
        "dynamic-hp",
        "not-drug-god",
        "hex-augment",
        "fire-dragon-enhancement",
        "dual-blades-overhaul",
        "icebound-wand-tuner",
        "tornado-greatsword",
        "master-craftsman-cannon",
        "dark-matter-black-hole",
        "goblin-cannon-dark-matter",
        "thunder-hammer-summon",
        "coil-summon-bobo",
        "bobo-staff",
        "evilstone-power-duration",
        "ice-system-enhancement",
        "armor-enhancement",
        "curse-treasure-enhancement",
        "desert-marauder-combo",
        "inspire-duration",
        "boss-hpbar-steady",
        "chaos-charge-fix",
        "golden-rescue",
        "spark-activator",
        "npc-recruit-unlimited",
        "demon-invasion",
        "brain-core-boost",
        "golem-shield-boost",
        "sword-break-block-buff",
        "ice-pillar-enhancement",
        "nightfall-bow-boost",
        "summon-balance",
        "evil-fire-crusher-summon",
        "hideyoshi-summon",
        "reaper-summon",
        "reinforce-hideyoshi",
        "client-armor-enhancement",
        "mech-attack-inherit",
        "thunder-spirit-summon",
        "cannon-resonance-alt",
        "reaper-contract",
        "burst-bow",
        "redstone-carver",
        "kalion-spear",
        "poison-fog-cap",
        "shadow-lantern-enhancement",
        "niya-summon",
        "hex-body-core",
        "hex-body-otherworld",
        "hex-body-sin-trial",
        "hex-body-lord-anger",
        "rune-slash-bleed",
        "hp-multiplier",
        "medic-dragon-rescue",
        "wolf-axe-smooth",
        "torrent-katana-smooth",
        "evil-spirit-fusion",
        "ice-fire-dance-toggle",
        "furnace-lance-special",
        "furnace-lance-overhaul",
        "element-crown-linkage",
        "wood-katana-armory",
        "max-hp-lock-50",
        "chaos-blade-stationary",
    },
}


def mod_category(mod_id: str) -> str:
    for category, ids in MOD_CATEGORY_IDS.items():
        if mod_id in ids:
            return category
    return "utility"


def matches_mod_query(
    descriptor: Any,
    query: str,
    *,
    category: str = "all",
    include_outdated: bool = True,
) -> bool:
    """Return True if descriptor matches category, outdated toggle, and space-separated keywords."""

    if category != "all" and mod_category(descriptor.mod_id) != category:
        return False
    operation = getattr(descriptor, "operation", None)
    if not include_outdated and getattr(operation, "compat_status", "static_ok") == "outdated_1201":
        return False
    tokens = [token for token in query.strip().casefold().split() if token]
    if not tokens:
        return True
    display = descriptor.display
    hotkeys = " ".join(getattr(operation, "hotkeys", ()) or ())
    suite_id = getattr(operation, "suite_id", "") or ""
    haystack = "\n".join(
        (
            descriptor.mod_id,
            display.name,
            display.version,
            display.author,
            display.summary,
            display.usage_hint,
            hotkeys,
            suite_id,
            MOD_CATEGORIES[mod_category(descriptor.mod_id)],
        )
    ).casefold()
    return all(token in haystack for token in tokens)


def filter_mods(
    entries: Any,
    query: str,
    category: str,
    *,
    include_outdated: bool = True,
) -> list[Any]:
    return [
        descriptor
        for descriptor in entries
        if matches_mod_query(
            descriptor, query, category=category, include_outdated=include_outdated
        )
    ]
