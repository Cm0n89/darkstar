"""A rejected solver result keeps the previous plan and raises the health alert."""

import dataclasses
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytz

from backend.health import HealthChecker
from backend.services.planner_service import PlannerService
from planner.pipeline import PlannerPipeline
from planner.solver import kepler as kepler_module

TZ = pytz.timezone("Europe/Stockholm")
NOW = TZ.localize(datetime(2026, 10, 19, 15, 0))
_REAL_SOLVE = kepler_module.solve_with_highs


@pytest.mark.asyncio
async def test_rejected_result_keeps_stored_schedule_and_alerts(tmp_path, monkeypatch):
    from tests.fault_injection.test_dst_transitions import make_inputs, planner_config

    monkeypatch.chdir(tmp_path)
    config = planner_config()
    config.update(learning={"enable": False, "sqlite_path": str(tmp_path / "x.db")})
    inputs = make_inputs(NOW.astimezone(pytz.UTC), hours=12)

    async def run_planner(**_kwargs):
        await PlannerPipeline(config).generate_schedule(
            inputs, mode="baseline", now_override=NOW, save_to_file=True, publish_state=False
        )
        return 0

    def below_bound(*args, **kwargs):
        stats = _REAL_SOLVE(*args, **kwargs)
        return dataclasses.replace(stats, best_bound=stats.objective + 100.0)

    service = PlannerService()
    service._archive_run = AsyncMock()
    service._notify_error = AsyncMock()
    service._notify_success = AsyncMock()
    service._clear_expired_vacation = AsyncMock()

    with (
        patch("bin.run_planner.main", run_planner),
        patch("planner.pipeline.load_last_anti_legionella", MagicMock(return_value=None)),
    ):
        first = await service.run_once()
        assert first.success
        stored = (tmp_path / "data" / "schedule.json").read_bytes()

        with patch("planner.solver.kepler.solve_with_highs", side_effect=below_bound):
            second = await service.run_once()

    assert not second.success
    assert second.error_code == "SOLVER_UNDEFINED"
    assert (tmp_path / "data" / "schedule.json").read_bytes() == stored

    with patch("backend.services.planner_service.planner_service", service):
        (issue,) = HealthChecker()._check_planner_run_state()
    assert issue.code == "SOLVER_UNDEFINED"
    assert issue.details["reason"] == "objective_below_bound"
