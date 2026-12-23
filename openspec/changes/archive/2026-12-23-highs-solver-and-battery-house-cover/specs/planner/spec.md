# Spec Delta

## MODIFIED Requirements

### Requirement: Meaningful Planner Error Notifications
The planner error handler SHALL emit structured error records carrying a `PlannerErrorCode`, a human-readable message, a fix hint, and a diagnostic payload for every failure.

#### Scenario: Generic ValueError is replaced by typed error
- **WHEN** the planner would previously have raised `ValueError("Planner generated invalid schedule (safety guard)")`
- **THEN** it raises `PlannerError` with code `INVALID_SCHEDULE`
- **AND** the diagnostics include solver status, `initial_soc_kwh`, `max_soc_kwh`, and `capacity_kwh`

#### Scenario: Infeasible solver status maps to SOLVER_INFEASIBLE
- **WHEN** the solver reports the model infeasible
- **THEN** the emitted error has code `SOLVER_INFEASIBLE`
- **AND** the diagnostics include the solver status string

#### Scenario: Undefined solver status maps to SOLVER_UNDEFINED
- **WHEN** the solver returns an inconclusive result without a solution
- **THEN** the emitted error has code `SOLVER_UNDEFINED`
- **AND** the diagnostics include the solver status string

#### Scenario: WebSocket payload carries structured fields
- **WHEN** the backend emits a `planner_error` event
- **THEN** the payload includes `error` (string, legacy), `code` (string), and `details` (object) fields

#### Scenario: Invalid schedule reported as typed error
- **WHEN** the planner generates an invalid schedule (safety guard)
- **THEN** the previous generic `ValueError("Planner generated invalid schedule (safety guard)")` SHALL be replaced by a typed `PlannerError` with code `INVALID_SCHEDULE`
- **AND** its diagnostics SHALL include the solver status, the last observed `initial_soc_kwh`, `max_soc_kwh`, and `capacity_kwh`

#### Scenario: Solver failures mapped to error codes
- **WHEN** a solver-level failure occurs
- **THEN** it SHALL be mapped to `SOLVER_INFEASIBLE` (the solver reports infeasible), `SOLVER_UNDEFINED` (inconclusive, or the result check rejects it), or `SOLVER_TIMEOUT` (the time limit is reached without a solution)
- **AND** the solver status string SHALL be included in the diagnostics payload for each

#### Scenario: WebSocket planner_error payload
- **WHEN** a `planner_error` event is sent over the WebSocket
- **THEN** the payload SHALL include the `code` and `details` fields
- **AND** the existing `error` string field SHALL continue to be populated for backwards compatibility
