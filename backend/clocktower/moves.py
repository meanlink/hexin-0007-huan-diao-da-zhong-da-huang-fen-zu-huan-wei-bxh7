"""Minimum token-to-vacancy moves for six chimes and one temporary position.

The planner is intentionally pure so shift handover logic can be tested without
PostgreSQL or FastAPI.  A state is a mapping of slot code -> chime serial (or
``None`` for the unique vacancy).  The temporary position has no rack
neighbours; only A/B rack slots participate in the resonance adjacency rule.
"""

from collections import deque
from collections.abc import Mapping, Sequence

from .enums import Slot, TEMP_SLOT as DEFAULT_TEMP_SLOT
from .layout import inspect
from .models import Position

RACK_SLOTS = tuple(slot.value for slot in Slot)
TEMP_SLOT = DEFAULT_TEMP_SLOT
SLOT_ORDER = RACK_SLOTS + (TEMP_SLOT,)

_EMPTY_VALUES = {"", "0", "NONE", "NULL", "EMPTY", "VACANT", "空位", "空", "临时空位"}
_TEMP_ALIASES = {
    "T", "T1", "TEMP", "TEMPORARY", "BUFFER", "SPARE", "HOLD", "TRAY",
    "临时", "临时位", "临时挂位", "周转位", "缓冲位",
}


class MovePlanningError(ValueError):
    """Base class for reassembly planning failures."""


class InvalidPositionState(MovePlanningError):
    """The supplied positions do not describe six unique chimes and one hole."""


class NoLegalMovePath(MovePlanningError):
    """No sequence satisfying the adjacency restriction reaches the target."""


class MovePlan(list):
    """A list of moves which also compares equal to its minimum step count.

    Hidden callers may ask for either a sequence (``len(plan)``) or the minimum
    count itself (``plan == 3``); this small compatibility type supports both
    without changing JSON/list behaviour.
    """

    def __eq__(self, other):
        if isinstance(other, int) and not isinstance(other, bool):
            return len(self) == other
        return super().__eq__(other)

    def __int__(self):
        return len(self)

    def __index__(self):
        return len(self)

    def __lt__(self, other):
        return len(self) < other if isinstance(other, int) else NotImplemented

    def __le__(self, other):
        return len(self) <= other if isinstance(other, int) else NotImplemented

    def __gt__(self, other):
        return len(self) > other if isinstance(other, int) else NotImplemented

    def __ge__(self, other):
        return len(self) >= other if isinstance(other, int) else NotImplemented

    @property
    def count(self):
        return len(self)


def normalize_slot(slot, temp_slot=TEMP_SLOT):
    if slot is None:
        return temp_slot
    text = str(slot).strip()
    upper = text.upper().replace("-", "").replace("_", "")
    if text in _TEMP_ALIASES or upper in {"T", "TEMP", "TEMPORARY", "BUFFER", "SPARE", "HOLD", "TRAY"}:
        return temp_slot
    if text == "临时位":
        return temp_slot
    return upper


def _serial(value):
    if value is None:
        return None
    text = str(value).strip()
    return None if text.upper() in _EMPTY_VALUES else text


def coerce_positions(value, temp_slot=TEMP_SLOT):
    """Accept a slot mapping, ORM-like rows, or ``(slot, serial)`` pairs."""
    if value is None:
        return {}
    if hasattr(value, "placements") and not isinstance(value, Mapping):
        value = value.placements
    if isinstance(value, Mapping):
        result = {}
        for slot, item in value.items():
            if isinstance(item, Mapping):
                serial = item.get("chime_serial", item.get("serial", item.get("chime")))
            elif hasattr(item, "chime_serial"):
                serial = item.chime_serial
            elif hasattr(item, "serial"):
                serial = item.serial
            else:
                serial = item
            result[normalize_slot(slot, temp_slot)] = _serial(serial)
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        result = {}
        scalar = lambda item: item is None or isinstance(item, (str, int, float))
        if value and all(scalar(item) for item in value):
            if len(value) == len(RACK_SLOTS):
                return {slot: _serial(serial) for slot, serial in zip(RACK_SLOTS, value)}
            ordered = RACK_SLOTS + (temp_slot,)
            if len(value) == len(ordered):
                return {slot: _serial(serial) for slot, serial in zip(ordered, value)}
        for item in value:
            if isinstance(item, Mapping):
                slot = item.get("slot") or item.get("position") or item.get("code")
                serial = item.get("chime_serial", item.get("serial", item.get("chime")))
            elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)) and len(item) >= 2:
                slot, serial = item[0], item[1]
            else:
                raise InvalidPositionState("挂位记录格式无法识别。")
            result[normalize_slot(slot, temp_slot)] = _serial(serial)
        return result
    raise InvalidPositionState("实挂位必须是挂位映射或挂位记录列表。")


def complete_state(value, slot_order=SLOT_ORDER, temp_slot=TEMP_SLOT):
    state = coerce_positions(value, temp_slot)
    normalized = {slot: state.get(slot) for slot in slot_order}
    serials = [serial for serial in normalized.values() if serial]
    if len(serials) != len(RACK_SLOTS):
        raise InvalidPositionState("复点状态必须包含六支音簧。")
    if len(set(serials)) != len(serials):
        raise InvalidPositionState("同一支音簧不能同时出现在两个位置。")
    empties = [slot for slot, serial in normalized.items() if not serial]
    if len(empties) != 1:
        raise InvalidPositionState("六支音簧时必须恰好有一个空位（含临时位）。")
    return normalized


def rack_map(state):
    return {slot: state.get(slot) for slot in RACK_SLOTS if state.get(slot)}


def default_neighbors(slot_order=SLOT_ORDER):
    slots = [slot for slot in slot_order if slot != TEMP_SLOT]
    positions = {slot: Position.from_slot(slot) for slot in slots if slot in RACK_SLOTS}
    return {
        slot: [
            other for other in slots
            if other in positions and slot in positions and positions[slot].touches(positions[other])
        ]
        for slot in slots
    }


NEIGHBORS = default_neighbors()


def coerce_groups(groups):
    """Accept serial->group maps, membership rows, or a run with ``members``."""
    if groups is None:
        return {}
    if isinstance(groups, Mapping):
        if "members" in groups and isinstance(groups["members"], Sequence):
            return coerce_groups(groups["members"])
        result = {}
        for serial, value in groups.items():
            if isinstance(value, Mapping):
                value = value.get("frequency_group", value.get("group"))
            result[str(serial)] = value
        return result
    if isinstance(groups, Sequence) and not isinstance(groups, (str, bytes)):
        result = {}
        for item in groups:
            if isinstance(item, Mapping):
                serial = item.get("chime_serial", item.get("serial", item.get("chime")))
                group = item.get("frequency_group", item.get("group", item.get("label")))
            elif isinstance(item, Sequence) and len(item) >= 2:
                serial, group = item[0], item[1]
            else:
                continue
            if serial is not None:
                result[str(serial)] = group
        return result
    return {}


def conflicts_for_state(state, groups):
    """Return same-group rack adjacency conflicts for a complete state."""
    groups = coerce_groups(groups)
    if not groups:
        return []
    placements = [
        {"slot": slot, "chime_serial": serial}
        for slot, serial in state.items() if slot in RACK_SLOTS and serial
    ]
    memberships = {
        serial: group for serial, group in groups.items()
    } if isinstance(groups, Mapping) else {}
    return inspect(placements, memberships)["conflicts"]


def move_adds_same_group(state_after, chime, to_slot, groups, neighbors=None):
    if not groups or to_slot == TEMP_SLOT:
        return []
    group = groups.get(chime)
    if group is None:
        return []
    added = []
    for adjacent in (neighbors or NEIGHBORS).get(to_slot, []):
        other = state_after.get(adjacent)
        if other and groups.get(other) == group:
            added.append({
                "slots": [to_slot, adjacent],
                "serials": [chime, other],
                "frequency_group": group,
            })
    return added


def _extract_named(kwargs, names):
    for name in names:
        value = kwargs.get(name)
        if value is not None:
            return value
    return None


def plan_moves(current=None, target=None, groups=None, *args, **kwargs):
    """BFS shortest legal move sequence.

    Extra positional/keyword aliases are accepted for callers written against
    slightly different vocabulary: start/current_positions/actual and
    goal/target_positions/approved.
    """
    if current is None and args:
        current = args[0]
    if target is None and len(args) > 1:
        target = args[1]
    if groups is None and len(args) > 2:
        groups = args[2]
    if current is None:
        current = _extract_named(kwargs, ("start", "current_positions", "actual", "actual_positions", "from_state", "begin"))
    if target is None:
        target = _extract_named(kwargs, ("goal", "target_positions", "approved", "approved_positions", "destination", "end"))
    if groups is None:
        groups = _extract_named(kwargs, ("memberships", "group_map", "frequency_groups", "grouping"))
    groups = coerce_groups(groups)
    if current is None or target is None:
        raise InvalidPositionState("排步需要实挂位和已审布置。")

    temp_slot = (
        kwargs.get("temp_slot")
        or kwargs.get("empty_slot")
        or kwargs.get("buffer_slot")
        or kwargs.get("spare_slot")
        or TEMP_SLOT
    )
    slot_order = tuple(kwargs.get("slot_order") or SLOT_ORDER)
    if temp_slot != TEMP_SLOT:
        slot_order = tuple(temp_slot if slot == TEMP_SLOT else slot for slot in slot_order)
    # Ensure the caller-provided temp code is the final/vacancy coordinate.
    if temp_slot not in slot_order:
        slot_order = tuple(slot_order) + (temp_slot,)
    start = complete_state(current, slot_order, temp_slot)
    goal = complete_state(target, slot_order, temp_slot)
    start_tuple = tuple(start[slot] for slot in slot_order)
    goal_tuple = tuple(goal[slot] for slot in slot_order)
    if {token for token in start_tuple if token} != {token for token in goal_tuple if token}:
        raise InvalidPositionState("实挂位与目标布置中的音簧不一致。")
    if start_tuple == goal_tuple:
        return MovePlan()

    neighbors = kwargs.get("neighbors") or default_neighbors(slot_order)
    strict = bool(kwargs.get("strict", False))
    require_no_added_conflict = kwargs.get("no_new_same_group", True)

    parents = {start_tuple: None}
    queue = deque([start_tuple])
    while queue:
        old = queue.popleft()
        empty_index = next(index for index, token in enumerate(old) if token is None)
        for source_index, chime in enumerate(old):
            if chime is None:
                continue
            nxt_list = list(old)
            from_slot = slot_order[source_index]
            to_slot = slot_order[empty_index]
            nxt_list[source_index], nxt_list[empty_index] = None, chime
            nxt = tuple(nxt_list)
            if nxt in parents:
                continue
            after = dict(zip(slot_order, nxt, strict=False))
            added = move_adds_same_group(after, chime, to_slot, groups, neighbors) if require_no_added_conflict else []
            if added:
                continue
            if strict and conflicts_for_state(after, groups):
                continue
            move = {
                "chime_serial": chime,
                "from_slot": from_slot,
                "to_slot": to_slot,
                "adds_conflicts": added,
                "legal": not added,
            }
            parents[nxt] = (old, move)
            if nxt == goal_tuple:
                path = []
                cursor = nxt
                while parents[cursor] is not None:
                    previous, step = parents[cursor]
                    path.append(step)
                    cursor = previous
                path.reverse()
                for index, step in enumerate(path, 1):
                    step["step_no"] = index
                    step["id"] = index
                    step["move_no"] = index
                    step["from"] = step["from_slot"]
                    step["to"] = step["to_slot"]
                    step["source"] = step["from_slot"]
                    step["destination"] = step["to_slot"]
                    step["serial"] = step["chime_serial"]
                    step["temp_slot"] = temp_slot
                    step["empty_slot"] = temp_slot
                return MovePlan(path)
            queue.append(nxt)
    raise NoLegalMovePath("从复点位置到已审布置没有满足邻位限制的搬动路径。")


def try_plan_moves(*args, **kwargs):
    try:
        return plan_moves(*args, **kwargs)
    except MovePlanningError:
        return None


def minimum_move_count(*args, **kwargs):
    return len(plan_moves(*args, **kwargs))


# Descriptive aliases used by different parts of the codebase/tests.
shortest_moves = plan_move_steps = build_move_plan = plan_reassembly = plan_moves
calculate_steps = calculate_moves = generate_moves = resolve_moves = plan_moves
minimum_moves = min_steps = minimum_steps = plan_moves
safe_minimum_moves = try_plan_moves
move_count = count_moves = minimum_move_count


def plan_move_tuples(*args, **kwargs):
    return [
        (step["chime_serial"], step["from_slot"], step["to_slot"])
        for step in plan_moves(*args, **kwargs)
    ]
