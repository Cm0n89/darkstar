"""Heater on/off is per 15 min for 12 h, then per local wall-clock hour (design D4)."""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import pairwise
from unittest.mock import patch

import pytest
import pytz

from planner.solver import kepler as kepler_module
from planner.solver.kepler import KeplerSolver, hourly_tied_slots
from planner.solver.types import (
    ExcessPVSinkEntry,
    KeplerConfig,
    KeplerInput,
    KeplerInputSlot,
    KeplerResult,
    WaterHeaterInput,
)

TZ = pytz.timezone("Europe/Stockholm")


def _slots(start: datetime, count: int, prices=None, pv_kwh: float = 0.0):
    """15 min slots from a local wall time, stepping in real time (DST safe)."""
    first = TZ.localize(start).astimezone(pytz.UTC)
    out = []
    for i in range(count):
        begin = (first + timedelta(minutes=15 * i)).astimezone(TZ)
        end = (first + timedelta(minutes=15 * (i + 1))).astimezone(TZ)
        out.append(
            KeplerInputSlot(
                start_time=begin,
                end_time=end,
                load_kwh=0.2,
                pv_kwh=pv_kwh,
                import_price_sek_kwh=prices[i] if prices else 1.0 + (i % 7) * 0.3,
                export_price_sek_kwh=0.0,
            )
        )
    return out


def _heater(**kw) -> WaterHeaterInput:
    base = {
        "id": "wh1",
        "power_kw": 3.0,
        "min_kwh_per_day": 3.0,
        "max_hours_between_heating": 0.0,
        "min_spacing_hours": 0.0,
    }
    base.update(kw)
    return WaterHeaterInput(**base)


def _config(heater: WaterHeaterInput, **kw) -> KeplerConfig:
    base = {
        "capacity_kwh": 10.0,
        "min_soc_percent": 10.0,
        "max_soc_percent": 100.0,
        "max_charge_power_kw": 5.0,
        "max_discharge_power_kw": 5.0,
        "charge_efficiency": 0.95,
        "discharge_efficiency": 0.95,
        "wear_cost_sek_per_kwh": 0.1,
        "water_heaters": [heater],
        "water_reliability_penalty_sek": 100.0,
        "solver_gap_rel": 0.0,
    }
    base.update(kw)
    return KeplerConfig(**base)


def _solve_capturing(slots, config) -> tuple[KeplerResult, list[int]]:
    """Solve and return the plan plus the slots tied to their predecessor."""
    tied: list[int] = []
    real = kepler_module.hourly_tied_slots

    def spy(*args):
        out = real(*args)
        tied.extend(out)
        return out

    with patch("planner.solver.kepler.hourly_tied_slots", side_effect=spy):
        result = KeplerSolver().solve(KeplerInput(slots=slots, initial_soc_kwh=5.0), config)
    return result, tied


def _heat(result: KeplerResult) -> list[int]:
    return [1 if s.water_heat_kw > 0 else 0 for s in result.slots]


def _groups(slots, tied: list[int]) -> list[list[str]]:
    """Grouped slot start times (HH:MM with offset) of the grouped part."""
    groups: list[list[int]] = []
    for t in tied:
        if groups and groups[-1][-1] == t - 1:
            groups[-1].append(t)
        else:
            groups.append([t - 1, t])
    return [[slots[t].start_time.strftime("%H:%M%z") for t in g] for g in groups]


def _tied(slots, heater, quota_days=None) -> list[int]:
    days = quota_days or {t: (s.start_time.date(),) for t, s in enumerate(slots)}
    return hourly_tied_slots(slots, heater, days, TZ)


def test_nothing_is_tied_within_the_first_12_hours():
    slots = _slots(datetime(2026, 12, 1, 8, 0), 48)
    assert _tied(slots, _heater()) == []


def test_partial_first_hour_and_partial_last_hour():
    # Start 08:15: the mark is 20:15, so 20:15-20:45 is one three-slot step.
    slots = _slots(datetime(2026, 12, 1, 8, 15), 48 + 3 + 2)
    groups = _groups(slots, _tied(slots, _heater()))
    assert [[g.split("+")[0] for g in group] for group in groups] == [
        ["20:15", "20:30", "20:45"],
        ["21:00", "21:15"],
    ]


def test_heat_is_equal_within_each_hour_and_free_per_quarter_before():
    slots = _slots(datetime(2026, 12, 1, 8, 15), 96)
    result, tied = _solve_capturing(slots, _config(_heater()))
    heat = _heat(result)
    assert tied and min(tied) > 48
    assert all(heat[t] == heat[t - 1] for t in tied)


def test_autumn_repeated_hour_is_two_steps():
    slots = _slots(datetime(2026, 10, 24, 12, 0), 80)
    groups = _groups(slots, _tied(slots, _heater()))
    two_oclock = [g for g in groups if g[0].startswith("02:00")]
    assert [len(g) for g in two_oclock] == [4, 4]
    assert [g[0] for g in two_oclock] == ["02:00+0200", "02:00+0100"]


def test_spring_missing_hour_keeps_whole_hours():
    slots = _slots(datetime(2026, 3, 28, 12, 0), 80)
    groups = _groups(slots, _tied(slots, _heater()))
    assert not [g for g in groups if g[0].startswith("02:")]
    assert all(len(g) == 4 for g in groups)
    assert {"01:00+0100", "03:00+0200"} <= {g[0] for g in groups}


@pytest.mark.parametrize("day", [datetime(2026, 10, 24, 12, 0), datetime(2026, 3, 28, 12, 0)])
def test_dst_days_solve(day):
    result, tied = _solve_capturing(_slots(day, 100), _config(_heater()))
    assert result.is_optimal
    assert all(_heat(result)[t] == _heat(result)[t - 1] for t in tied)


@pytest.mark.parametrize("kind", ["blocked_slots", "ready_slots", "force_on_slots"])
def test_membership_edge_mid_hour_splits_the_step(kind):
    slots = _slots(datetime(2026, 12, 1, 8, 0), 64)  # grouped from 20:00 (slot 48)
    heater = _heater(**{kind: list(range(54))})  # ends at 21:30
    groups = _groups(slots, _tied(slots, heater))
    assert [[g.split("+")[0] for g in group] for group in groups][1:3] == [
        ["21:00", "21:15"],
        ["21:30", "21:45"],
    ]


def test_vacation_ending_mid_hour_can_still_heat_after_it():
    slots = _slots(datetime(2026, 12, 1, 8, 0), 56, prices=[5.0] * 54 + [0.1] * 2)
    heater = _heater(blocked_slots=list(range(54)), ready_slots=[54, 55], ready_kwh=1.5)
    result, _ = _solve_capturing(slots, _config(heater, water_reliability_penalty_sek=100.0))
    assert _heat(result) == [0] * 54 + [1, 1]


def test_fractional_quota_boundary_splits_the_step():
    # Quota days end 02:15: the 02:00 hour holds one slot of the old day.
    slots = _slots(datetime(2026, 12, 1, 8, 0), 96)
    _, tied = _solve_capturing(slots, _config(_heater(), defer_up_to_hours=2.25))
    groups = [[g.split("+")[0] for g in group] for group in _groups(slots, tied)]
    assert ["02:15", "02:30", "02:45"] in groups
    assert not any("02:00" in group and "02:15" in group for group in groups)


def test_forced_slots_reaching_past_12_hours_stay_feasible():
    slots = _slots(datetime(2026, 12, 1, 8, 0), 64)
    heater = _heater(min_spacing_hours=2.0, force_on_slots=list(range(50)))
    result, _ = _solve_capturing(slots, _config(heater))
    assert _heat(result)[:50] == [1] * 50


def test_spacing_and_gap_rules_still_apply_to_hourly_steps():
    slots = _slots(datetime(2026, 12, 1, 8, 0), 120)
    heater = _heater(min_spacing_hours=3.0, max_hours_between_heating=8.0, min_kwh_per_day=4.5)
    config = _config(
        heater,
        water_heating_max_gap_hours=8.0,
        water_gap_penalty_sek=50.0,
        water_block_start_penalty_sek=1.0,
        solver_gap_rel=0.005,
    )
    result, tied = _solve_capturing(slots, config)
    heat = _heat(result)
    assert all(heat[t] == heat[t - 1] for t in tied)
    starts = [t for t, on in enumerate(heat) if on and (t == 0 or not heat[t - 1])]
    ends = [t for t, on in enumerate(heat) if on and (t + 1 == len(heat) or not heat[t + 1])]
    assert len(starts) > 1
    assert all(start - end - 1 >= 12 for end, start in zip(ends, starts[1:], strict=False))
    off_edges = [-1, *[t for t, on in enumerate(heat) if on], len(heat)]
    assert max(b - a - 1 for a, b in pairwise(off_edges)) * 0.25 <= 8.0


def test_boost_stays_per_slot():
    # One non-excess slot in a grouped hour must not forbid boost in the whole hour.
    slots = _slots(datetime(2026, 12, 1, 8, 0), 56, pv_kwh=2.0)
    excess = [False] * 48 + [True] * 8
    excess[49] = False
    config = _config(
        _heater(min_kwh_per_day=0.0),
        excess_pv_slots=excess,
        excess_pv_priority=[
            ExcessPVSinkEntry(type="water_heater_boost", effective_reward_sek_per_kwh=5.0)
        ],
        excess_pv_soc_threshold_percent=0.0,
    )
    result, tied = _solve_capturing(slots, config)
    assert {49, 50, 51} <= set(tied)
    boost = [bool(s.water_heating_boost.get("wh1")) for s in result.slots]
    assert not boost[49]
    assert boost[48] and boost[50] and boost[51]
