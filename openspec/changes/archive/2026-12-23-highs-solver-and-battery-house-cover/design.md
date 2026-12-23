## Context

See proposal.md. Verified in code on `b1b4e187` (main):

- `planner/solver/kepler.py:1308-1320`: GLPK is tried first, CBC is the fallback. `darkstar-dev/Dockerfile:21` installs `glpk-utils`, so that image solves with GLPK today.
- `kepler.py:1323-1375`: a plan is only built for status `Optimal`.
- `kepler.py:144-171` `add_water_source_isolation`: discharge zero per heating binary; the `water + ev <= import + pv` row is only added when `water_plus_ev_kwh` is not None, i.e. when a plugged or assumed-plugged charger exists (`kepler.py:763`).
- `executor/engine.py:2103-2126`: planned or detected heating sets `discharge_kw=0` and `discharge_blocked_by_water`; `controller.py:251-327` turns that into idle.
- `controller.py:505-513`: the discharge limit is always the configured maximum. Self-consumption writes `{{max_discharge}}` (`profiles/deye.yaml:149-150`, `profiles/sungrow.yaml`), so the limit can be lowered by changing `ControllerDecision.max_discharge`.
- `engine.py:3264-3268` reads `load_power` as a bare state divided by 1000: no unit handling, no timestamp.
- `backend/recorder.py:298-301` treats `load_power` as including heaters and EVs.
- `backend/loads/service.py:64-103`: heaters without `sensor` are not registered; a failed read sets `is_healthy=False` and 0 kW (`service.py:233-247`).
- Executor interval: shipped config 60 s (`config.default.yaml:421`), code fallback 300 s (`executor/config.py:430`).

## Goals / Non-Goals

**Goals:** HiGHS with a result check; battery covers house but never heater; faster solves through hourly far steps; a cap that the EV can use later.

**Non-Goals:** partial cover during EV charging (backlog), per-device battery setting, event-driven ticks, changing manual boost, EV constraint changes, any new user-facing setting.

## Decisions

### D1: PuLP 4.3.1 + HiGHS, no fallback
`pulp.HiGHS(msg=False, timeLimit=..., threads=..., gapRel=0.005)`. Pins: `pulp==4.3.1`, `highspy==1.16.1`, `orloge==1.0.0`; `orloge` pulls `cpsat-logutils` 1.0.0 (pure Python, MIT, needs pydantic which is present), pinned too. `highspy` needs numpy (present). All MIT; HiGHS ships its own third-party notices in the wheel. The repo has no third-party notice file, so only `LICENSE` exists and nothing to update. Wheels on PyPI checked 2026-12-22: cp312 manylinux and musllinux for amd64 and aarch64 (pulp, highspy), `py3-none-any` (orloge, cpsat-logutils). All three Dockerfiles install from `requirements.txt`; only `glpk-utils`/`libglpk-dev` are removed from the dev one. No cbcbox fallback: it returned broken plans in 12 of 40 replays.

Port as in `~/.cache/pulp-replay/kepler_port.diff` (made against an older `kepler.py`; re-apply by hand): `prob.add_variable(_dicts)`, `stats = prob.solve(...)`, `prob.constraints()`, `LpSolveStatus`. The plan is built when `stats.has_solution` (never from the status name; HiGHS writes variable values even without a solution). `time_limit_hit` = status `TimeLimit` or the existing duration check. `typings/pulp/` stubs are removed, since pulp 4 ships `py.typed`; variables are created through `add_variable` bound once, because pyright gives up on the builder when the factory is read from the `prob` that `+=` rebinds. PuLP 4 compares two variables by identity, so the hourly tie is written as `a - b == 0`.

`KeplerConfig.solver_gap_rel` defaults to 0.005 and is not read from config; equivalence tests set 0. The hindsight benchmark (`backend/battery_benchmark.py:378`) sets 0 and stays exact (user decision 2026-12-23).

A local check (2 threads, one 1.6 s model) showed `highspy` releases the GIL (main thread kept ticking, max gap 0.05 s). A changed thread count is NOT accepted by itself: HiGHS keeps one pool per calling thread, fixed at its first solve, and later solves with another count end `NotSolved`. `solve_with_highs` therefore calls `highspy.Highs.resetGlobalScheduler(True)` before every solve (checked: concurrent solves in four threads with mixed counts, no failures, no measurable overhead).

### D2: Result check
After a solve with a solution, before extracting slots:
1. `best_bound` present and `objective < best_bound - max(0.05, 1e-4*|objective|)` → reject.
2. Recompute from variable values, per slot: energy balance and SoC step, residual above 1e-3 kWh → reject. The balance uses the same terms as the constraint.
Rejection raises `PlannerError(SOLVER_UNDEFINED, details={reason, ...})`. The solve (`planner/pipeline.py:2240`) runs before any schedule save (`pipeline.py:2400`), so the old plan stays; `backend/health.py:300-341` already shows the code; the benchmark already catches `PlannerError`. Alternative: a new error code, rejected (user asked for the existing kind).

### D3: Planner form
Keep `water + ev <= grid_import + pv` and make it unconditional. In forced-on slots add `load_shedding[t]` to the right side, otherwise a forced heater above the import limit makes the model infeasible (today the shed slack covers it when no EV exists).

Replace the zero-discharge rows with the house limit. With `M = max_discharge_kw*h` and `L = min(load_kwh, M)`, per heater: `discharge <= M - (M-L)*heat` and the same for `boost`; no rows when `L == M`. `M-L` is the tightest coefficient, no new binaries. This also bounds export: `export <= pv + import - water`. It is needed: without it a heating slot could plan battery export, which physically feeds the heater first. The EV block (`kepler.py:744-754`) is untouched and wins. Benchmark mode has no heaters. Phase rows are unchanged. `load_kwh` is the planner's (safety-margin inflated) house forecast; the executor uses the measured value.

Outputs: `water_from_battery_kwh` is hard-coded 0.0 (`planner/solver/adapter.py:899-901`), which stays true; `planner/output/soc_target.py:227` therefore keeps its current branches.

### D4: Hourly heater steps
Slots starting at or after `slots[0].start_time + 12 h` are grouped by (local date, hour, UTC offset, quota bucket, blocked, forced, ready). Within a group `heat[d][t] == heat[d][t-1]` and the flow graph's start arcs into `t` get upper bound 0 (the replayed `far60` form). Feasibility: every group can be all off, forced slots are contiguous from slot 0 and groups split at every forced/blocked change, and the daily minimum and ready-by are soft. Spacing, block cap, start penalty and gap rule act on `heat` as before. DST: spring-forward hour does not exist; the repeated autumn hour has two offsets. The first group after the mark may be 1-3 slots, as may the last. Boost stays per slot: it is only free in excess-PV slots, and tying it would forbid boost in a whole hour for one non-excess slot. Alternative rejected: not splitting groups (loses up to 45 min of vacation preheat or a return to full-hour infeasibility with forced slots).

### D5: Which profiles can cap
A profile can cap when its `self_consumption` mode has an action writing `{{max_discharge}}` to `max_discharge_current`/`max_discharge_power` and that entity resolves. Derived from the profile, no flag.

| Profile | Cap | Evidence |
|---|---|---|
| deye (A) | yes, floor 15 A | `profiles/deye.yaml:149-150` |
| sungrow (W) | yes | `profiles/sungrow.yaml` self_consumption `max_discharge_power` |
| fronius (W) | not yet, full block | the integration has a "Discharge Limit" mode (`profiles/fronius.yaml` note 9) but the profile does not use it; the limit entity is unconfirmed, see backlog |
| generic (A) | yes, after this change | add `max_discharge_current: "{{max_discharge}}"` to self_consumption in `profiles/generic.yaml` (entity already required). Before this change idle wrote 0 and only export mode raised it again; no other code did, so self_consumption stayed blocked after an idle (user decision 2026-12-23) |

Deye idle writes 15 A (`profiles/deye.yaml:159-160`, grid-code reason), so it is not a zero block: up to about 720 W at 48 V may still discharge. New profile behaviour key `min_discharge_a: 15` (parser and `schema.yaml`): a cap below it becomes a full block, and a water full block on such a profile also writes `soc_target = max(slot.soc_target, round(live_soc))`, latched for the block and only ratcheting up (so the floor is never below the live SoC and never follows it down), because `soc_target` is Deye's discharge floor. The EV block is left as it is.

### D6: Executor cap
Order per tick: EV isolation (unchanged, wins) → if heating active and `_has_battery`: full-block conditions from the spec → else cap.

- `house_kw = load - water - ev` (normalized readings); cap = `max(0, min(house_now, house_prev))`, `house_prev` kept every tick and dropped when older than 2 intervals. The minimum covers both lag directions for one tick.
- Unit: A = `W / nominal_voltage_v`, floor to `round_step_a`; W floor to `round_step_w`; never above the configured maximum.
- Freshness: `reading_timestamp` (`backend/core/ha_timestamps.py`) age at most `max(180 s, 3 x interval)` for load, and for a planned heater. Detection of unplanned heating uses the last value regardless of age, since a quiet 0 W plug must not block all day.
- `SlotPlan.discharge_cap_w: float | None` beside the existing flags; `discharge_blocked_by_water` now means full block. A later EV change only has to stop setting the EV block: `ev` is already subtracted.
- Controller: with a cap set, `export` becomes `self_consumption`; `self_consumption` sets `max_discharge` and `discharge_value` to the cap; hold, floor, grid charge and min-SoC guard branches are unchanged. A PV-charge slot with zero planned discharge runs capped self-consumption, as it runs self-consumption without heating.
- Dispatcher: on a capped tick the limit action runs first; failure, unavailable entity, clamping above the cap, or a read-back still above the cap switches the tick to idle.
- Damping: down immediately, up only past `write_threshold_a/w` and 300 s after the last write (register wear). No extra state: the dispatcher compares with the entity's current value and its own last write time. A rise after an idle that wrote a low limit is therefore also delayed up to 5 minutes (the battery covers less, never more).
- Restore: self-consumption and export write the normal maximum again; charge and idle do not discharge above their own values.
- Balancer: `_apply_battery_cap` (`engine.py:4188`) only touches charge mode, so no interaction. A shed heater reads 0 and the next tick's cap is the house load.
- Records: `commanded_discharge_current_a` (`engine.py:3539`) carries the cap; reason text names it.

Alternative rejected: keeping the full block in planned slots and capping only unplanned ones (user decision: same rule for both).

### D7: Manual boost and overrides unchanged
Override paths run `idle` or `charge` (`controller.py:146-233`), so they never discharge above idle. Manual water boost keeps that.

## Evidence

Scripts in `~/.cache/pulp-replay/`, 2 threads, heavily loaded machine, gap rule off. Heater is the hard part: two slow runs solve in 1.0 s without it vs 30-38 s (CBC). HiGHS, gap 0.5%, "cover" variant: 15-min 12.0 / 23.2 / 25.0 (limit) s; hourly after 12 h 8.4 / 3.3 / 7.4 s, objective +0.5 to +0.9%, one more heating slot. Cover vs block: 540 vs 592 (27 Nov, 28 vs 22 heating slots), 357/420/478 vs 360/421/478.

**Caveats on the numbers above:** the "cover" variant (`replay_ov8.py` `_iso`) lacked the house limit and only kept the source row when an EV existed, so in 20261204T034717Z and 20261205T021037Z the heater could use the battery.

**Re-measured 2026-12-22 with the D3 planner rules** (`replay_ov9.py`, variant `strict`; source row always present, discharge at most house load while heating; HiGHS, 2 threads, gap 0.5%):

| Run | 15-min throughout | Hourly after 12 h | Hourly, gap rule 6 h |
|---|---|---|---|
| 20261127T230014Z | 11.0 s, 540.28 | 6.2 s, 542.85 | 20.7 s |
| 20261204T034717Z | 20 s (limit), 356.91 | 3.3 s, 360.01 | 5.2 s |
| 20261205T072738Z | 20 s (limit), 420.28 | 7.3 s, 423.62 | 7.2 s |
| 20261130T032929Z | - | - | 8.8 s |
| 20261203T232009Z | - | - | 12.0 s |
| 20261207T055745Z | - | - | 5.5 s |

Still not measured: group splitting (D4), 4 threads, the other 34 runs. The replay in tasks.md decides.

**Replay on the finished code (2026-12-23).** 40 prod runs, 4 threads, baseline = committed code (CBC) against this change. Scripts `~/.cache/pulp-replay/stat_final.py`, `alt/near.py`, `final/analyze.py`. The machine was loaded (load average 4.5-19), so solve times are comparable only roughly.

| | Gap rule off, old | Gap rule off, new | 6 h, old | 6 h, new |
|---|---|---|---|---|
| lost / broken plans | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| time-limit hits | 0 | 0 | 18 | 0 |
| solve s, median / p90 / max | 21.0 / 37.0 / 61.1 | 6.3 / 19.6 / 43.6 | 84.3 / 95.2 / 97.2 | 7.2 / 12.1 / 21.1 |
| cost with penalties (sum of objectives, SEK) | 15976 | 15025 | 33749 | 15548 |
| cost without penalties (sum, SEK) | 14449 | 14578 | 14181 | 14875 |
| planned hot water, kWh | 512 | 600 | 235 (22 runs) | 299 (22 runs) |
| peak memory, process + child, MB | 392 | 392 | 587 | 397 |

The 6 h water totals cover only the 22 runs whose old solve did not hit its limit. The new plans cost more without penalties and heat more water.

Planned hot water is lower than with the old rule in 3 runs with the gap rule off (-17%, -18%, -29%; old solves optimal) and 1 at 6 h (16.5 against 18.75 kWh; old solve at its limit). In the three gap-off runs all of the shortfall is later than 12 h ahead. The cause is D4: with 15-minute steps throughout, the same code plans the old amount in two of them (the third also needs gap 0). Accepted by the user (task 5.1c).

**Other homes (task 5.1b).** 41 solves rebuilt from saved diagnostics bundles of users A-E, same baseline. Original: config (migrated on a copy), prices, learned battery values, and SoC where logged (else 50%). Rebuilt: PV and load forecasts and water heated that day. Assumed: EV unplugged, no vacation or alarm. Users A, B and D also have a hypothetical variant with the configured heater switched on; user C one with a 20 h gap rule.

| User | Solves | Time-limit hits old / new | Median solve s old / new | Peak memory MB old / new |
|---|---|---|---|---|
| A | 10 | 2 / 0 | 6 / 4 | 494 / 355 |
| B | 10 | 9 / 5 | 61 / 60 | 543 / 511 |
| C | 10 | 0 / 0 | 8 / 11 | 284 / 354 |
| D | 6 | 5 / 5 | 61 / 61 | 451 / 636 |
| E | 5 | 1 / 1 | 22 / 10 | 294 / 809 |

No lost or broken plans and no run with less hot water. Users B and D still hit the limit often (backlog: slow solves for other homes). Memory can be higher than before (user E, a 600 s limit: 809 MB).

## Risks / Trade-offs

- [Load drops between ticks: the inverter may give the freed cap to the heater] → bounded by one interval; 300 s installs are worse than 60 s.
- [Cap in A uses `nominal_voltage_v`; real battery voltage is higher, so watts can exceed the house load by the voltage ratio] → step rounding down offsets part of it.
- [Heating starts just after a tick with no cap: unplanned heating runs from the battery until the next tick] → same as today.
- [A heater without sensor heating unplanned is invisible] → same as today.
- [Executor stopped or HA lost while capped leaves a low limit] → next self-consumption tick restores it.
- [0.5% of an objective with large penalty terms can be many SEK] → replay reports penalty-free cost too.
- [HiGHS runs in-process: a native crash or memory spike hits the server] → replay records peak memory.
- [Heater that cannot fit the fuse in one slot of an hour blocks the whole hour] → accepted.

## Migration Plan

One release. Dependencies change in `requirements.txt`; images rebuild. No config or database migration. Rollback: revert the commit and rebuild.

## Open Questions

None. Confirmed by the user 2026-12-23: D5 Deye floor handling (full block below 15 A, SoC hold) and an exact benchmark.
