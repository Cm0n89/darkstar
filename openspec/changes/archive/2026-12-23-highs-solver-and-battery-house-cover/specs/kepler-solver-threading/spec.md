# Spec Delta

## MODIFIED Requirements

### Requirement: Automatic solver thread count
The Kepler solve SHALL use multiple threads by default, equal to the number of CPU cores actually available to the process, with a minimum of 1.

#### Scenario: Auto with CPU affinity
- **WHEN** `kepler.solver_threads` is absent or 0 and the process is restricted to 4 cores
- **THEN** the solver is run with 4 threads

#### Scenario: Container CPU quota
- **WHEN** auto mode is active and a cgroup CPU quota allows fewer cores than the affinity set
- **THEN** the thread count is the quota rounded up, but at least 1

#### Scenario: Detection unavailable
- **WHEN** affinity and quota cannot be determined
- **THEN** the total CPU count is used, or 1 if that is unknown

### Requirement: Configurable thread override
The system SHALL accept an optional `kepler.solver_threads` setting; 0 or absent means auto, and integers 1-64 set the thread count explicitly.

#### Scenario: Explicit override
- **WHEN** `kepler.solver_threads` is 2
- **THEN** the solver is run with 2 threads regardless of available cores

#### Scenario: Invalid value at runtime
- **WHEN** the value is non-numeric, negative or above 64
- **THEN** a warning is logged and auto mode is used

#### Scenario: Invalid value via API
- **WHEN** a config save contains `kepler.solver_threads` outside 0-64 or non-integer
- **THEN** the save is rejected with a validation message naming the key

### Requirement: Thread count is logged
The system SHALL log the thread count used for each solve.

#### Scenario: Solve logged
- **WHEN** a solve starts
- **THEN** the log includes the thread count

## REMOVED Requirements

### Requirement: GLPK and time-limit detection unchanged
**Reason**: GLPK and CBC are replaced by HiGHS (`kepler-highs-solver`).
**Migration**: None; `solver_threads` and `solver_time_limit_s` keep their meaning.
