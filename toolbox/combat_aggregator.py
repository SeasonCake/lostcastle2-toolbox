from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Mapping


SCHEMA_VERSION = 2
DEFAULT_DPS_WINDOW_MS = 10_000
MIN_DPS_INTERVAL_MS = 1_000
DEFAULT_ENDED_RETENTION_MS: int | None = None
VALID_ROOM_INDICES = frozenset((*range(0, 11), 99, 100, 101))
VALID_TRANSPORT_STATES = frozenset({"connecting", "disconnected", "stale", "error"})


def monotonic_milliseconds() -> int:
    return max(0, round(time.monotonic() * 1_000))


class CombatEventError(ValueError):
    """Raised when an event violates the runtime aggregation contract."""


class SessionMismatchError(CombatEventError):
    """Raised when data from another session arrives without a start boundary."""


class SequenceError(CombatEventError):
    """Raised when sequence or monotonic time moves backwards."""


@dataclass(frozen=True)
class SourceInfo:
    token: str
    label: str
    category: str
    resource: str = "unknown"
    effect_kind: str = "unknown"
    known: bool = False


class SourceRegistry:
    def __init__(self, entries: Mapping[str, SourceInfo] | None = None) -> None:
        self._entries = dict(entries or {})

    @classmethod
    def from_file(cls, path: Path) -> SourceRegistry:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        if payload.get("schema_version") != 1:
            raise CombatEventError("Unsupported combat source registry version.")
        raw_entries = payload.get("entries")
        if not isinstance(raw_entries, dict):
            raise CombatEventError("Combat source registry entries must be an object.")
        entries: dict[str, SourceInfo] = {}
        for token, raw in raw_entries.items():
            if not isinstance(token, str) or not token or not isinstance(raw, dict):
                raise CombatEventError("Invalid combat source registry entry.")
            label = raw.get("label")
            category = raw.get("category")
            if not isinstance(label, str) or not label or not isinstance(category, str) or not category:
                raise CombatEventError(f"Invalid combat source metadata for {token!r}.")
            entries[token] = SourceInfo(
                token=token,
                label=label,
                category=category,
                resource=str(raw.get("resource", "unknown")),
                effect_kind=str(raw.get("effect_kind", "unknown")),
                known=True,
            )
        return cls(entries)

    def resolve(self, token: str | None) -> SourceInfo:
        key = token if token not in {None, "", "null"} else "<none>"
        known = self._entries.get(key)
        if known is not None:
            return known
        if key == "<none>":
            return SourceInfo(key, "未提供来源", "unknown")
        return SourceInfo(key, f"未知来源 · {key}", "unknown")


@dataclass(frozen=True)
class ScenarioInfo:
    scenario_id: str
    label_zh_cn: str
    label_en: str
    enum_value: int | None = None
    stage_level: int | None = None
    known: bool = False


class ScenarioRegistry:
    """Versioned map-name data, kept separate from room/session identity."""

    def __init__(
        self,
        entries: Mapping[str, ScenarioInfo] | None = None,
        active_campaign_routes: Mapping[int, tuple[str, ...]] | None = None,
    ) -> None:
        self._entries = dict(entries or {})
        self._active_campaign_routes = dict(active_campaign_routes or {})

    @classmethod
    def from_file(cls, path: Path) -> ScenarioRegistry:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        if payload.get("schema_version") != 1:
            raise CombatEventError("Unsupported game location registry version.")
        raw_entries = payload.get("entries")
        if not isinstance(raw_entries, dict):
            raise CombatEventError("Game location registry entries must be an object.")
        entries: dict[str, ScenarioInfo] = {}
        for scenario_id, raw in raw_entries.items():
            if not isinstance(scenario_id, str) or not scenario_id or not isinstance(raw, dict):
                raise CombatEventError("Invalid game location registry entry.")
            label_zh_cn = raw.get("label_zh_cn")
            label_en = raw.get("label_en")
            stage_level = raw.get("stage_level")
            enum_value = raw.get("enum_value")
            if not isinstance(label_zh_cn, str) or not label_zh_cn:
                raise CombatEventError(f"Invalid Chinese location label for {scenario_id!r}.")
            if not isinstance(label_en, str) or not label_en:
                raise CombatEventError(f"Invalid English location label for {scenario_id!r}.")
            if stage_level is not None and (
                type(stage_level) is not int or not 0 <= stage_level <= 6
            ):
                raise CombatEventError(f"Invalid stage level for {scenario_id!r}.")
            if enum_value is not None and type(enum_value) is not int:
                raise CombatEventError(f"Invalid scenario enum value for {scenario_id!r}.")
            entries[scenario_id] = ScenarioInfo(
                scenario_id=scenario_id,
                label_zh_cn=label_zh_cn,
                label_en=label_en,
                enum_value=enum_value,
                stage_level=stage_level,
                known=True,
            )
        raw_routes = payload.get("active_campaign_routes")
        if not isinstance(raw_routes, dict):
            raise CombatEventError("Active campaign routes must be an object.")
        active_campaign_routes: dict[int, tuple[str, ...]] = {}
        for raw_stage_level, raw_scenario_ids in raw_routes.items():
            try:
                stage_level = int(raw_stage_level)
            except (TypeError, ValueError) as exception:
                raise CombatEventError("Invalid campaign route stage level.") from exception
            if str(stage_level) != raw_stage_level or not 1 <= stage_level <= 6:
                raise CombatEventError("Invalid campaign route stage level.")
            if (
                not isinstance(raw_scenario_ids, list)
                or not raw_scenario_ids
                or not all(
                    isinstance(scenario_id, str) and scenario_id
                    for scenario_id in raw_scenario_ids
                )
                or len(raw_scenario_ids) != len(set(raw_scenario_ids))
            ):
                raise CombatEventError(
                    f"Invalid campaign route list for stage {stage_level}."
                )
            for scenario_id in raw_scenario_ids:
                scenario = entries.get(scenario_id)
                if scenario is None or scenario.stage_level != stage_level:
                    raise CombatEventError(
                        f"Campaign route {scenario_id!r} does not match stage {stage_level}."
                    )
            active_campaign_routes[stage_level] = tuple(raw_scenario_ids)
        if set(active_campaign_routes) != set(range(1, 7)):
            raise CombatEventError("Campaign routes must define stages 1 through 6.")
        return cls(entries, active_campaign_routes)

    def route_ids_for_stage(self, stage_level: int) -> tuple[str, ...]:
        return self._active_campaign_routes.get(stage_level, ())

    def resolve(self, scenario_id: str | None) -> ScenarioInfo:
        key = scenario_id if scenario_id not in {None, "", "null"} else "<none>"
        known = self._entries.get(key)
        if known is not None:
            return known
        if key == "<none>":
            return ScenarioInfo(key, "未知地图", "Unknown map")
        return ScenarioInfo(key, f"未知地图 · {key}", f"Unknown map · {key}")


@dataclass
class SourceTotals:
    damage_dealt: int = 0
    boss_damage: int = 0
    effective_healing: float = 0.0
    hp_loss_other: float = 0.0
    mp_spent: float = 0.0
    mp_gained: float = 0.0
    blocked_attempts: int = 0
    effect_event_count: int = 0
    trigger_count: int = 0


@dataclass
class PlayerTotals:
    player_slot: int | None = None
    is_local: bool = False
    active: bool = False
    damage_dealt: int = 0
    boss_damage: int = 0
    live_damage: int | None = None
    live_boss_damage: int | None = None
    live_observed_damage_anchor: int | None = None
    live_observed_boss_anchor: int | None = None
    last_live_damage: int | None = None
    last_live_boss_damage: int | None = None
    last_live_observed_damage_anchor: int | None = None
    last_live_observed_boss_anchor: int | None = None
    official_damage: int | None = None
    official_boss_damage: int | None = None
    official_taken_damage: int | None = None
    reset_live_damage_offset: int = 0
    reset_live_boss_offset: int = 0
    reset_official_damage_offset: int = 0
    reset_official_boss_offset: int = 0
    reset_official_taken_offset: int = 0


@dataclass(frozen=True)
class CombatSnapshot:
    session_id: str | None
    connection_state: str
    diagnostic_warning: str | None
    current_room_id: str | None
    current_stage_level: int | None
    current_scenario_id: str | None
    current_scenario_label: str | None
    current_room_index: int | None
    current_map_file_name: str | None
    last_sequence: int | None
    last_monotonic_ms: int | None
    total_damage: int
    recent_dps: float
    boss_damage: int
    live_damage_complete: bool
    live_boss_damage_complete: bool
    official_damage_complete: bool
    official_boss_damage_complete: bool
    official_taken_damage_complete: bool
    personal_damage: int
    personal_recent_dps: float
    personal_boss_damage: int
    taken_settlement_damage: int
    hp_damage_taken: float
    mitigated_damage: float
    overkill_damage: float
    effective_healing: float
    hp_loss_other: float
    mp_spent: float
    mp_gained: float
    mp_net: float
    resource_blocked_attempts: int
    resource_overflow: float
    shield_absorbs: int
    shield_layers_consumed: float
    effect_stacks: dict[str, float]
    checkpoint_totals: dict[str, float]
    unknown_sources: dict[str, int]
    source_breakdown: dict[str, dict[str, Any]]
    personal_source_breakdown: dict[str, dict[str, Any]]
    detected_player_count: int
    player_breakdown: dict[str, dict[str, Any]]
    unattributed_damage: int
    unattributed_boss_damage: int
    data_incomplete: bool = False
    data_gap_count: int = 0
    last_data_gap: str | None = None
    display_scope: str = "total"
    recent_10s_dps: float = 0.0
    personal_recent_10s_dps: float = 0.0
    boss_dps: float = 0.0
    personal_boss_dps: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CombatAggregator:
    registry: SourceRegistry = field(default_factory=SourceRegistry)
    scenario_registry: ScenarioRegistry = field(default_factory=ScenarioRegistry)
    dps_window_ms: int = DEFAULT_DPS_WINDOW_MS
    ended_retention_ms: int | None = DEFAULT_ENDED_RETENTION_MS
    clock_ms: Callable[[], int] = field(
        default=monotonic_milliseconds,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        self._lock = threading.RLock()
        if self.dps_window_ms <= 0:
            raise ValueError("dps_window_ms must be positive")
        if self.ended_retention_ms is not None and self.ended_retention_ms < 0:
            raise ValueError("ended_retention_ms must not be negative")
        self.reset()

    def reset(self, session_id: str | None = None) -> None:
        with self._lock:
            self._reset_locked(session_id)

    def reset_run(self) -> CombatSnapshot:
        """Zero out combat metrics (e.g., Training Room DPS test) while keeping session & sequence state."""
        with self._lock:
            saved_room = (
                self.current_room_id,
                self.current_stage_level,
                self.current_scenario_id,
                self.current_scenario_label,
                self.current_room_index,
                self.current_map_file_name,
            )
            saved_roster_seen = self._party_roster_seen
            saved_taken_settlement = self.taken_settlement_damage
            saved_players = [
                (
                    player_id,
                    totals.player_slot,
                    totals.is_local,
                    totals.active,
                    totals.damage_dealt,
                    totals.boss_damage,
                    totals.live_damage,
                    totals.live_boss_damage,
                    totals.live_observed_damage_anchor,
                    totals.live_observed_boss_anchor,
                    totals.last_live_damage,
                    totals.last_live_boss_damage,
                    totals.last_live_observed_damage_anchor,
                    totals.last_live_observed_boss_anchor,
                    totals.official_damage,
                    totals.official_boss_damage,
                    totals.official_taken_damage,
                    totals.reset_live_damage_offset,
                    totals.reset_live_boss_offset,
                    totals.reset_official_damage_offset,
                    totals.reset_official_boss_offset,
                    totals.reset_official_taken_offset,
                )
                for player_id, totals in self._player_totals.items()
                if totals.active or not saved_roster_seen
            ]
            self.data_gap_count = 0
            self.last_data_gap = None
            self._clear_session_metrics()
            (
                self.current_room_id,
                self.current_stage_level,
                self.current_scenario_id,
                self.current_scenario_label,
                self.current_room_index,
                self.current_map_file_name,
            ) = saved_room
            self._party_roster_seen = saved_roster_seen
            for (
                player_id,
                slot,
                is_local,
                active,
                obs_dmg,
                obs_boss,
                live_dmg,
                live_boss,
                live_obs_dmg_anchor,
                live_obs_boss_anchor,
                last_live_dmg,
                last_live_boss,
                last_live_obs_dmg_anchor,
                last_live_obs_boss_anchor,
                off_dmg,
                off_boss,
                off_taken,
                prev_live_off,
                prev_live_boss_off,
                prev_off_off,
                prev_off_boss_off,
                prev_off_taken_off,
            ) in saved_players:
                entry = self._player_totals[player_id]
                entry.player_slot = slot
                entry.is_local = is_local
                entry.active = active
                eff_live_dmg = live_dmg if live_dmg is not None else last_live_dmg
                eff_live_dmg_anchor = (
                    live_obs_dmg_anchor if live_dmg is not None else last_live_obs_dmg_anchor
                )
                eff_live_boss = live_boss if live_boss is not None else last_live_boss
                eff_live_boss_anchor = (
                    live_obs_boss_anchor if live_boss is not None else last_live_obs_boss_anchor
                )
                live_cur_dmg = (
                    eff_live_dmg
                    + max(0, obs_dmg - (eff_live_dmg_anchor if eff_live_dmg_anchor is not None else obs_dmg))
                    if eff_live_dmg is not None
                    else None
                )
                live_cur_boss = (
                    eff_live_boss
                    + max(0, obs_boss - (eff_live_boss_anchor if eff_live_boss_anchor is not None else obs_boss))
                    if eff_live_boss is not None
                    else None
                )
                # P1-7: Carry unified cumulative baselines across live->official transition.
                if live_cur_dmg is not None and off_dmg is not None:
                    new_live_off = prev_live_off + live_cur_dmg
                    new_off_off = prev_off_off + off_dmg
                elif live_cur_dmg is not None:
                    new_live_off = prev_live_off + live_cur_dmg
                    new_off_off = max(prev_off_off, new_live_off)
                elif off_dmg is not None:
                    new_off_off = prev_off_off + off_dmg
                    new_live_off = max(prev_live_off, new_off_off)
                else:
                    new_live_off = prev_live_off + obs_dmg
                    new_off_off = prev_off_off + obs_dmg

                if live_cur_boss is not None and off_boss is not None:
                    new_live_boss_off = prev_live_boss_off + live_cur_boss
                    new_off_boss_off = prev_off_boss_off + off_boss
                elif live_cur_boss is not None:
                    new_live_boss_off = prev_live_boss_off + live_cur_boss
                    new_off_boss_off = max(prev_off_boss_off, new_live_boss_off)
                elif off_boss is not None:
                    new_off_boss_off = prev_off_boss_off + off_boss
                    new_live_boss_off = max(prev_live_boss_off, new_off_boss_off)
                else:
                    new_live_boss_off = prev_live_boss_off + obs_boss
                    new_off_boss_off = prev_off_boss_off + obs_boss

                if off_taken is not None:
                    new_off_taken_off = prev_off_taken_off + off_taken
                elif is_local:
                    new_off_taken_off = prev_off_taken_off + saved_taken_settlement
                else:
                    new_off_taken_off = prev_off_taken_off

                entry.reset_live_damage_offset = new_live_off
                entry.reset_live_boss_offset = new_live_boss_off
                entry.reset_official_damage_offset = new_off_off
                entry.reset_official_boss_offset = new_off_boss_off
                entry.reset_official_taken_offset = new_off_taken_off
                if live_dmg is not None:
                    entry.live_damage = 0
                    entry.live_observed_damage_anchor = 0
                if live_boss is not None:
                    entry.live_boss_damage = 0
                    entry.live_observed_boss_anchor = 0
            return self._snapshot_locked(None)

    def _reset_locked(self, session_id: str | None) -> None:
        self.session_id = session_id
        self.data_gap_count = 0
        self.last_data_gap: str | None = None
        self.connection_state = "disconnected"
        self.last_sequence: int | None = None
        self.last_monotonic_ms: int | None = None
        self._last_event_received_clock_ms: int | None = None
        self._seen_event_ids: set[str] = set()
        self._seen_sequences: dict[int, str] = {}
        self._ended_at_clock_ms: int | None = None
        self._ended_metrics_cleared = False
        self._clear_session_metrics()

    def _clear_session_metrics(self) -> None:
        self.current_room_id: str | None = None
        self.diagnostic_warning: str | None = None
        self._diagnostic_warning_rooms_remaining = 0
        self.current_stage_level: int | None = None
        self.current_scenario_id: str | None = None
        self.current_scenario_label: str | None = None
        self.current_room_index: int | None = None
        self.current_map_file_name: str | None = None
        self._recent_damage: deque[tuple[int, int, str | None]] = deque()
        self._observed_dps_started_ms: int | None = None
        self._observed_player_dps_started_ms: dict[str, int] = {}
        self._recent_boss_damage: deque[tuple[int, int, str | None]] = deque()
        self._observed_boss_dps_started_ms: int | None = None
        self._observed_player_boss_dps_started_ms: dict[str, int] = {}
        self._recent_live_damage: defaultdict[
            str, deque[tuple[int, int]]
        ] = defaultdict(deque)
        self._live_damage_baselines: dict[str, tuple[int, int]] = {}
        self._live_damage_ready: set[str] = set()
        self._live_dps_started_ms: dict[str, int] = {}
        self._recent_live_boss_damage: defaultdict[
            str, deque[tuple[int, int]]
        ] = defaultdict(deque)
        self._live_boss_damage_baselines: dict[str, tuple[int, int]] = {}
        self._live_boss_damage_ready: set[str] = set()
        self._live_boss_dps_started_ms: dict[str, int] = {}
        self._room_changed_since_live_sync = False
        self._source_totals: defaultdict[str, SourceTotals] = defaultdict(SourceTotals)
        self._player_totals: defaultdict[str, PlayerTotals] = defaultdict(PlayerTotals)
        self._player_source_totals: defaultdict[
            str, defaultdict[str, SourceTotals]
        ] = defaultdict(lambda: defaultdict(SourceTotals))
        self._party_roster_seen = False
        self._unknown_sources: Counter[str] = Counter()
        self.effect_stacks: dict[str, float] = {}
        self.checkpoint_totals: dict[str, float] = {}
        self.total_damage = 0
        self.boss_damage = 0
        self.unattributed_damage = 0
        self.unattributed_boss_damage = 0
        self.taken_settlement_damage = 0
        self.hp_damage_taken = 0.0
        self.mitigated_damage = 0.0
        self.overkill_damage = 0.0
        self.effective_healing = 0.0
        self.hp_loss_other = 0.0
        self.mp_spent = 0.0
        self.mp_gained = 0.0
        self.resource_blocked_attempts = 0
        self.resource_overflow = 0.0
        self.shield_absorbs = 0
        self.shield_layers_consumed = 0.0

    def ingest(self, event: Mapping[str, Any]) -> bool:
        with self._lock:
            return self._ingest_locked(event)

    def _ingest_locked(self, event: Mapping[str, Any]) -> bool:
        self._validate_common(event)
        event_id = str(event["event_id"])
        if event_id in self._seen_event_ids:
            return False

        event_session = str(event["session_id"])
        is_session_start = (
            event["event_type"] == "status" and event.get("status") == "session_started"
        )
        is_session_end = (
            event["event_type"] == "status" and event.get("status") == "session_ended"
        )
        if self.session_id is None:
            self.session_id = event_session
        elif event_session != self.session_id:
            if not (is_session_start or is_session_end):
                raise SessionMismatchError(
                    f"Expected session {self.session_id!r}, got {event_session!r}."
                )
            self.reset(event_session)
        # A same-session start is a transport resume receipt. A foreign terminal
        # receipt is also an explicit safe boundary: a newly started Bridge can be
        # idle before the first map and reports session_ended instead of forging a
        # live session. Other foreign data remains fail closed.

        sequence = int(event["sequence"])
        previous_event_id = self._seen_sequences.get(sequence)
        if previous_event_id is not None:
            if previous_event_id == event_id:
                return False
            raise SequenceError(f"Sequence {sequence} was reused by another event.")
        if self.last_sequence is not None and sequence <= self.last_sequence:
            raise SequenceError(
                f"Sequence moved backwards: {sequence} <= {self.last_sequence}."
            )

        monotonic_ms = int(event["monotonic_ms"])
        if self.last_monotonic_ms is not None and monotonic_ms < self.last_monotonic_ms:
            raise SequenceError(
                f"Monotonic time moved backwards: {monotonic_ms} < {self.last_monotonic_ms}."
            )

        if self.last_sequence is not None and sequence > self.last_sequence + 1:
            self.mark_data_gap("sequence_gap")

        self._seen_event_ids.add(event_id)
        self._seen_sequences[sequence] = event_id
        self.last_sequence = sequence
        self.last_monotonic_ms = monotonic_ms
        self._last_event_received_clock_ms = self.clock_ms()

        event_type = str(event["event_type"])
        if event_type == "status":
            self._ingest_status(event)
        elif bool(event["aggregate"]):
            if event_type == "damage_resolution":
                self._ingest_damage(event)
            elif event_type == "resource_change":
                self._ingest_resource(event)
            elif event_type == "effect_stack":
                self._ingest_effect(event)
            elif event_type == "trigger":
                self._ingest_trigger(event)
            elif event_type == "room_checkpoint":
                self._ingest_checkpoint(event)
        return True

    def apply_transport_state(self, state: str) -> None:
        """Apply a local transport observation without forging a game event."""
        if state not in VALID_TRANSPORT_STATES:
            raise CombatEventError(f"Unsupported transport state: {state!r}")
        with self._lock:
            self.connection_state = state

    def mark_data_gap(self, code: str) -> None:
        """Keep valid totals while identifying a partial session until its next boundary."""
        with self._lock:
            if self.session_id is not None:
                self.data_gap_count += 1
                self.last_data_gap = code
                self._clear_recent_dps_tracking()

    def snapshot(self, monotonic_ms: int | None = None) -> CombatSnapshot:
        with self._lock:
            return self._snapshot_locked(monotonic_ms)

    def _snapshot_locked(self, monotonic_ms: int | None) -> CombatSnapshot:
        self._expire_ended_metrics()
        now = self.last_monotonic_ms if monotonic_ms is None else monotonic_ms
        if now is None:
            now = 0
        elif (
            monotonic_ms is None
            and self._last_event_received_clock_ms is not None
        ):
            now += max(0, self.clock_ms() - self._last_event_received_clock_ms)
        self._prune_recent_damage(now)
        local_player_ids = {
            player_id
            for player_id, totals in self._player_totals.items()
            if totals.is_local and totals.active
        }
        has_remote_player_history = any(
            not totals.is_local
            for totals in self._player_totals.values()
        )
        use_personal_scope = bool(local_player_ids) and has_remote_player_history
        isolate_personal_metrics = (
            has_remote_player_history
            and (bool(local_player_ids) or self._party_roster_seen)
        )
        rostered_by_slot: dict[int, PlayerTotals] = {}
        for totals in self._player_totals.values():
            if not totals.active or totals.player_slot is None:
                continue
            previous = rostered_by_slot.get(totals.player_slot)
            if (
                previous is None
                or (totals.active and not previous.active)
                or (
                    totals.active == previous.active
                    and (
                        totals.official_damage
                        if totals.official_damage is not None
                        else totals.live_damage
                        if totals.live_damage is not None
                        else -1
                    )
                    > (
                        previous.official_damage
                        if previous.official_damage is not None
                        else previous.live_damage
                        if previous.live_damage is not None
                        else -1
                    )
                )
            ):
                rostered_by_slot[totals.player_slot] = totals
        active_roster_pairs: list[tuple[str, PlayerTotals]] = []
        for player_id, totals in self._player_totals.items():
            if not totals.active:
                continue
            if totals.player_slot is not None:
                if rostered_by_slot.get(totals.player_slot) is totals:
                    active_roster_pairs.append((player_id, totals))
            else:
                active_roster_pairs.append((player_id, totals))
        rostered_player_ids = {player_id for player_id, _totals in active_roster_pairs}
        rostered_player_totals = [totals for _player_id, totals in active_roster_pairs]
        official_damage_complete = bool(
            self._party_roster_seen
            and rostered_player_totals
            and all(
                totals.official_damage is not None
                for totals in rostered_player_totals
            )
        )
        official_boss_damage_complete = bool(
            official_damage_complete
            and all(
                totals.official_boss_damage is not None
                for totals in rostered_player_totals
            )
        )
        live_damage_complete = bool(
            self._party_roster_seen
            and rostered_player_totals
            and all(totals.live_damage is not None for totals in rostered_player_totals)
        )
        live_boss_damage_complete = bool(
            live_damage_complete
            and all(
                totals.live_boss_damage is not None
                for totals in rostered_player_totals
            )
        )
        local_player_totals = [
            self._player_totals[player_id] for player_id in local_player_ids
        ]
        official_taken_damage_complete = bool(
            len(local_player_totals) == 1
            and local_player_totals[0].official_taken_damage is not None
        )

        def display_player_damage(totals: PlayerTotals) -> int:
            if totals.official_damage is not None:
                return totals.official_damage
            if live_damage_complete and totals.live_damage is not None:
                observed_anchor = (
                    totals.live_observed_damage_anchor
                    if totals.live_observed_damage_anchor is not None
                    else totals.damage_dealt
                )
                return totals.live_damage + max(
                    0,
                    totals.damage_dealt - observed_anchor,
                )
            return totals.damage_dealt

        def display_player_boss_damage(totals: PlayerTotals) -> int:
            if totals.official_boss_damage is not None:
                return totals.official_boss_damage
            if live_boss_damage_complete and totals.live_boss_damage is not None:
                observed_anchor = (
                    totals.live_observed_boss_anchor
                    if totals.live_observed_boss_anchor is not None
                    else totals.boss_damage
                )
                return totals.live_boss_damage + max(
                    0,
                    totals.boss_damage - observed_anchor,
                )
            return totals.boss_damage

        display_total_damage = (
            sum(display_player_damage(totals) for totals in rostered_player_totals)
            + (
                0
                if official_damage_complete or live_damage_complete
                else self.unattributed_damage
            )
            if self._party_roster_seen
            else self.total_damage
        )
        display_boss_damage = (
            sum(display_player_boss_damage(totals) for totals in rostered_player_totals)
            + (
                0
                if official_boss_damage_complete or live_boss_damage_complete
                else self.unattributed_boss_damage
            )
            if self._party_roster_seen
            else self.boss_damage
        )
        display_taken_damage = self.taken_settlement_damage
        if len(local_player_totals) == 1:
            local_totals = local_player_totals[0]
            if local_totals.official_taken_damage is not None:
                display_taken_damage = local_totals.official_taken_damage
        recent_damage = sum(value for _, value, _owner in self._recent_damage)
        observed_recent_dps = self._damage_rate(
            recent_damage,
            self._observed_dps_started_ms,
            now,
        )
        live_recent_dps = (
            self._live_damage_rate(rostered_player_ids, now)
            if live_damage_complete
            else None
        )
        recent_dps = (
            live_recent_dps
            if live_recent_dps is not None
            else observed_recent_dps
        )
        personal_damage = (
            sum(display_player_damage(self._player_totals[player_id]) for player_id in local_player_ids)
            if isolate_personal_metrics
            else display_total_damage
        )
        personal_boss_damage = (
            sum(
                display_player_boss_damage(self._player_totals[player_id])
                for player_id in local_player_ids
            )
            if isolate_personal_metrics
            else display_boss_damage
        )
        personal_recent_damage = (
            sum(
                value
                for _, value, owner_player_id in self._recent_damage
                if owner_player_id in local_player_ids
            )
            if isolate_personal_metrics
            else recent_damage
        )
        personal_observed_started_ms = (
            min(
                (
                    self._observed_player_dps_started_ms[player_id]
                    for player_id in local_player_ids
                    if player_id in self._observed_player_dps_started_ms
                ),
                default=None,
            )
            if isolate_personal_metrics
            else self._observed_dps_started_ms
        )
        observed_personal_recent_dps = self._damage_rate(
            personal_recent_damage,
            personal_observed_started_ms,
            now,
        )
        live_personal_recent_dps = (
            self._live_damage_rate(local_player_ids, now)
            if isolate_personal_metrics and live_damage_complete and local_player_ids
            else live_recent_dps if not isolate_personal_metrics else None
        )
        personal_recent_dps = (
            live_personal_recent_dps
            if live_personal_recent_dps is not None
            else observed_personal_recent_dps
        )
        recent_boss_damage = sum(value for _, value, _owner in self._recent_boss_damage)
        observed_boss_dps = self._damage_rate(
            recent_boss_damage,
            self._observed_boss_dps_started_ms,
            now,
        )
        live_boss_dps = (
            self._live_boss_damage_rate(rostered_player_ids, now)
            if live_boss_damage_complete
            else None
        )
        boss_dps = live_boss_dps if live_boss_dps is not None else observed_boss_dps
        personal_recent_boss_damage = (
            sum(
                value
                for _, value, owner_player_id in self._recent_boss_damage
                if owner_player_id in local_player_ids
            )
            if isolate_personal_metrics
            else recent_boss_damage
        )
        personal_observed_boss_started_ms = (
            min(
                (
                    self._observed_player_boss_dps_started_ms[player_id]
                    for player_id in local_player_ids
                    if player_id in self._observed_player_boss_dps_started_ms
                ),
                default=None,
            )
            if isolate_personal_metrics
            else self._observed_boss_dps_started_ms
        )
        observed_personal_boss_dps = self._damage_rate(
            personal_recent_boss_damage,
            personal_observed_boss_started_ms,
            now,
        )
        live_personal_boss_dps = (
            self._live_boss_damage_rate(local_player_ids, now)
            if isolate_personal_metrics and live_boss_damage_complete and local_player_ids
            else live_boss_dps if not isolate_personal_metrics else None
        )
        personal_boss_dps = (
            live_personal_boss_dps
            if live_personal_boss_dps is not None
            else observed_personal_boss_dps
        )

        breakdown: dict[str, dict[str, Any]] = {}
        for token, totals in sorted(self._source_totals.items()):
            info = self.registry.resolve(None if token == "<none>" else token)
            breakdown[token] = {
                "label": info.label,
                "category": info.category,
                "known": info.known,
                **asdict(totals),
            }

        remote_player_ids = (
            {
                player_id
                for player_id in self._player_source_totals
                if player_id not in local_player_ids
            }
            if isolate_personal_metrics
            else set()
        )
        personal_breakdown: dict[str, dict[str, Any]] = {}
        if not (isolate_personal_metrics and not local_player_ids):
            for token, totals in sorted(self._source_totals.items()):
                info = self.registry.resolve(None if token == "<none>" else token)
                personal_damage_for_source = (
                    sum(
                        self._player_source_totals[player_id][token].damage_dealt
                        for player_id in local_player_ids
                    )
                    if isolate_personal_metrics
                    else totals.damage_dealt
                )
                personal_boss_for_source = (
                    sum(
                        self._player_source_totals[player_id][token].boss_damage
                        for player_id in local_player_ids
                    )
                    if isolate_personal_metrics
                    else totals.boss_damage
                )
                if isolate_personal_metrics and remote_player_ids:
                    remote_heal = sum(
                        self._player_source_totals[pid][token].effective_healing
                        for pid in remote_player_ids
                    )
                    remote_hp_loss = sum(
                        self._player_source_totals[pid][token].hp_loss_other
                        for pid in remote_player_ids
                    )
                    remote_mp_spent = sum(
                        self._player_source_totals[pid][token].mp_spent
                        for pid in remote_player_ids
                    )
                    remote_mp_gained = sum(
                        self._player_source_totals[pid][token].mp_gained
                        for pid in remote_player_ids
                    )
                    remote_blocked = sum(
                        self._player_source_totals[pid][token].blocked_attempts
                        for pid in remote_player_ids
                    )
                    remote_effects = sum(
                        self._player_source_totals[pid][token].effect_event_count
                        for pid in remote_player_ids
                    )
                    remote_triggers = sum(
                        self._player_source_totals[pid][token].trigger_count
                        for pid in remote_player_ids
                    )
                    values = {
                        "damage_dealt": personal_damage_for_source,
                        "boss_damage": personal_boss_for_source,
                        "effective_healing": max(0.0, totals.effective_healing - remote_heal),
                        "hp_loss_other": max(0.0, totals.hp_loss_other - remote_hp_loss),
                        "mp_spent": max(0.0, totals.mp_spent - remote_mp_spent),
                        "mp_gained": max(0.0, totals.mp_gained - remote_mp_gained),
                        "blocked_attempts": max(0, totals.blocked_attempts - remote_blocked),
                        "effect_event_count": max(0, totals.effect_event_count - remote_effects),
                        "trigger_count": max(0, totals.trigger_count - remote_triggers),
                    }
                else:
                    values = {
                        **asdict(totals),
                        "damage_dealt": personal_damage_for_source,
                        "boss_damage": personal_boss_for_source,
                    }
                if not any(float(value) for value in values.values()):
                    continue
                personal_breakdown[token] = {
                    "label": info.label,
                    "category": info.category,
                    "known": info.known,
                    **values,
                }

        player_breakdown: dict[str, dict[str, Any]] = {}
        ordered_players = sorted(
            self._player_totals.items(),
            key=lambda item: (
                not item[1].is_local,
                item[1].player_slot is None,
                item[1].player_slot if item[1].player_slot is not None else 99,
                item[0],
            ),
        )
        teammate_number = 0
        for player_id, totals in ordered_players:
            slot_label = (
                f"P{totals.player_slot + 1}"
                if totals.player_slot is not None
                else None
            )
            if totals.is_local:
                label = f"自己 · {slot_label}" if slot_label else "自己"
            elif totals.active:
                teammate_number += 1
                label = slot_label or f"队友 {teammate_number}"
            else:
                label = f"{slot_label}（离队）" if slot_label else "离队成员"
            displayed_damage = display_player_damage(totals)
            displayed_boss_damage = display_player_boss_damage(totals)
            is_in_active_total = (
                (totals.active and player_id in rostered_player_ids)
                if self._party_roster_seen
                else True
            )
            damage_share = (
                min(1.0, max(0.0, displayed_damage / display_total_damage))
                if is_in_active_total and display_total_damage > 0
                else 0.0
            )
            player_breakdown[player_id] = {
                "label": label,
                "player_slot": totals.player_slot,
                "is_local": totals.is_local,
                "active": totals.active,
                "damage_dealt": displayed_damage,
                "boss_damage": displayed_boss_damage,
                "observed_damage_dealt": totals.damage_dealt,
                "observed_boss_damage": totals.boss_damage,
                "live_damage": totals.live_damage,
                "live_boss_damage": totals.live_boss_damage,
                "last_live_damage": totals.last_live_damage,
                "last_live_boss_damage": totals.last_live_boss_damage,
                "last_live_observed_damage_anchor": (
                    totals.last_live_observed_damage_anchor
                ),
                "last_live_observed_boss_anchor": (
                    totals.last_live_observed_boss_anchor
                ),
                "official_damage": totals.official_damage,
                "official_boss_damage": totals.official_boss_damage,
                "official_taken_damage": totals.official_taken_damage,
                "damage_share": damage_share,
            }
        detected_player_count = (
            sum(1 for totals in self._player_totals.values() if totals.active)
            if self._party_roster_seen
            else len(self._player_totals)
        )

        return CombatSnapshot(
            session_id=self.session_id,
            connection_state=self.connection_state,
            diagnostic_warning=self.diagnostic_warning,
            current_room_id=self.current_room_id,
            current_stage_level=self.current_stage_level,
            current_scenario_id=self.current_scenario_id,
            current_scenario_label=self.current_scenario_label,
            current_room_index=self.current_room_index,
            current_map_file_name=self.current_map_file_name,
            last_sequence=self.last_sequence,
            last_monotonic_ms=self.last_monotonic_ms,
            total_damage=display_total_damage,
            recent_dps=recent_dps,
            boss_damage=display_boss_damage,
            live_damage_complete=live_damage_complete,
            live_boss_damage_complete=live_boss_damage_complete,
            official_damage_complete=official_damage_complete,
            official_boss_damage_complete=official_boss_damage_complete,
            official_taken_damage_complete=official_taken_damage_complete,
            personal_damage=personal_damage,
            personal_recent_dps=personal_recent_dps,
            personal_boss_damage=personal_boss_damage,
            taken_settlement_damage=display_taken_damage,
            hp_damage_taken=self.hp_damage_taken,
            mitigated_damage=self.mitigated_damage,
            overkill_damage=self.overkill_damage,
            effective_healing=self.effective_healing,
            hp_loss_other=self.hp_loss_other,
            mp_spent=self.mp_spent,
            mp_gained=self.mp_gained,
            mp_net=self.mp_gained - self.mp_spent,
            resource_blocked_attempts=self.resource_blocked_attempts,
            resource_overflow=self.resource_overflow,
            shield_absorbs=self.shield_absorbs,
            shield_layers_consumed=self.shield_layers_consumed,
            effect_stacks=dict(sorted(self.effect_stacks.items())),
            checkpoint_totals=dict(sorted(self.checkpoint_totals.items())),
            unknown_sources=dict(sorted(self._unknown_sources.items())),
            source_breakdown=breakdown,
            personal_source_breakdown=personal_breakdown,
            detected_player_count=detected_player_count,
            player_breakdown=player_breakdown,
            unattributed_damage=self.unattributed_damage,
            unattributed_boss_damage=self.unattributed_boss_damage,
            data_incomplete=self.data_gap_count > 0,
            data_gap_count=self.data_gap_count,
            last_data_gap=self.last_data_gap,
            display_scope="personal" if use_personal_scope else "total",
            recent_10s_dps=recent_dps,
            personal_recent_10s_dps=personal_recent_dps,
            boss_dps=boss_dps,
            personal_boss_dps=personal_boss_dps,
        )

    def _validate_common(self, event: Mapping[str, Any]) -> None:
        required = {
            "schema_version",
            "event_id",
            "event_type",
            "session_id",
            "sequence",
            "monotonic_ms",
            "room_id",
            "aggregate",
            "hook_path",
        }
        missing = required.difference(event)
        if missing:
            raise CombatEventError(f"Missing required event fields: {sorted(missing)}")
        if event["schema_version"] != SCHEMA_VERSION:
            raise CombatEventError(f"Unsupported combat event version: {event['schema_version']!r}")
        if not isinstance(event["sequence"], int) or event["sequence"] < 0:
            raise CombatEventError("sequence must be a non-negative integer")
        if not isinstance(event["monotonic_ms"], int) or event["monotonic_ms"] < 0:
            raise CombatEventError("monotonic_ms must be a non-negative integer")
        if not isinstance(event["aggregate"], bool):
            raise CombatEventError("aggregate must be boolean")
        if event["event_type"] == "status" and event.get("status") == "room_started":
            self._validate_room_started(event)
        if event["event_type"] == "status" and event.get("status") == "party_updated":
            self._validate_party_updated(event)

    @staticmethod
    def _validate_room_started(event: Mapping[str, Any]) -> None:
        room_id = event.get("room_id")
        stage_level = event.get("stage_level")
        room_index = event.get("room_index")
        scenario_id = event.get("scenario_id")
        map_file_name = event.get("map_file_name")
        if not isinstance(room_id, str) or not room_id:
            raise CombatEventError("room_started requires a non-empty room_id.")
        if type(stage_level) is not int or not 0 <= stage_level <= 6:
            raise CombatEventError("room_started has an invalid stage_level.")
        if type(room_index) is not int or room_index not in VALID_ROOM_INDICES:
            raise CombatEventError("room_started has an invalid room_index.")
        if not isinstance(scenario_id, str) or not scenario_id:
            raise CombatEventError("room_started requires a scenario_id.")
        if not isinstance(map_file_name, str) or not map_file_name:
            raise CombatEventError("room_started requires a map_file_name.")

    @staticmethod
    def _validate_party_updated(event: Mapping[str, Any]) -> None:
        members = event.get("party_members")
        if not isinstance(members, list) or not 1 <= len(members) <= 16:
            raise CombatEventError("party_updated requires 1 to 16 party members.")
        player_ids: set[str] = set()
        player_slots: set[int] = set()
        for member in members:
            if not isinstance(member, Mapping):
                raise CombatEventError("party member must be an object.")
            player_id = member.get("player_id")
            player_slot = member.get("player_slot")
            is_local = member.get("is_local")
            if not isinstance(player_id, str) or not player_id or len(player_id) > 128:
                raise CombatEventError("party member has an invalid player_id.")
            if player_id in player_ids:
                raise CombatEventError("party_updated contains a duplicate player_id.")
            if player_slot is not None and (
                type(player_slot) is not int or not 0 <= player_slot <= 15
            ):
                raise CombatEventError("party member has an invalid player_slot.")
            if player_slot is not None and player_slot in player_slots:
                raise CombatEventError("party_updated contains a duplicate player_slot.")
            if not isinstance(is_local, bool):
                raise CombatEventError("party member has an invalid is_local flag.")
            for field in (
                "live_damage",
                "live_boss_damage",
                "official_damage",
                "official_boss_damage",
                "official_taken_damage",
            ):
                value = member.get(field)
                if value is not None and (
                    type(value) is not int
                    or not 0 <= value <= 9_007_199_254_740_991
                ):
                    raise CombatEventError(
                        f"party member has an invalid {field}."
                    )
            player_ids.add(player_id)
            if player_slot is not None:
                player_slots.add(player_slot)

    def _source_key(self, event: Mapping[str, Any]) -> str:
        token = event.get("source_token")
        key = str(token) if token not in {None, "", "null"} else "<none>"
        if not self.registry.resolve(None if key == "<none>" else key).known:
            self._unknown_sources[key] += 1
        return key

    def _ingest_damage(self, event: Mapping[str, Any]) -> None:
        direction = event.get("damage_direction")
        settlement = int(event.get("settlement_damage") or 0)
        applied = float(event.get("applied_hp_damage") or 0.0)
        mitigated = float(event.get("mitigated_damage") or 0.0)
        overkill = float(event.get("overkill_damage") or 0.0)
        source = self._source_key(event)
        totals = self._source_totals[source]

        if direction == "dealt":
            self.total_damage += settlement
            totals.damage_dealt += settlement
            owner_player_id = event.get("owner_player_id")
            if isinstance(owner_player_id, str) and owner_player_id:
                player_totals = self._player_totals[owner_player_id]
                player_totals.damage_dealt += settlement
                player_source_totals = self._player_source_totals[owner_player_id][source]
                player_source_totals.damage_dealt += settlement
            else:
                player_totals = None
                self.unattributed_damage += settlement
            if event.get("is_boss") is True:
                self.boss_damage += settlement
                totals.boss_damage += settlement
                if player_totals is not None:
                    player_totals.boss_damage += settlement
                    player_source_totals.boss_damage += settlement
                else:
                    self.unattributed_boss_damage += settlement
            if settlement > 0:
                damage_time = int(event["monotonic_ms"])
                owner_key = (
                    owner_player_id
                    if isinstance(owner_player_id, str) and owner_player_id
                    else None
                )
                if self._observed_dps_started_ms is None:
                    self._observed_dps_started_ms = damage_time
                if owner_key is not None and owner_key not in self._observed_player_dps_started_ms:
                    self._observed_player_dps_started_ms[owner_key] = damage_time
                self._recent_damage.append((damage_time, settlement, owner_key))
                if event.get("is_boss") is True:
                    if self._observed_boss_dps_started_ms is None:
                        self._observed_boss_dps_started_ms = damage_time
                    if owner_key is not None and owner_key not in self._observed_player_boss_dps_started_ms:
                        self._observed_player_boss_dps_started_ms[owner_key] = damage_time
                    self._recent_boss_damage.append((damage_time, settlement, owner_key))
        elif direction == "taken":
            self.taken_settlement_damage += settlement
            self.hp_damage_taken += applied
            self.mitigated_damage += mitigated
            self.overkill_damage += overkill
            if event.get("damage_outcome") == "absorbed":
                self.shield_absorbs += 1

    def _ingest_resource(self, event: Mapping[str, Any]) -> None:
        resource = event.get("resource")
        delta = float(event.get("effective_delta") or 0.0)
        source = self._source_key(event)
        totals = self._source_totals[source]
        actor = event.get("owner_player_id") or event.get("player_id")
        player_totals = (
            self._player_source_totals[actor][source]
            if isinstance(actor, str) and actor
            else None
        )

        if resource == "hp":
            if delta > 0:
                self.effective_healing += delta
                totals.effective_healing += delta
                if player_totals is not None:
                    player_totals.effective_healing += delta
            elif delta < 0:
                loss = -delta
                self.hp_loss_other += loss
                totals.hp_loss_other += loss
                if player_totals is not None:
                    player_totals.hp_loss_other += loss
        elif resource == "mp":
            if delta > 0:
                self.mp_gained += delta
                totals.mp_gained += delta
                if player_totals is not None:
                    player_totals.mp_gained += delta
            elif delta < 0:
                spent = -delta
                self.mp_spent += spent
                totals.mp_spent += spent
                if player_totals is not None:
                    player_totals.mp_spent += spent

        if event.get("blocked") is True:
            self.resource_blocked_attempts += 1
            totals.blocked_attempts += 1
            if player_totals is not None:
                player_totals.blocked_attempts += 1
        self.resource_overflow += float(event.get("overflow") or 0.0)

    def _ingest_effect(self, event: Mapping[str, Any]) -> None:
        effect_token = str(event.get("effect_token") or event.get("source_token") or "unknown")
        after = float(event.get("stacks_after") or 0.0)
        delta = float(event.get("stack_delta") or 0.0)
        self.effect_stacks[effect_token] = after
        source = self._source_key(
            {"source_token": event.get("source_token") or effect_token}
        )
        self._source_totals[source].effect_event_count += 1
        actor = event.get("owner_player_id") or event.get("player_id")
        if isinstance(actor, str) and actor:
            self._player_source_totals[actor][source].effect_event_count += 1
        if (
            event.get("effect_kind") == "shield_charge"
            and delta < 0
            and event.get("trigger_kind") == "hit_received"
        ):
            self.shield_layers_consumed += -delta

    def _ingest_trigger(self, event: Mapping[str, Any]) -> None:
        source = self._source_key(event)
        self._source_totals[source].trigger_count += 1
        actor = event.get("owner_player_id") or event.get("player_id")
        if isinstance(actor, str) and actor:
            self._player_source_totals[actor][source].trigger_count += 1

    def _ingest_checkpoint(self, event: Mapping[str, Any]) -> None:
        values = event.get("checkpoint_totals") or {}
        self.checkpoint_totals = {str(key): float(value) for key, value in values.items()}

    def _ingest_status(self, event: Mapping[str, Any]) -> None:
        status = str(event.get("status"))
        if status in {
            "session_started",
            "live",
            "room_started",
            "room_ended",
            "party_updated",
        }:
            self.connection_state = "live"
            self._ended_at_clock_ms = None
            self._ended_metrics_cleared = False
        elif status == "session_ended":
            self.connection_state = "ended"
            if self._ended_at_clock_ms is None:
                self._ended_at_clock_ms = self.clock_ms()
        elif status in {"connecting", "disconnected", "stale", "error"}:
            self.connection_state = status
        detail = event.get("detail")
        if status == "session_started":
            if isinstance(detail, str) and detail.startswith("degraded:"):
                self._set_diagnostic_warning(detail)
            else:
                self.diagnostic_warning = None
                self._diagnostic_warning_rooms_remaining = 0
            if detail == "degraded:transport_reconnected":
                self.mark_data_gap("transport_reconnected")
        elif (
            status == "live"
            and isinstance(detail, str)
            and detail.startswith("degraded:")
        ):
            self._set_diagnostic_warning(detail)
        if status == "room_started":
            next_room_id = str(event["room_id"])
            if next_room_id != self.current_room_id:
                self._room_changed_since_live_sync = True
            if (
                self.diagnostic_warning is not None
                and self.current_room_id is not None
                and next_room_id != self.current_room_id
            ):
                self._diagnostic_warning_rooms_remaining -= 1
                if self._diagnostic_warning_rooms_remaining <= 0:
                    self.diagnostic_warning = None
                    self._diagnostic_warning_rooms_remaining = 0
            self.current_room_id = next_room_id
            self.current_stage_level = int(event["stage_level"])
            self.current_room_index = int(event["room_index"])
            self.current_scenario_id = str(event["scenario_id"])
            scenario = self.scenario_registry.resolve(self.current_scenario_id)
            self.current_scenario_label = scenario.label_zh_cn
            self.current_map_file_name = str(event["map_file_name"])
        elif status == "party_updated":
            self._party_roster_seen = True
            for totals in self._player_totals.values():
                totals.active = False
            damage_changed_by_player: dict[str, bool] = {}
            boss_changed_by_player: dict[str, bool] = {}
            for member in event["party_members"]:
                if not isinstance(member, Mapping):
                    continue
                pid = str(member["player_id"])
                existing = self._player_totals[pid]
                raw_live = member.get("live_damage")
                if type(raw_live) is int:
                    adjusted_live = max(0, raw_live - existing.reset_live_damage_offset)
                    damage_changed_by_player[pid] = existing.live_damage != adjusted_live
                raw_live_boss = member.get("live_boss_damage")
                if type(raw_live_boss) is int:
                    adjusted_live_boss = max(0, raw_live_boss - existing.reset_live_boss_offset)
                    boss_changed_by_player[pid] = existing.live_boss_damage != adjusted_live_boss
            any_damage_changed = any(damage_changed_by_player.values())
            any_boss_changed = any(boss_changed_by_player.values())
            room_boundary_damage_sync = self._room_changed_since_live_sync and any_damage_changed
            room_boundary_boss_sync = self._room_changed_since_live_sync and any_boss_changed
            for member in event["party_members"]:
                player_id = str(member["player_id"])
                totals = self._player_totals[player_id]
                totals.player_slot = member.get("player_slot")
                totals.is_local = bool(member["is_local"])
                totals.active = True
                raw_live_damage = member.get("live_damage")
                if type(raw_live_damage) is int:
                    live_damage = max(0, raw_live_damage - totals.reset_live_damage_offset)
                    self._record_live_damage_sample(
                        player_id,
                        int(event["monotonic_ms"]),
                        live_damage,
                    )
                    if (
                        damage_changed_by_player.get(player_id, False)
                        or room_boundary_damage_sync
                        or totals.live_observed_damage_anchor is None
                    ):
                        totals.live_observed_damage_anchor = totals.damage_dealt
                        totals.last_live_observed_damage_anchor = totals.damage_dealt
                    totals.live_damage = live_damage
                    totals.last_live_damage = live_damage
                else:
                    self._clear_player_live_dps(player_id)
                    totals.live_damage = None
                    totals.live_observed_damage_anchor = None
                raw_live_boss = member.get("live_boss_damage")
                if type(raw_live_boss) is int:
                    live_boss_damage = max(0, raw_live_boss - totals.reset_live_boss_offset)
                    self._record_live_boss_damage_sample(
                        player_id,
                        int(event["monotonic_ms"]),
                        live_boss_damage,
                    )
                    if (
                        boss_changed_by_player.get(player_id, False)
                        or room_boundary_boss_sync
                        or totals.live_observed_boss_anchor is None
                    ):
                        totals.live_observed_boss_anchor = totals.boss_damage
                        totals.last_live_observed_boss_anchor = totals.boss_damage
                    totals.live_boss_damage = live_boss_damage
                    totals.last_live_boss_damage = live_boss_damage
                else:
                    self._clear_player_live_boss_dps(player_id)
                    totals.live_boss_damage = None
                    totals.live_observed_boss_anchor = None
                raw_official_damage = member.get("official_damage")
                if type(raw_official_damage) is int:
                    official_damage = max(0, raw_official_damage - totals.reset_official_damage_offset)
                    totals.official_damage = max(
                        totals.official_damage or 0,
                        official_damage,
                    )
                raw_official_boss = member.get("official_boss_damage")
                if type(raw_official_boss) is int:
                    official_boss_damage = max(0, raw_official_boss - totals.reset_official_boss_offset)
                    totals.official_boss_damage = max(
                        totals.official_boss_damage or 0,
                        official_boss_damage,
                    )
                raw_official_taken = member.get("official_taken_damage")
                if totals.is_local and type(raw_official_taken) is int:
                    totals.official_taken_damage = max(
                        0, raw_official_taken - totals.reset_official_taken_offset
                    )
            if any_damage_changed or any_boss_changed:
                self._room_changed_since_live_sync = False
            for player_id, totals in self._player_totals.items():
                if totals.active:
                    continue
                self._clear_player_live_dps(player_id)
                self._clear_player_live_boss_dps(player_id)
                totals.live_damage = None
                totals.live_boss_damage = None
                totals.live_observed_damage_anchor = None
                totals.live_observed_boss_anchor = None

    def _set_diagnostic_warning(self, detail: str) -> None:
        self.diagnostic_warning = detail
        self._diagnostic_warning_rooms_remaining = 2

    def _expire_ended_metrics(self) -> None:
        if (
            self.ended_retention_ms is None
            or self.connection_state != "ended"
            or self._ended_at_clock_ms is None
            or self._ended_metrics_cleared
        ):
            return
        if self.clock_ms() - self._ended_at_clock_ms < self.ended_retention_ms:
            return
        self._clear_session_metrics()
        self._ended_metrics_cleared = True

    def _prune_recent_damage(self, now_ms: int) -> None:
        cutoff = now_ms - self.dps_window_ms
        while self._recent_damage and self._recent_damage[0][0] < cutoff:
            self._recent_damage.popleft()
        while self._recent_boss_damage and self._recent_boss_damage[0][0] < cutoff:
            self._recent_boss_damage.popleft()
        for player_id, recent in tuple(self._recent_live_damage.items()):
            while recent and recent[0][0] < cutoff:
                recent.popleft()
            if not recent:
                self._recent_live_damage.pop(player_id, None)
        for player_id, recent in tuple(self._recent_live_boss_damage.items()):
            while recent and recent[0][0] < cutoff:
                recent.popleft()
            if not recent:
                self._recent_live_boss_damage.pop(player_id, None)

    def _damage_rate(
        self,
        damage: int,
        started_ms: int | None,
        now_ms: int,
    ) -> float:
        if damage <= 0 or started_ms is None:
            return 0.0
        elapsed_ms = min(
            self.dps_window_ms,
            max(MIN_DPS_INTERVAL_MS, now_ms - started_ms),
        )
        return damage / (elapsed_ms / 1000.0)

    def _record_live_damage_sample(
        self,
        player_id: str,
        monotonic_ms: int,
        cumulative_damage: int,
    ) -> None:
        previous = self._live_damage_baselines.get(player_id)
        self._live_damage_baselines[player_id] = (
            monotonic_ms,
            cumulative_damage,
        )
        if previous is None:
            self._live_damage_ready.discard(player_id)
            return
        previous_ms, previous_damage = previous
        if monotonic_ms < previous_ms or cumulative_damage < previous_damage:
            self._clear_player_live_dps(player_id)
            self._live_damage_baselines[player_id] = (
                monotonic_ms,
                cumulative_damage,
            )
            return
        self._live_damage_ready.add(player_id)
        delta = cumulative_damage - previous_damage
        if delta <= 0:
            return
        if player_id not in self._live_dps_started_ms:
            self._live_dps_started_ms[player_id] = previous_ms
        self._recent_live_damage[player_id].append((monotonic_ms, delta))

    def _live_damage_rate(
        self,
        player_ids: set[str],
        now_ms: int,
    ) -> float | None:
        if not player_ids or not player_ids.issubset(self._live_damage_ready):
            return None
        damage = sum(
            value
            for player_id in player_ids
            for _monotonic_ms, value in self._recent_live_damage.get(player_id, ())
        )
        damage += self._live_observed_tail_damage(player_ids)
        started_ms = min(
            (
                self._live_dps_started_ms[player_id]
                for player_id in player_ids
                if player_id in self._live_dps_started_ms
            ),
            default=None,
        )
        if started_ms is None:
            return None
        return self._damage_rate(damage, started_ms, now_ms)

    def _live_observed_tail_damage(self, player_ids: set[str]) -> int:
        damage = 0
        for player_id in player_ids:
            totals = self._player_totals[player_id]
            anchor = totals.live_observed_damage_anchor
            if anchor is None:
                continue
            observed_tail = max(0, totals.damage_dealt - anchor)
            recent_observed = sum(
                value
                for _monotonic_ms, value, owner_player_id in self._recent_damage
                if owner_player_id == player_id
            )
            damage += min(observed_tail, recent_observed)
        return damage

    def _record_live_boss_damage_sample(
        self,
        player_id: str,
        monotonic_ms: int,
        cumulative_boss_damage: int,
    ) -> None:
        previous = self._live_boss_damage_baselines.get(player_id)
        self._live_boss_damage_baselines[player_id] = (
            monotonic_ms,
            cumulative_boss_damage,
        )
        if previous is None:
            self._live_boss_damage_ready.discard(player_id)
            return
        previous_ms, previous_damage = previous
        if monotonic_ms < previous_ms or cumulative_boss_damage < previous_damage:
            self._clear_player_live_boss_dps(player_id)
            self._live_boss_damage_baselines[player_id] = (
                monotonic_ms,
                cumulative_boss_damage,
            )
            return
        self._live_boss_damage_ready.add(player_id)
        delta = cumulative_boss_damage - previous_damage
        if delta <= 0:
            return
        if player_id not in self._live_boss_dps_started_ms:
            self._live_boss_dps_started_ms[player_id] = previous_ms
        self._recent_live_boss_damage[player_id].append((monotonic_ms, delta))

    def _live_boss_damage_rate(
        self,
        player_ids: set[str],
        now_ms: int,
    ) -> float | None:
        if not player_ids or not player_ids.issubset(self._live_boss_damage_ready):
            return None
        damage = sum(
            value
            for player_id in player_ids
            for _monotonic_ms, value in self._recent_live_boss_damage.get(player_id, ())
        )
        damage += self._live_observed_boss_tail_damage(player_ids)
        started_ms = min(
            (
                self._live_boss_dps_started_ms[player_id]
                for player_id in player_ids
                if player_id in self._live_boss_dps_started_ms
            ),
            default=None,
        )
        if started_ms is None:
            return None
        return self._damage_rate(damage, started_ms, now_ms)

    def _live_observed_boss_tail_damage(self, player_ids: set[str]) -> int:
        damage = 0
        for player_id in player_ids:
            totals = self._player_totals[player_id]
            anchor = totals.live_observed_boss_anchor
            if anchor is None:
                continue
            observed_tail = max(0, totals.boss_damage - anchor)
            recent_observed = sum(
                value
                for _monotonic_ms, value, owner_player_id in self._recent_boss_damage
                if owner_player_id == player_id
            )
            damage += min(observed_tail, recent_observed)
        return damage

    def _clear_player_live_boss_dps(self, player_id: str) -> None:
        self._recent_live_boss_damage.pop(player_id, None)
        self._live_boss_damage_baselines.pop(player_id, None)
        self._live_boss_damage_ready.discard(player_id)
        self._live_boss_dps_started_ms.pop(player_id, None)

    def _clear_player_live_dps(self, player_id: str) -> None:
        self._recent_live_damage.pop(player_id, None)
        self._live_damage_baselines.pop(player_id, None)
        self._live_damage_ready.discard(player_id)
        self._live_dps_started_ms.pop(player_id, None)

    def _clear_recent_dps_tracking(self) -> None:
        self._recent_damage.clear()
        self._observed_dps_started_ms = None
        self._observed_player_dps_started_ms.clear()
        self._recent_boss_damage.clear()
        self._observed_boss_dps_started_ms = None
        self._observed_player_boss_dps_started_ms.clear()
        self._recent_live_damage.clear()
        self._live_damage_baselines.clear()
        self._live_damage_ready.clear()
        self._live_dps_started_ms.clear()
        self._recent_live_boss_damage.clear()
        self._live_boss_damage_baselines.clear()
        self._live_boss_damage_ready.clear()
        self._live_boss_dps_started_ms.clear()
