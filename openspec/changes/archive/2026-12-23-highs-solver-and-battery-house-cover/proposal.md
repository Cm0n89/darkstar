## Why

The planner is on PuLP 3.3.2 with CBC, regularly runs into its 90 s limit (178 of 624 archived prod runs, `docs/BACKLOG.md`), and trusts whatever the solver reports. The full battery discharge block while a water heater heats (`water-heater-battery-isolation`, 15dcd346) also forces the house load to the grid in those slots, although only the heater must stay off the battery.

## What Changes

- **BREAKING (dependencies)**: PuLP 3.3.2 + CBC/GLPK is replaced by PuLP 4.3.1 + HiGHS (`highspy` 1.16.1, plus `orloge`). No fallback solver.
- The solver stops at a 0.5% relative gap. A time-limited solve with a solution is used.
- A solver result that is impossible (objective below the proven bound, or broken energy balances) is rejected: the previous plan stays and a planner health alert is raised.
- While a heater heats, the battery may cover the house load but never the heater: planner caps discharge at house load; executor caps the inverter's discharge limit at measured house load, for planned and detected (unplanned) heating, re-evaluated every tick.
- The generic profile's self-consumption mode now writes the discharge limit, so it can cap and a limit left by idle is restored.
- Inverter profiles that cannot cap discharge, and any unknown or stale reading, keep today's full block.
- Heater on/off keeps 15-minute steps for the first 12 h of the plan, then whole wall-clock hours.
- Unchanged: the full discharge block during EV charging (it wins over the water cap), heater comfort rules, manual water boost.

## Capabilities

### New Capabilities
- `kepler-highs-solver`: solver engine, stop criteria and result acceptance.
- `water-heating-house-cover`: executor behaviour that lets the battery cover the house, never a heater.

### Modified Capabilities
- `per-device-water-scheduling`: planner cap instead of full block, hourly steps; the executor requirements move to `water-heating-house-cover`.
- `kepler-solver-threading`: HiGHS threads; GLPK/CBC selection removed.
- `planner`: solver failure codes no longer depend on PuLP 3 status names.

## Impact

- `planner/solver/kepler.py`, `planner/solver/types.py`.
- `executor/engine.py`, `controller.py`, `override.py`, `actions.py`, `profiles.py`, `profiles/deye.yaml`, `profiles/generic.yaml`, `profiles/schema.yaml`, `backend/loads/service.py`, `backend/loads/base.py`, `backend/core/ha_client.py`.
- The executor now reads `load_power` in its own unit: a sensor without a unit and without a `sensor_unit_overrides` entry is read as kW (as the recorder and status pages already do), not as W.
- `requirements.txt`, `darkstar-dev/Dockerfile`, `typings/pulp/`, `scripts/benchmark_solver.py`, `scripts/profile_solver_spacing.py`, tests.
- Text: `config.default.yaml` comment; `docs/` updates need approval.
