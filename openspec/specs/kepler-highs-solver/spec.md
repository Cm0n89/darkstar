# kepler-highs-solver Specification

## Purpose

Defines which MILP solver Kepler uses, when it stops, and which solver results may become a plan.

## Requirements

### Requirement: Kepler solves with HiGHS only
The planner SHALL solve every Kepler model with HiGHS. It SHALL NOT fall back to another solver.

#### Scenario: Solver not usable
- **WHEN** HiGHS cannot be loaded or run
- **THEN** the run fails with a planner error and no plan is published

### Requirement: Solver stops at a 0.5 percent relative gap
The solve SHALL stop when the relative gap between the best solution and the best bound is at most 0.5%, or at the configured time limit. Hindsight benchmark solves SHALL use a zero gap.

#### Scenario: Gap reached
- **WHEN** the gap reaches 0.5% before the time limit
- **THEN** the solve ends and the solution is used

#### Scenario: Benchmark solve
- **WHEN** the hindsight battery benchmark is solved
- **THEN** the relative gap is 0

### Requirement: Time-limited solutions are used
A solve that hits the time limit and has a solution SHALL produce a plan, flagged `time_limit_hit`. A solve without a solution SHALL NOT produce a plan.

#### Scenario: Limit with a solution
- **WHEN** the time limit is hit and a solution exists
- **THEN** the plan is published with `time_limit_hit` true

#### Scenario: Limit without a solution
- **WHEN** the time limit is hit with no solution
- **THEN** the run fails with `SOLVER_TIMEOUT`

### Requirement: Impossible solver results are rejected
A solution SHALL be rejected when its objective is below the solver's best bound by more than a tolerance, or when a slot energy balance or battery SoC step recomputed from the solution does not hold within a tolerance.

#### Scenario: Objective below bound
- **WHEN** the reported solution costs less than the proven best bound beyond the tolerance
- **THEN** the solution is rejected

#### Scenario: Broken balance
- **WHEN** supply and demand of any slot differ beyond the tolerance
- **THEN** the solution is rejected

### Requirement: A rejected result keeps the previous plan
On rejection the planner SHALL NOT overwrite the stored schedule and SHALL report a `SOLVER_UNDEFINED` planner error with the failed check in its details, visible as the existing planner health alert.

#### Scenario: Rejection
- **WHEN** a result is rejected
- **THEN** the previous plan stays in effect
- **AND** the planner health alert names the planner error
