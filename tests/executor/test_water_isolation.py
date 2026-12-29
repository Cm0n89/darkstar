"""Water heating: the battery may supply the house load but never a heater."""

import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.ha_client import PowerReading
from backend.loads.service import HeaterReading, LoadDisaggregator
from executor.actions import ActionDispatcher, HACallError
from executor.config import (
    ControllerConfig,
    ExecutorConfig,
    InverterConfig,
    WaterHeaterDeviceConfig,
    WaterHeaterGlobalConfig,
)
from executor.controller import (
    EV_ISOLATION_REASON,
    EV_WATER_ISOLATION_REASON,
    HOLD_REASON,
    MIN_SOC_GUARD_REASON,
    WATER_CAP_REASON,
    WATER_ISOLATION_REASON,
    BatteryPlanState,
    Controller,
    discharge_cap_command,
    make_decision,
)
from executor.engine import ExecutorEngine
from executor.override import OverrideResult, OverrideType, SlotPlan, SystemState
from executor.profiles import load_profile, load_profile_yaml, parse_profile


@pytest.fixture
def controller():
    return Controller(ControllerConfig(), InverterConfig())


def _decide(controller, slot, soc=50.0):
    state = SystemState(current_soc_percent=soc, min_soc_percent=10.0)
    return make_decision(
        slot, state, None, controller.config, controller.inverter_config, None, None
    )


def _pv_charge_slot(**kwargs):
    return SlotPlan(
        charge_kw=3.0,
        grid_charge_kw=0.0,
        discharge_kw=0.0,
        export_kw=0.0,
        soc_target=80,
        **kwargs,
    )


class TestControllerWaterIsolation:
    def test_pv_charge_with_water_flag_idles_with_water_reason(self, controller):
        decision = _decide(controller, _pv_charge_slot(discharge_blocked_by_water=True))
        assert decision.mode_intent == "idle"
        assert WATER_ISOLATION_REASON in decision.reason

    def test_pv_charge_without_flag_is_self_consumption(self, controller):
        decision = _decide(controller, _pv_charge_slot())
        assert decision.mode_intent == "self_consumption"

    def test_hold_slot_with_water_flag_uses_water_reason(self, controller):
        slot = SlotPlan(discharge_kw=0.0, soc_target=60, discharge_blocked_by_water=True)
        decision = _decide(controller, slot, soc=65.0)
        assert decision.mode_intent == "idle"
        assert WATER_ISOLATION_REASON in decision.reason
        assert HOLD_REASON not in decision.reason

    def test_water_isolation_at_floor_keeps_soc_target(self, controller):
        slot = SlotPlan(discharge_kw=0.0, soc_target=30, discharge_blocked_by_water=True)
        decision = _decide(controller, slot, soc=30.0)
        assert decision.mode_intent == "idle"
        assert decision.soc_target == 30

    def test_grid_charge_below_target_is_kept(self, controller):
        slot = SlotPlan(
            charge_kw=3.0,
            grid_charge_kw=3.0,
            discharge_kw=0.0,
            soc_target=80,
            discharge_blocked_by_water=True,
        )
        assert _decide(controller, slot, soc=40.0).mode_intent == "charge"

    def test_composes_with_min_soc_guard(self, controller):
        state = SystemState(current_soc_percent=10.0, min_soc_percent=10.0)
        slot = _pv_charge_slot(discharge_blocked_by_water=True)
        decision = make_decision(
            slot, state, None, controller.config, controller.inverter_config, None, None
        )
        assert decision.mode_intent == "idle"
        assert WATER_ISOLATION_REASON in decision.reason
        assert MIN_SOC_GUARD_REASON not in decision.reason

    def test_ev_only_reason_unchanged(self, controller):
        decision = _decide(controller, _pv_charge_slot(discharge_blocked_by_ev=True))
        assert EV_ISOLATION_REASON in decision.reason
        assert WATER_ISOLATION_REASON not in decision.reason

    def test_combined_reason_names_both(self, controller):
        slot = _pv_charge_slot(discharge_blocked_by_ev=True, discharge_blocked_by_water=True)
        decision = _decide(controller, slot)
        assert decision.mode_intent == "idle"
        assert EV_WATER_ISOLATION_REASON in decision.reason

    def test_ev_planned_plus_water_flag_is_combined(self, controller):
        slot = _pv_charge_slot(ev_charging_kw=6.0, discharge_blocked_by_water=True)
        assert EV_WATER_ISOLATION_REASON in _decide(controller, slot).reason

    def test_manual_boost_override_unchanged(self, controller):
        state = SystemState(current_soc_percent=50.0, min_soc_percent=10.0)
        boost = OverrideResult(
            override_needed=True,
            override_type=OverrideType.FORCE_HEAT,
            priority=8.0,
            reason="Water Boost active",
            actions={"soc_target": 50, "water_temp": 65},
        )

        def run(slot):
            return make_decision(
                slot, state, boost, controller.config, controller.inverter_config, None, None
            )

        plain = run(SlotPlan(soc_target=50))
        flagged = run(SlotPlan(soc_target=50, discharge_blocked_by_water=True))
        assert plain.mode_intent == flagged.mode_intent == "idle"
        assert plain.soc_target == flagged.soc_target
        assert plain.discharge_value == flagged.discharge_value == 0.0
        assert plain.source == flagged.source == "override"


DEYE = load_profile("deye")
SUNGROW = load_profile("sungrow")
GENERIC = load_profile("generic")
FRONIUS = load_profile("fronius")


def _inverter_config(profile):
    """Executor inverter config with every profile entity resolved."""
    entities = {key: f"{definition.domain}.{key}" for key, definition in profile.entities.items()}
    return InverterConfig(control_unit=profile.behavior.control_unit, custom_entities=entities)


class FakeHA:
    """Entity states in memory; records writes and can refuse them."""

    def __init__(self, states=None, attributes=None):
        self.states = dict(states or {})
        self.attributes = dict(attributes or {})
        self.writes: list[tuple[str, object]] = []
        self.fail: set[str] = set()
        self.ignore: set[str] = set()

    async def get_state(self, entity_id):
        return {
            "state": self.states.get(entity_id, "0"),
            "attributes": self.attributes.get(entity_id, {}),
        }

    async def get_state_value(self, entity_id):
        return self.states.get(entity_id, "0")

    async def _write(self, entity_id, value):
        if entity_id in self.fail:
            raise HACallError(f"write refused: {entity_id}")
        self.writes.append((entity_id, value))
        if entity_id not in self.ignore:
            self.states[entity_id] = str(value)
        return True

    set_number = set_select_option = _write

    async def set_switch(self, entity_id, state):
        return await self._write(entity_id, "on" if state else "off")


def _dispatcher(profile, ha=None):
    config = ExecutorConfig(inverter=_inverter_config(profile))
    return ActionDispatcher(ha or FakeHA(), config, profile=profile)


def _limit_entity(profile):
    key = profile.discharge_limit_entity() or "max_discharge_current"
    return f"number.{key}"


class TestCapability:
    @pytest.mark.parametrize(
        "profile", [DEYE, SUNGROW, GENERIC, FRONIUS], ids=lambda p: p.metadata.name
    )
    def test_profiles_that_can_limit(self, profile):
        assert _dispatcher(profile).discharge_limit_entity() == _limit_entity(profile)

    def test_fronius_without_the_limit_entity_cannot(self):
        dispatcher = _dispatcher(FRONIUS)
        del dispatcher.config.inverter.custom_entities["max_discharge_power"]
        assert dispatcher.discharge_limit_entity() is None

    def test_limited_mode_must_write_the_limit(self):
        data = load_profile_yaml(Path("profiles/fronius.yaml"))
        assert parse_profile(data).validate()[0]
        data["modes"]["limited_discharge"]["actions"].pop()
        valid, errors = parse_profile(data).validate()
        assert not valid
        assert any("limited_discharge" in e for e in errors)

    def test_unresolved_entity_cannot(self):
        dispatcher = _dispatcher(GENERIC)
        del dispatcher.config.inverter.custom_entities["max_discharge_current"]
        dispatcher.config.inverter.max_discharge_current = None
        assert dispatcher.discharge_limit_entity() is None

    def test_deye_floor(self):
        assert DEYE.behavior.min_discharge_a == 15
        assert GENERIC.behavior.min_discharge_a == 0


class TestCapCommand:
    @pytest.mark.parametrize(
        ("profile", "cap_w", "command"),
        [
            (DEYE, 1000.0, 20.0),  # 20.8 A floored to the 5 A step
            (DEYE, 720.0, 15.0),
            (DEYE, 719.0, 0.0),  # below the 15 A floor: full block
            (GENERIC, 1000.0, 20.0),
            (GENERIC, 47.0, 0.0),
            (SUNGROW, 1999.0, 1900.0),
            (SUNGROW, 99.0, 0.0),
            (GENERIC, 100_000.0, 185.0),  # never above the configured maximum
            (SUNGROW, 100_000.0, 5000.0),
        ],
    )
    def test_converts_floors_and_clamps(self, profile, cap_w, command):
        assert (
            discharge_cap_command(cap_w, ControllerConfig(), _inverter_config(profile), profile)
            == command
        )


def _controller_decide(slot, profile=DEYE, soc=60.0, plan_state=None):
    state = SystemState(current_soc_percent=soc, min_soc_percent=10.0)
    return make_decision(
        slot,
        state,
        None,
        ControllerConfig(),
        _inverter_config(profile),
        None,
        None,
        profile,
        plan_state,
    )


class TestControllerDischargeLimit:
    def test_discharge_slot_is_capped_self_consumption(self):
        decision = _controller_decide(
            SlotPlan(discharge_kw=2.0, soc_target=20, discharge_cap_w=1000.0)
        )
        assert decision.mode_intent == "self_consumption"
        assert decision.discharge_cap == 20.0
        assert decision.max_discharge == decision.discharge_value == 20.0
        assert f"{WATER_CAP_REASON} (20 A)" in decision.reason
        assert decision.cap_fallback_soc_target == 60

    def test_export_slot_never_exports(self):
        slot = SlotPlan(discharge_kw=5.0, export_kw=4.0, soc_target=20, discharge_cap_w=1000.0)
        decision = _controller_decide(slot)
        assert decision.mode_intent == "self_consumption"
        assert decision.export_power_w == decision.export_with_load_w == 0.0
        assert decision.discharge_value == 20.0

    def test_export_slot_at_its_floor_idles(self):
        slot = SlotPlan(discharge_kw=5.0, export_kw=4.0, soc_target=60, discharge_cap_w=1000.0)
        assert _controller_decide(slot).mode_intent == "idle"

    def test_hold_slot_stays_idle(self):
        decision = _controller_decide(SlotPlan(soc_target=20, discharge_cap_w=1000.0))
        assert decision.mode_intent == "idle"
        assert decision.discharge_cap is None
        assert HOLD_REASON in decision.reason

    def test_pv_charge_slot_charges_and_is_capped(self):
        decision = _controller_decide(_pv_charge_slot(discharge_cap_w=1000.0))
        assert decision.mode_intent == "self_consumption"
        assert decision.discharge_cap == 20.0
        assert decision.charge_value > 0

    def test_grid_charge_keeps_precedence(self):
        slot = SlotPlan(charge_kw=3.0, grid_charge_kw=3.0, soc_target=80, discharge_cap_w=1000.0)
        decision = _controller_decide(slot)
        assert decision.mode_intent == "charge"
        assert decision.discharge_cap is None

    def test_min_soc_guard_keeps_precedence(self):
        decision = _controller_decide(
            SlotPlan(discharge_kw=2.0, soc_target=5, discharge_cap_w=1000.0), soc=10.0
        )
        assert decision.mode_intent == "idle"
        assert MIN_SOC_GUARD_REASON in decision.reason
        assert decision.discharge_cap is None

    def test_full_block_holds_live_soc_and_only_ratchets_up(self):
        plan_state = BatteryPlanState()
        # The engine zeroes the planned discharge on a full block.
        slot = SlotPlan(soc_target=20, discharge_blocked_by_water=True)

        def target(soc):
            return _controller_decide(slot, soc=soc, plan_state=plan_state).soc_target

        assert target(60.0) == 60
        assert target(58.0) == 60
        assert target(62.0) == 62
        unblocked = SlotPlan(discharge_kw=2.0, soc_target=20)
        assert _controller_decide(unblocked, soc=50.0, plan_state=plan_state).soc_target == 20
        assert target(50.0) == 50

    def test_failed_limit_hold_survives_following_capped_ticks(self):
        plan_state = BatteryPlanState(water_hold_soc=60)
        slot = SlotPlan(discharge_kw=2.0, soc_target=20, discharge_cap_w=1000.0)
        decision = _controller_decide(slot, soc=55.0, plan_state=plan_state)
        assert decision.cap_fallback_soc_target == 60
        assert plan_state.water_hold_soc == 60

    def test_full_block_without_floor_keeps_plan_target(self):
        slot = SlotPlan(soc_target=20, discharge_blocked_by_water=True)
        assert _controller_decide(slot, profile=GENERIC).soc_target == 20


class _StopTick(Exception):
    """Raised by the make_decision spy to end the tick after capturing."""


class TestEngineWaterIsolation:
    @pytest.fixture
    def engine(self):
        with (
            patch("executor.engine.load_executor_config"),
            patch("executor.engine.load_yaml") as mock_yaml,
            patch("executor.engine.ExecutionHistory"),
            patch("executor.engine.LoadDisaggregator") as mock_disagg,
        ):
            mock_yaml.return_value = {
                "system": {"has_battery": True, "has_water_heater": True},
                "ev_chargers": [],
                "water_heaters": [],
            }
            eng = ExecutorEngine()
        eng.config = ExecutorConfig(
            water_heater=WaterHeaterGlobalConfig(temp_normal=60, temp_off=40),
            water_heater_devices=[
                WaterHeaterDeviceConfig(id="vvb", target_entity="switch.vvb", control_type="switch")
            ],
            inverter=_inverter_config(DEYE),
        )
        eng.ha_client = None
        eng.inverter_profile = DEYE
        eng.dispatcher = _dispatcher(DEYE)
        eng.dispatcher.config = eng.config
        eng._has_ev_charger = False
        eng._has_battery = True
        eng._load_disaggregator = mock_disagg.return_value
        eng._load_disaggregator.update_current_power = AsyncMock()
        eng._load_disaggregator.has_water_loads.return_value = True
        eng._maybe_request_ev_manual_replan = MagicMock()
        return eng

    async def _tick(
        self,
        engine,
        slot,
        water_kw=0.0,
        ev_kw=0.0,
        *,
        load_kw=4.0,
        load_age_s=0.0,
        heaters=None,
    ):
        """One tick; ``heaters`` maps id -> (kW or None, age in s)."""
        now = datetime.now(UTC)
        if heaters is None:
            heaters = {"vvb": (water_kw, 0.0)}
        readings = {
            heater_id: HeaterReading(kw, now - timedelta(seconds=age))
            for heater_id, (kw, age) in heaters.items()
        }
        disagg = engine._load_disaggregator
        disagg.water_heater_readings.return_value = readings
        disagg.get_total_water_power.return_value = sum(
            r.power_kw or 0.0 for r in readings.values()
        )
        disagg.get_total_ev_power.return_value = ev_kw
        engine._gather_system_state = AsyncMock(
            return_value=SystemState(
                current_soc_percent=65.0,
                min_soc_percent=10.0,
                load_reading_kw=load_kw,
                load_reading_at=None if load_kw is None else now - timedelta(seconds=load_age_s),
            )
        )
        engine._load_current_slot = MagicMock(return_value=(slot, "slot"))
        captured: dict = {}

        def spy(passed_slot, *args, **kwargs):
            captured["slot"] = passed_slot
            captured["decision"] = make_decision(passed_slot, *args, **kwargs)
            raise _StopTick

        with patch("executor.engine.make_decision", side_effect=spy):
            await engine._tick()
        return captured["slot"], captured["decision"]

    @staticmethod
    def _slot(**kwargs):
        return SlotPlan(discharge_kw=1.0, soc_target=50, **kwargs)

    @pytest.mark.parametrize(
        ("power", "limited"),
        [(0.099, False), (0.100, False), (0.101, True), (2.0, True)],
    )
    @pytest.mark.asyncio
    async def test_detection_threshold(self, engine, power, limited):
        slot, _ = await self._tick(engine, self._slot(), water_kw=power)
        assert (slot.discharge_cap_w is not None) is limited
        assert slot.discharge_blocked_by_water is False
        assert slot.discharge_kw == 1.0

    @pytest.mark.asyncio
    async def test_unplanned_heating_is_limited_to_house_load(self, engine):
        slot, decision = await self._tick(engine, self._slot(), water_kw=2.0)
        assert slot.discharge_cap_w == pytest.approx(2000.0)
        assert decision.mode_intent == "self_consumption"
        assert decision.discharge_cap == 40.0  # 2000 W / 48 V floored to 5 A

    @pytest.mark.parametrize(
        "plan",
        [
            {"water_heater_plans": {"vvb": 3.0}},
            {"water_kw": 3.0},
            {"water_heating_boost": {"vvb": True}},
        ],
    )
    @pytest.mark.asyncio
    async def test_planned_not_drawing_is_limited(self, engine, plan):
        slot, decision = await self._tick(engine, self._slot(**plan), water_kw=0.0)
        assert slot.discharge_cap_w == pytest.approx(4000.0)
        assert decision.discharge_cap == 80.0

    @pytest.mark.asyncio
    async def test_planned_below_threshold_does_not_limit(self, engine):
        slot = self._slot(water_heater_plans={"vvb": 0.05}, water_kw=0.05)
        passed, _ = await self._tick(engine, slot)
        assert passed.discharge_cap_w is None
        assert passed.discharge_blocked_by_water is False

    @pytest.mark.asyncio
    async def test_heater_stops_mid_slot(self, engine):
        await self._tick(engine, self._slot(), water_kw=2.0)
        passed, decision = await self._tick(engine, self._slot(), water_kw=0.0)
        assert passed.discharge_cap_w is None
        assert decision.discharge_cap is None
        assert decision.max_discharge == 185

    @pytest.mark.asyncio
    async def test_two_heaters(self, engine):
        passed, _ = await self._tick(
            engine,
            self._slot(),
            load_kw=6.0,
            heaters={"vvb": (3.0, 0.0), "tank": (2.0, 0.0)},
        )
        assert passed.discharge_cap_w == pytest.approx(1000.0)

    @pytest.mark.asyncio
    async def test_previous_tick_lower_house_load_is_used(self, engine):
        await self._tick(engine, self._slot(), load_kw=1.0)
        # The load sensor shows the new heater before the heater sensor does.
        passed, _ = await self._tick(
            engine, self._slot(water_heater_plans={"vvb": 3.0}), load_kw=4.0
        )
        assert passed.discharge_cap_w == pytest.approx(1000.0)
        passed, _ = await self._tick(
            engine, self._slot(water_heater_plans={"vvb": 3.0}), load_kw=4.0
        )
        assert passed.discharge_cap_w == pytest.approx(4000.0)

    @pytest.mark.asyncio
    async def test_old_previous_value_is_dropped(self, engine):
        engine._house_load_prev = (0.5, time.monotonic() - 3 * engine.config.interval_seconds)
        passed, _ = await self._tick(engine, self._slot(), water_kw=2.0)
        assert passed.discharge_cap_w == pytest.approx(2000.0)

    @pytest.mark.parametrize(
        ("kwargs", "cause"),
        [
            ({"load_age_s": 3600.0}, "total load unavailable or stale"),
            ({"load_kw": None}, "total load unavailable or stale"),
            ({"heaters": {"vvb": (None, 0.0)}}, "water heater or EV power unavailable"),
            ({"heaters": {}}, "planned heater vvb has no power sensor"),
            ({"heaters": {"vvb": (0.0, 3600.0)}}, "planned heater vvb reading is stale"),
            ({"load_kw": 0.5}, "house load below the smallest discharge limit"),
        ],
    )
    @pytest.mark.asyncio
    async def test_full_block_when_limit_cannot_be_trusted(self, engine, kwargs, cause):
        passed, decision = await self._tick(
            engine, self._slot(water_heater_plans={"vvb": 3.0}), **kwargs
        )
        assert passed.discharge_blocked_by_water is True
        assert passed.discharge_cap_w is None
        assert passed.discharge_kw == 0.0
        assert decision.mode_intent == "idle"
        assert decision.soc_target == 65  # Deye: live SoC held
        assert engine._water_block_cause == cause

    @pytest.mark.asyncio
    async def test_freshness_scales_with_interval(self, engine):
        engine.config.interval_seconds = 300
        passed, _ = await self._tick(engine, self._slot(), water_kw=2.0, load_age_s=899.0)
        assert passed.discharge_cap_w is not None
        engine.config.interval_seconds = 5
        passed, _ = await self._tick(engine, self._slot(), water_kw=2.0, load_age_s=181.0)
        assert passed.discharge_blocked_by_water is True

    @pytest.mark.asyncio
    async def test_quiet_unplanned_heater_still_detected(self, engine):
        passed, _ = await self._tick(engine, self._slot(), heaters={"vvb": (2.0, 3600.0)})
        assert passed.discharge_cap_w == pytest.approx(2000.0)

    @pytest.mark.asyncio
    async def test_unavailable_unplanned_heater_alone_does_not_block(self, engine):
        passed, _ = await self._tick(engine, self._slot(), heaters={"vvb": (None, 0.0)})
        assert passed.discharge_blocked_by_water is False
        assert passed.discharge_cap_w is None

    @pytest.mark.asyncio
    async def test_profile_without_limit_is_idle(self, engine):
        engine.inverter_profile = FRONIUS
        engine.dispatcher = _dispatcher(FRONIUS)
        del engine.dispatcher.config.inverter.custom_entities["max_discharge_power"]
        passed, decision = await self._tick(engine, self._slot(), water_kw=2.0)
        assert passed.discharge_blocked_by_water is True
        assert decision.mode_intent == "idle"
        assert engine._water_block_cause == "inverter cannot limit discharge"

    @pytest.mark.asyncio
    async def test_poll_failure_counts_heaters_unavailable(self, engine, caplog):
        caplog.set_level(logging.INFO)
        engine._load_disaggregator.update_current_power = AsyncMock(
            side_effect=RuntimeError("boom")
        )
        for _ in range(2):
            passed, _ = await self._tick(engine, self._slot())
            assert passed.discharge_blocked_by_water is False
        assert caplog.text.count("Water heater power monitoring failed") == 1
        passed, _ = await self._tick(engine, self._slot(water_heater_plans={"vvb": 3.0}))
        assert passed.discharge_blocked_by_water is True

    @pytest.mark.asyncio
    async def test_no_battery_no_isolation_and_no_poll(self, engine):
        engine._has_battery = False
        passed, _ = await self._tick(
            engine, self._slot(water_heater_plans={"vvb": 3.0}), water_kw=3.0
        )
        assert passed.discharge_blocked_by_water is False
        assert passed.discharge_cap_w is None
        engine._load_disaggregator.update_current_power.assert_not_called()

    @pytest.mark.asyncio
    async def test_start_and_end_logged_once(self, engine, caplog):
        caplog.set_level(logging.INFO)
        for _ in range(3):
            await self._tick(engine, self._slot(), water_kw=2.0)
        await self._tick(engine, self._slot())
        await self._tick(engine, self._slot())
        assert caplog.text.count("Water heating detected") == 1
        assert caplog.text.count("Water heating ended") == 1

    @pytest.mark.asyncio
    async def test_ev_and_water_combined_then_ev_ends(self, engine):
        engine._has_ev_charger = True
        passed, decision = await self._tick(
            engine, self._slot(), water_kw=2.0, ev_kw=7.0, load_kw=10.0
        )
        assert passed.discharge_blocked_by_ev is True
        assert passed.discharge_blocked_by_water is True
        assert passed.discharge_cap_w is None
        assert passed.discharge_kw == 0.0
        assert EV_WATER_ISOLATION_REASON in decision.reason

        passed, decision = await self._tick(engine, self._slot(), water_kw=2.0, load_kw=3.0)
        assert passed.discharge_blocked_by_ev is False
        assert passed.discharge_blocked_by_water is False
        assert passed.discharge_cap_w == pytest.approx(1000.0)
        assert WATER_CAP_REASON in decision.reason

    @pytest.mark.asyncio
    async def test_ev_power_is_not_house_load(self, engine):
        # An EV drawing below the isolation threshold is still subtracted.
        engine._has_ev_charger = True
        passed, _ = await self._tick(engine, self._slot(), water_kw=2.0, ev_kw=0.1)
        assert passed.discharge_cap_w == pytest.approx(1900.0)

    @pytest.mark.asyncio
    async def test_ev_only_unchanged(self, engine):
        engine._has_ev_charger = True
        passed, decision = await self._tick(engine, self._slot(), ev_kw=7.0, load_kw=8.0)
        assert passed.discharge_blocked_by_water is False
        assert passed.discharge_cap_w is None
        assert EV_ISOLATION_REASON in decision.reason


    @pytest.mark.asyncio
    async def test_failed_limit_hold_is_latched_across_ticks(self, engine):
        limit = _limit_entity(DEYE)
        ha = FakeHA({limit: "185"})
        ha.fail.add(limit)
        engine.dispatcher.ha = ha
        engine.status.enabled = True

        async def run(soc):
            await self._tick(engine, self._slot(), water_kw=2.0)
            engine._gather_system_state.return_value.current_soc_percent = soc
            await engine._tick()
            return engine._battery_plan_state.water_hold_soc

        assert await run(65.0) == 65
        assert await run(60.0) == 65
        ha.fail.clear()
        assert await run(60.0) is None


class TestDispatcherDischargeLimit:
    @staticmethod
    def _capped(profile=GENERIC, soc_target=20, **slot):
        cap_w = slot.pop("cap_w", 1000.0)
        return _controller_decide(
            SlotPlan(discharge_kw=2.0, soc_target=soc_target, discharge_cap_w=cap_w, **slot),
            profile=profile,
        )

    @pytest.mark.parametrize("profile", [DEYE, SUNGROW, GENERIC], ids=lambda p: p.metadata.name)
    @pytest.mark.asyncio
    async def test_limit_is_written_first(self, profile):
        entity = _limit_entity(profile)
        ha = FakeHA({entity: "9000"})
        decision = self._capped(profile)
        cap = decision.discharge_cap
        results = await _dispatcher(profile, ha).execute(decision)
        assert ha.writes[0] == (entity, cap)
        assert [w for w in ha.writes if w[0] == entity] == [(entity, cap)]
        assert all(r.success for r in results)
        assert decision.mode_intent == "self_consumption"

    @pytest.mark.parametrize("failure", ["write", "unavailable", "clamp", "ignored"])
    @pytest.mark.asyncio
    async def test_unapplied_limit_becomes_idle(self, failure):
        entity = _limit_entity(DEYE)
        ha = FakeHA({entity: "185"})
        if failure == "write":
            ha.fail.add(entity)
        elif failure == "unavailable":
            ha.states[entity] = "unavailable"
        elif failure == "clamp":
            ha.attributes[entity] = {"min": 50, "max": 185}
        else:
            ha.ignore.add(entity)
        decision = self._capped(DEYE)
        results = await _dispatcher(DEYE, ha).execute(decision)
        assert decision.mode_intent == "idle"
        assert decision.soc_target == 60
        assert decision.discharge_value == 0.0
        assert "Discharge limit not applied" in decision.reason
        assert results[0].success is False
        assert {r.applied_mode for r in results} == {"idle"}
        assert {r.requested_mode for r in results} == {"self_consumption"}

    @pytest.mark.asyncio
    async def test_small_rise_is_not_written(self):
        entity = _limit_entity(GENERIC)
        ha = FakeHA({entity: "17"})
        decision = self._capped()  # 20 A, 3 A above with a 5 A threshold
        await _dispatcher(GENERIC, ha).execute(decision)
        assert entity not in [w[0] for w in ha.writes]
        assert decision.discharge_value == 17.0
        assert decision.mode_intent == "self_consumption"

    @pytest.mark.asyncio
    async def test_large_rise_waits_five_minutes(self):
        entity = _limit_entity(GENERIC)
        ha = FakeHA({entity: "185"})
        dispatcher = _dispatcher(GENERIC, ha)
        await dispatcher.execute(self._capped(cap_w=1000.0))
        await dispatcher.execute(self._capped(cap_w=3000.0))
        assert ha.states[entity] == "20.0"
        dispatcher._last_write_at[entity] -= 301
        await dispatcher.execute(self._capped(cap_w=3000.0))
        assert ha.states[entity] == "62.0"

    @pytest.mark.asyncio
    async def test_fall_is_written_at_once(self):
        entity = _limit_entity(GENERIC)
        ha = FakeHA({entity: "185"})
        dispatcher = _dispatcher(GENERIC, ha)
        await dispatcher.execute(self._capped(cap_w=3000.0))
        await dispatcher.execute(self._capped(cap_w=2900.0))
        assert ha.states[entity] == "60.0"

    @pytest.mark.parametrize("profile", [DEYE, SUNGROW, GENERIC], ids=lambda p: p.metadata.name)
    @pytest.mark.asyncio
    async def test_limit_restored_after_heating(self, profile):
        entity = _limit_entity(profile)
        ha = FakeHA({entity: "9000"})
        dispatcher = _dispatcher(profile, ha)
        await dispatcher.execute(self._capped(profile))
        plain = _controller_decide(SlotPlan(discharge_kw=2.0, soc_target=20), profile=profile)
        await dispatcher.execute(plain)
        assert float(ha.states[entity]) == plain.max_discharge

    @pytest.mark.asyncio
    async def test_generic_restores_limit_after_idle(self):
        entity = _limit_entity(GENERIC)
        ha = FakeHA({entity: "185"})
        dispatcher = _dispatcher(GENERIC, ha)
        await dispatcher.execute(_controller_decide(SlotPlan(soc_target=20), profile=GENERIC))
        assert float(ha.states[entity]) == 0
        await dispatcher.execute(
            _controller_decide(SlotPlan(discharge_kw=2.0, soc_target=20), profile=GENERIC)
        )
        assert float(ha.states[entity]) == 185


MODE = "select.work_mode"
LIMIT = "number.max_discharge_power"


class FroniusHA(FakeHA):
    """fronius_modbus: the limit exists only in its own mode and starts at maximum.

    With ``stale`` a written limit is not shown until ``poll()``.
    """

    def __init__(self, mode="auto", stale=False):
        super().__init__({MODE: mode, LIMIT: "unavailable"})
        self.stale = stale
        self.register = 10240.0

    async def _write(self, entity_id, value):
        if entity_id in self.fail:
            raise HACallError(f"write refused: {entity_id}")
        self.writes.append((entity_id, value))
        if entity_id == MODE:
            self.states[MODE] = str(value)
            limited = value == "Discharge Limit"
            self.register = 10240.0
            self.states[LIMIT] = "10240.0" if limited else "unavailable"
        elif entity_id == LIMIT and entity_id not in self.ignore:
            self.register = float(value)
            if not self.stale:
                self.poll()
        return True

    set_number = set_select_option = _write

    def poll(self):
        self.states[LIMIT] = str(self.register)


class TestFroniusDischargeLimit:
    @pytest.fixture(autouse=True)
    def _clock(self):
        """No real waiting; ``self.now`` is the dispatcher's monotonic clock."""
        self.now = 1000.0
        with (
            patch("executor.actions.asyncio.sleep", new=AsyncMock()),
            patch("executor.actions.time.monotonic", side_effect=lambda: self.now),
        ):
            yield

    @staticmethod
    def _capped(cap_w=1000.0):
        return _controller_decide(
            SlotPlan(discharge_kw=2.0, soc_target=20, discharge_cap_w=cap_w), profile=FRONIUS
        )

    @staticmethod
    def _plain():
        return _controller_decide(SlotPlan(discharge_kw=2.0, soc_target=20), profile=FRONIUS)

    @pytest.mark.parametrize("mode", ["auto", "block_discharging", "charge_from_grid"])
    @pytest.mark.asyncio
    async def test_mode_first_then_limit(self, mode):
        ha = FroniusHA(mode)
        decision = self._capped()
        results = await _dispatcher(FRONIUS, ha).execute(decision)
        assert ha.writes == [(MODE, "Discharge Limit"), (LIMIT, 1000.0)]
        assert all(r.success for r in results)
        assert decision.mode_intent == "self_consumption"
        assert decision.discharge_value == 1000.0

    @pytest.mark.asyncio
    async def test_mode_is_not_selected_again(self):
        """Selecting it again would reset the limit to maximum."""
        ha = FroniusHA()
        dispatcher = _dispatcher(FRONIUS, ha)
        for cap_w in (1000.0, 1000.0, 800.0):
            await dispatcher.execute(self._capped(cap_w))
        assert ha.writes == [(MODE, "Discharge Limit"), (LIMIT, 1000.0), (LIMIT, 800.0)]

    @pytest.mark.asyncio
    async def test_auto_after_heating(self):
        ha = FroniusHA()
        dispatcher = _dispatcher(FRONIUS, ha)
        await dispatcher.execute(self._capped())
        await dispatcher.execute(self._plain())
        assert ha.states[MODE] == "Auto"

    @pytest.mark.parametrize("failing", [MODE, LIMIT])
    @pytest.mark.asyncio
    async def test_failure_blocks_and_waits_before_retry(self, failing):
        ha = FroniusHA()
        ha.fail.add(failing)
        dispatcher = _dispatcher(FRONIUS, ha)
        decision = self._capped()
        results = await dispatcher.execute(decision)
        assert decision.mode_intent == "idle"
        assert "Discharge limit not applied" in decision.reason
        assert {r.applied_mode for r in results} == {"idle"}
        ha.fail.clear()
        ha.writes.clear()
        self.now += 299
        results = await dispatcher.execute(self._capped())
        assert (MODE, "Discharge Limit") not in ha.writes
        assert ha.states[MODE] == "Block Discharging"
        assert [r for r in results if not r.success and not r.skipped] == []
        self.now += 2
        await dispatcher.execute(self._capped())
        assert ha.states[MODE] == "Discharge Limit"
        assert ha.states[LIMIT] == "1000.0"

    @pytest.mark.asyncio
    async def test_stale_read_back_is_not_a_failure(self):
        ha = FroniusHA(stale=True)
        dispatcher = _dispatcher(FRONIUS, ha)
        decision = self._capped()
        await dispatcher.execute(decision)
        assert ha.states[LIMIT] == "10240.0"
        assert decision.mode_intent == "self_consumption"
        ha.poll()
        self.now += 60
        decision = self._capped()
        await dispatcher.execute(decision)
        assert decision.mode_intent == "self_consumption"
        assert ha.states[MODE] == "Discharge Limit"

    @pytest.mark.parametrize("interval", [5, 60])
    @pytest.mark.asyncio
    async def test_limit_never_taken_blocks(self, interval):
        ha = FroniusHA()
        ha.ignore.add(LIMIT)
        dispatcher = _dispatcher(FRONIUS, ha)
        intents = []
        for _ in range(12):
            decision = self._capped()
            await dispatcher.execute(decision)
            intents.append((self.now - 1000.0, decision.mode_intent))
            self.now += interval
        assert {i for t, i in intents if t < 45} == {"self_consumption"}
        assert {i for t, i in intents if 45 <= t < 300} == {"idle"}

    @pytest.mark.asyncio
    async def test_read_back_rounded_up_a_watt_is_accepted(self):
        ha = FroniusHA()
        dispatcher = _dispatcher(FRONIUS, ha)
        await dispatcher.execute(self._capped())
        ha.states[LIMIT] = "1001.0"
        self.now += 60
        decision = self._capped()
        await dispatcher.execute(decision)
        assert decision.mode_intent == "self_consumption"

    @pytest.mark.asyncio
    async def test_outside_reset_is_limited_again(self):
        """Another Modbus client lifting the limit is corrected on the next tick."""
        ha = FroniusHA()
        dispatcher = _dispatcher(FRONIUS, ha)
        await dispatcher.execute(self._capped())
        await dispatcher.execute(self._capped())
        ha.states[LIMIT] = "10240.0"
        self.now += 60
        await dispatcher.execute(self._capped())
        assert ha.states[LIMIT] == "1000.0"


class TestTotalWaterPower:
    @staticmethod
    def _disagg():
        config = {
            "config_version": 2,
            "system": {"has_battery": True},
            "battery": {"capacity_kwh": 10.0},
            "ev_chargers": [],
            "water_heaters": [
                {"id": "wh1", "enabled": True, "sensor": "sensor.wh1", "power_kw": 3.0},
                {
                    "id": "wh2",
                    "enabled": True,
                    "sensor": "sensor.wh2",
                    "power_kw": 3.0,
                    "idle_power_threshold_kw": 0.5,
                },
                {"id": "nosensor", "enabled": True, "power_kw": 3.0},
            ],
            "input_sensors": {},
        }
        return LoadDisaggregator(config)

    @pytest.mark.asyncio
    async def test_sums_heaters_and_applies_idle_cutoff(self):
        disagg = self._disagg()
        assert disagg.has_water_loads()
        readings = {"sensor.wh1": 1.5, "sensor.wh2": 0.3}
        with patch(
            "backend.loads.service.get_ha_sensor_kw_reading",
            new=AsyncMock(side_effect=lambda key, path_key=None: PowerReading(readings[key], None)),
        ):
            await disagg.update_current_power()
        # wh2 is below its 0.5 kW idle threshold, so it counts as zero.
        assert disagg.get_total_water_power() == pytest.approx(1.5)

    @pytest.mark.asyncio
    async def test_unhealthy_heater_counts_zero_and_logs_transitions(self, caplog):
        caplog.set_level(logging.INFO, logger="loads")
        disagg = self._disagg()
        values = {"sensor.wh1": None, "sensor.wh2": 2.0}
        with patch(
            "backend.loads.service.get_ha_sensor_kw_reading",
            new=AsyncMock(
                side_effect=lambda key, path_key=None: (
                    None if values[key] is None else PowerReading(values[key], None)
                )
            ),
        ):
            await disagg.update_current_power()
            await disagg.update_current_power()
            assert disagg.get_total_water_power() == pytest.approx(2.0)
            assert caplog.text.count("wh1 power sensor unavailable") == 1
            values["sensor.wh1"] = 1.0
            await disagg.update_current_power()
        assert disagg.get_total_water_power() == pytest.approx(3.0)
        assert caplog.text.count("wh1 power sensor restored") == 1

    def test_no_heaters_registered(self):
        disagg = LoadDisaggregator(
            {
                "config_version": 2,
                "system": {},
                "battery": {"capacity_kwh": 10.0},
                "ev_chargers": [],
                "water_heaters": [],
                "input_sensors": {},
            }
        )
        assert not disagg.has_water_loads()
        assert disagg.get_total_water_power() == 0.0
