"""Tests for PlannerError raised by Kepler on solver failure, and result acceptance."""

import dataclasses
from datetime import datetime, timedelta
from unittest.mock import patch

import pulp
import pytest

from planner.errors import PlannerError, PlannerErrorCode
from planner.solver import kepler as kepler_module
from planner.solver.kepler import KeplerSolver
from planner.solver.types import KeplerConfig, KeplerInput, KeplerInputSlot

_REAL_SOLVE = kepler_module.solve_with_highs


def _make_slots(n: int = 4) -> list[KeplerInputSlot]:
    start = datetime(2025, 6, 1, 10, 0)
    return [
        KeplerInputSlot(
            start_time=start + timedelta(hours=i),
            end_time=start + timedelta(hours=i + 1),
            load_kwh=0.5,
            pv_kwh=0.0,
            import_price_sek_kwh=1.0,
            export_price_sek_kwh=0.5,
        )
        for i in range(n)
    ]


def _base_config() -> KeplerConfig:
    return KeplerConfig(
        capacity_kwh=10.0,
        max_charge_power_kw=5.0,
        max_discharge_power_kw=5.0,
        charge_efficiency=1.0,
        discharge_efficiency=1.0,
        min_soc_percent=10.0,
        max_soc_percent=90.0,
        wear_cost_sek_per_kwh=0.01,
    )


def _solve():
    input_data = KeplerInput(slots=_make_slots(2), initial_soc_kwh=5.0)
    return KeplerSolver().solve(input_data, _base_config())


def _with_stats(**changes):
    """Run the real solve, then report different statistics."""

    def fake(*args, **kwargs):
        return dataclasses.replace(_REAL_SOLVE(*args, **kwargs), **changes)

    return patch("planner.solver.kepler.solve_with_highs", side_effect=fake)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (pulp.LpSolveStatus.Infeasible, PlannerErrorCode.SOLVER_INFEASIBLE),
        (pulp.LpSolveStatus.Undefined, PlannerErrorCode.SOLVER_UNDEFINED),
        (pulp.LpSolveStatus.NotSolved, PlannerErrorCode.SOLVER_UNDEFINED),
        (pulp.LpSolveStatus.TimeLimit, PlannerErrorCode.SOLVER_TIMEOUT),
    ],
)
def test_result_without_solution_raises(status, code):
    stats = pulp.LpSolveStats(status=status, has_solution=False)
    with (
        patch("planner.solver.kepler.solve_with_highs", return_value=stats),
        pytest.raises(PlannerError) as exc,
    ):
        _solve()
    assert exc.value.code == code
    assert exc.value.details["solver_status"] == status.name


def test_time_limit_with_solution_publishes_plan():
    with _with_stats(status=pulp.LpSolveStatus.TimeLimit):
        result = _solve()
    assert result.is_optimal
    assert result.time_limit_hit is True
    assert result.status_msg == "TimeLimit"
    assert len(result.slots) == 2


def test_real_infeasible_model_is_reported():
    config = _base_config()
    input_data = KeplerInput(slots=_make_slots(2), initial_soc_kwh=5.0)
    real_problem = pulp.LpProblem

    def infeasible_problem(*args, **kwargs):
        prob = real_problem(*args, **kwargs)
        x = prob.add_variable("never", lowBound=0.0, upBound=1.0)
        prob += x >= 2.0
        return prob

    with (
        patch("planner.solver.kepler.pulp.LpProblem", side_effect=infeasible_problem),
        pytest.raises(PlannerError) as exc,
    ):
        KeplerSolver().solve(input_data, config)
    assert exc.value.code == PlannerErrorCode.SOLVER_INFEASIBLE


def test_unusable_solver_raises_without_fallback():
    with (
        patch.object(pulp.HiGHS, "available", return_value=False),
        patch.object(pulp.HiGHS, "actualSolve", side_effect=pulp.PulpSolverError("no highspy")),
        pytest.raises(PlannerError) as exc,
    ):
        _solve()
    assert exc.value.code == PlannerErrorCode.SOLVER_UNDEFINED
    assert "no highspy" in exc.value.details["reason"]


def test_invalid_schedule_diagnostics():
    """INVALID_SCHEDULE error carries all four required diagnostic keys."""
    err = PlannerError(
        code=PlannerErrorCode.INVALID_SCHEDULE,
        details={
            "solver_status": "Optimal",
            "initial_soc_kwh": 5.0,
            "max_soc_kwh": 9.0,
            "capacity_kwh": 10.0,
        },
    )
    assert err.code == PlannerErrorCode.INVALID_SCHEDULE
    assert "solver_status" in err.details
    assert "initial_soc_kwh" in err.details
    assert "max_soc_kwh" in err.details
    assert "capacity_kwh" in err.details


class TestResultCheck:
    """An impossible solution is rejected (design D2)."""

    def test_valid_solve_passes(self):
        assert _solve().is_optimal

    def test_objective_below_bound_is_rejected(self):
        def fake(*args, **kwargs):
            stats = _REAL_SOLVE(*args, **kwargs)
            return dataclasses.replace(stats, best_bound=stats.objective + 1.0)

        with (
            patch("planner.solver.kepler.solve_with_highs", side_effect=fake),
            pytest.raises(PlannerError) as exc,
        ):
            _solve()
        assert exc.value.code == PlannerErrorCode.SOLVER_UNDEFINED
        assert exc.value.details["reason"] == "objective_below_bound"

    def test_objective_within_tolerance_of_bound_passes(self):
        def fake(*args, **kwargs):
            stats = _REAL_SOLVE(*args, **kwargs)
            return dataclasses.replace(stats, best_bound=stats.objective + 0.01)

        with patch("planner.solver.kepler.solve_with_highs", side_effect=fake):
            assert _solve().is_optimal

    @pytest.mark.parametrize(
        ("prefix", "reason"), [("import_kwh", "energy_balance"), ("soc_kwh", "soc_step")]
    )
    def test_broken_balance_is_rejected(self, prefix, reason):
        def fake(prob, *args, **kwargs):
            stats = _REAL_SOLVE(prob, *args, **kwargs)
            variable = next(v for v in prob.variables() if v.name == f"{prefix}_1")
            variable.varValue += 0.01
            return stats

        with (
            patch("planner.solver.kepler.solve_with_highs", side_effect=fake),
            pytest.raises(PlannerError) as exc,
        ):
            _solve()
        assert exc.value.code == PlannerErrorCode.SOLVER_UNDEFINED
        assert exc.value.details["reason"] == reason
        assert exc.value.details["residual_kwh"] == pytest.approx(0.01)
