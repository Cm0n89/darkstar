"""Unit-aware, timestamped power readings behind the water heating discharge limit."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.ha_client import get_ha_sensor_kw_reading
from backend.loads.service import LoadDisaggregator
from executor.engine import ExecutorEngine
from executor.override import SystemState

REPORTED = "2026-12-01T18:00:00+00:00"
REPORTED_AT = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


def _state(value, unit=None):
    attributes = {"unit_of_measurement": unit} if unit else {}
    return {"state": value, "attributes": attributes, "last_reported": REPORTED}


@pytest.fixture
def engine():
    with (
        patch("executor.engine.load_executor_config"),
        patch("executor.engine.load_yaml", return_value={}),
        patch("executor.engine.ExecutionHistory"),
        patch("executor.engine.LoadDisaggregator", MagicMock()),
    ):
        return ExecutorEngine()


@pytest.mark.parametrize(("value", "unit", "kw"), [("2500", "W", 2.5), ("2.5", "kW", 2.5)])
def test_load_reading_uses_the_sensor_unit_and_time(engine, value, unit, kw):
    state = SystemState()
    engine._apply_load_reading(state, "sensor.load", _state(value, unit))
    assert state.current_load_kw == pytest.approx(kw)
    assert state.load_reading_kw == pytest.approx(kw)
    assert state.load_reading_at == REPORTED_AT


@pytest.mark.parametrize(
    "load_state", [None, _state("unavailable", "W"), _state("unknown", "W"), _state("abc", "W")]
)
def test_unusable_load_reading_is_none(engine, load_state):
    state = SystemState()
    engine._apply_load_reading(state, "sensor.load", load_state)
    assert state.load_reading_kw is None
    assert state.load_reading_at is None
    assert state.current_load_kw == 0.0


@pytest.mark.parametrize(
    ("state", "kw"),
    [(_state("3000", "W"), 3.0), (_state("3", "kW"), 3.0), (_state("unavailable", "W"), None)],
)
@pytest.mark.asyncio
async def test_sensor_reading_has_kw_and_time(state, kw):
    with patch("backend.core.ha_client.get_ha_entity_state", AsyncMock(return_value=state)):
        reading = await get_ha_sensor_kw_reading("sensor.x")
    if kw is None:
        assert reading is None
    else:
        assert reading is not None
        assert reading.kw == pytest.approx(kw)
        assert reading.updated_at == REPORTED_AT


@pytest.mark.asyncio
async def test_per_heater_readings():
    disagg = LoadDisaggregator(
        {
            "config_version": 2,
            "system": {},
            "battery": {"capacity_kwh": 10.0},
            "ev_chargers": [],
            "water_heaters": [
                {"id": "watts", "sensor": "sensor.watts", "power_kw": 3.0},
                {"id": "gone", "sensor": "sensor.gone", "power_kw": 3.0},
                {"id": "nosensor", "power_kw": 3.0},
            ],
            "input_sensors": {},
        }
    )
    states = {
        "sensor.watts": _state("2000", "W"),
        "sensor.gone": _state("unavailable", "W"),
    }
    with patch(
        "backend.core.ha_client.get_ha_entity_state",
        AsyncMock(side_effect=lambda entity_id: states[entity_id]),
    ):
        await disagg.update_current_power()

    readings = disagg.water_heater_readings()
    assert set(readings) == {"watts", "gone"}
    assert readings["watts"].power_kw == pytest.approx(2.0)
    assert readings["watts"].updated_at == REPORTED_AT
    assert readings["gone"].power_kw is None
    assert readings["gone"].updated_at is None
    assert disagg.water_heater_reading("nosensor") is None
