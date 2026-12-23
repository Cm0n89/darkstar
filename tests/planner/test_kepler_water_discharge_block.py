"""A heater never runs on battery; the battery may still cover the house load."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pulp
import pytest

from planner.solver.kepler import KeplerSolver
from planner.solver.types import (
    EVChargerInput,
    ExcessPVSinkEntry,
    KeplerBenchmark,
    KeplerConfig,
    KeplerInput,
    KeplerInputSlot,
    KeplerResult,
    WaterHeaterInput,
)

START = datetime(2026, 12, 1, 18, 0)
N_SLOTS = 8
FORCED = [0, 1]


def _slots(pv_kwh: float = 0.0) -> list[KeplerInputSlot]:
    return [
        KeplerInputSlot(
            start_time=START + timedelta(minutes=15 * i),
            end_time=START + timedelta(minutes=15 * (i + 1)),
            load_kwh=1.0,
            pv_kwh=pv_kwh,
            import_price_sek_kwh=5.0 if i < 4 else 1.0,
            export_price_sek_kwh=0.0,
        )
        for i in range(N_SLOTS)
    ]


def _heater(force: list[int] | None = None) -> WaterHeaterInput:
    return WaterHeaterInput(
        id="wh1",
        power_kw=3.0,
        min_kwh_per_day=0.0,
        max_hours_between_heating=0.0,
        min_spacing_hours=0.0,
        force_on_slots=force,
    )


def _config(**kw) -> KeplerConfig:  # type: ignore[no-untyped-def]
    base = {
        "capacity_kwh": 10.0,
        "min_soc_percent": 10.0,
        "max_soc_percent": 100.0,
        "max_charge_power_kw": 5.0,
        "max_discharge_power_kw": 5.0,
        "charge_efficiency": 0.95,
        "discharge_efficiency": 0.95,
        "wear_cost_sek_per_kwh": 0.1,
        "max_import_power_kw": 25.0,
    }
    base.update(kw)
    return KeplerConfig(**base)  # type: ignore[arg-type]


def _solve(cfg: KeplerConfig, soc: float = 10.0, **kw) -> KeplerResult:  # type: ignore[no-untyped-def]
    return KeplerSolver().solve(KeplerInput(slots=_slots(**kw), initial_soc_kwh=soc), cfg)


HOUSE_KWH = 1.0  # per slot, see _slots
WATER_KWH = 0.75  # 3 kW over one 15 min slot


def _assert_heater_off_battery(result: KeplerResult, pv_kwh: float = 0.0) -> None:
    for s in result.slots:
        water_kwh = s.water_heat_kw * 0.25
        if water_kwh > 0:
            assert s.discharge_kwh <= HOUSE_KWH + 1e-6
            assert water_kwh <= s.grid_import_kwh + pv_kwh + 1e-4


def test_battery_covers_the_house_but_not_the_heater():
    result = _solve(_config(water_heaters=[_heater(FORCED)]), soc=80.0 / 10)
    for i in FORCED:
        assert result.slots[i].water_heat_kw > 0
        assert result.slots[i].discharge_kwh == pytest.approx(HOUSE_KWH, abs=1e-4)
        assert result.slots[i].grid_import_kwh >= WATER_KWH - 1e-4
    _assert_heater_off_battery(result)


def test_no_battery_export_in_heating_slot():
    slots = _slots()
    for slot in slots[:2]:
        slot.export_price_sek_kwh = 4.9  # below import, so only the battery could export
    cfg = _config(water_heaters=[_heater(FORCED)])
    result = KeplerSolver().solve(KeplerInput(slots=slots, initial_soc_kwh=10.0), cfg)
    for i in FORCED:
        assert result.slots[i].discharge_kwh <= HOUSE_KWH + 1e-6
        assert result.slots[i].grid_export_kwh == pytest.approx(0.0, abs=1e-6)
    # Without a heater the same prices export from the battery.
    free = KeplerSolver().solve(KeplerInput(slots=slots, initial_soc_kwh=10.0), _config())
    assert free.slots[0].grid_export_kwh > 0.1


def test_no_limit_row_when_house_load_reaches_max_discharge():
    cfg = _config(water_heaters=[_heater(FORCED)], max_discharge_power_kw=2.0)
    result = _solve(cfg, soc=8.0)
    # Max discharge (0.5 kWh) is below the 1 kWh house load: the battery runs flat out.
    assert result.slots[0].discharge_kwh == pytest.approx(0.5, abs=1e-4)
    assert result.slots[0].grid_import_kwh >= WATER_KWH - 1e-4


def test_two_heaters_share_the_house_limit():
    heaters = [_heater(FORCED), replace(_heater(FORCED), id="wh2")]
    result = _solve(_config(water_heaters=heaters), soc=8.0)
    for i in FORCED:
        assert result.slots[i].water_heat_kw == pytest.approx(6.0)
        assert result.slots[i].discharge_kwh <= HOUSE_KWH + 1e-6
        assert result.slots[i].grid_import_kwh >= 2 * WATER_KWH - 1e-4


def test_live_ev_charging_in_heating_slot_blocks_all_discharge():
    charger = EVChargerInput(
        id="ev1",
        max_power_kw=11.0,
        battery_capacity_kwh=60.0,
        current_soc_percent=50.0,
        plugged_in=True,
        deadline=START + timedelta(minutes=15 * 2),
        required_kwh=5.0,
    )
    result = _solve(_config(water_heaters=[_heater(FORCED)], ev_chargers=[charger]), soc=8.0)
    for i in FORCED:
        assert result.slots[i].ev_charger_results["ev1"] > 0
        assert result.slots[i].discharge_kwh == pytest.approx(0.0, abs=1e-6)


def test_forced_heater_above_import_limit_stays_feasible():
    cfg = _config(water_heaters=[_heater(FORCED)], max_import_power_kw=1.0)
    result = _solve(cfg, soc=1.0)
    assert result.is_optimal
    for i in FORCED:
        assert result.slots[i].water_heat_kw > 0


def test_boost_slot_never_uses_battery_for_the_heater():
    cfg = _config(
        water_heaters=[_heater()],
        excess_pv_slots=[True] * N_SLOTS,
        excess_pv_priority=[
            ExcessPVSinkEntry(type="water_heater_boost", effective_reward_sek_per_kwh=5.0)
        ],
        excess_pv_soc_threshold_percent=0.0,
    )
    result = _solve(cfg, soc=9.9, pv_kwh=5.0)
    boosting = [s for s in result.slots if s.water_heating_boost.get("wh1")]
    assert boosting
    assert all(s.discharge_kwh <= HOUSE_KWH + 1e-6 for s in boosting)
    _assert_heater_off_battery(result, pv_kwh=5.0)


def test_no_new_binary_variables():
    seen: list[str] = []
    orig = pulp.LpProblem.solve

    def spy(self, *a, **k):  # type: ignore[no-untyped-def]
        seen.extend(v.name for v in self.variables())
        return orig(self, *a, **k)

    pulp.LpProblem.solve = spy  # type: ignore[method-assign]
    try:
        _solve(_config(water_heaters=[_heater(FORCED)]))
    finally:
        pulp.LpProblem.solve = orig  # type: ignore[method-assign]
    assert seen
    assert not any("any_water" in n for n in seen)


def test_water_with_assumed_plugged_ev_shares_grid_and_pv_limit():
    charger = EVChargerInput(
        id="ev1",
        max_power_kw=11.0,
        battery_capacity_kwh=60.0,
        current_soc_percent=50.0,
        plugged_in=False,
        assumed_plugged=True,
        deadline=START + timedelta(minutes=15 * 4),
        required_kwh=5.0,
        control_type="current",
        min_power_kw=4.2,
    )
    result = _solve(_config(water_heaters=[_heater(FORCED)], ev_chargers=[charger]))
    assert result.is_optimal
    for s in result.slots:
        water_kwh = s.water_heat_kw * 0.25
        ev_kwh = s.ev_charger_results.get("ev1", 0.0) * 0.25
        assert water_kwh + ev_kwh <= s.grid_import_kwh + 1e-4  # pv_kwh is 0
        if water_kwh > 0:
            assert s.discharge_kwh <= HOUSE_KWH + 1e-6


def test_benchmark_mode_unaffected_by_water_block():
    # Task 1.3: benchmark mode drops all devices (recorded heating is in the load),
    # so the new water constraints never apply there and the solve stays feasible.
    bench = KeplerBenchmark(terminal_soc_kwh=5.0, no_discharge_slots=[False] * N_SLOTS)

    def run(cfg: KeplerConfig) -> KeplerResult:
        return KeplerSolver().solve(
            KeplerInput(slots=_slots(), initial_soc_kwh=5.0, benchmark=bench), cfg
        )

    with_water = run(_config(water_heaters=[_heater(FORCED)]))
    without = run(_config())
    assert with_water.is_optimal
    assert [round(s.discharge_kwh, 6) for s in with_water.slots] == [
        round(s.discharge_kwh, 6) for s in without.slots
    ]
