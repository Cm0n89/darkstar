# Darkstar Energy Manager: Backlog

This document contains ideas, improvements, and tasks that are not yet scheduled for implementation.

---

## 🤖 AI Instructions (Read First)

1.  **Naming:** Use generic names (e.g., `Settings Cleanup`, `Chart Improvements`) until the item is promoted.

2.  **Sections:**
    - **📥 Inbox** — New bugs/requests added by the user, unsorted. AI sorts items into the sections below when processing them.
    - **🐛 Fixes** — Broken or incorrect behavior in existing functionality.
    - **🔧 Improvements** — Existing functionality made better, faster, more honest, or more maintainable (incl. tech debt, tooling, tests).
    - **✨ New Features** — Net-new capability, including UI additions.
    - **💡 Future Ideas / Deferred** — Brainstorming, or explicitly considered-and-deferred items with revisit triggers.

3.  **Workflow rules:**
    - When an item is processed into an OpenSpec change, DELETE it from this file immediately at change-creation time (the change tracks it from then on).
    - Investigations happen BEFORE a change is created — changes contain only atomic, clear, pre-decided implementation tasks, never "investigate X" tasks.
    - Items tagged **(needs production data)** cannot be implemented cold — they require a data-review session with the user first.
    - Change verification MUST visually check every page whose SHARED code was touched (e.g. `lib/api.ts`, chart helpers), not just the pages the change is "about" — other users run different configs than the maintainer.

4.  **Format:** Use the template below for new items.

### Backlog Item Template

```
#### [Category] Item Title

**Goal:** What we want to achieve.

**Notes:** Context, constraints, or design considerations.
```

---

## 📥 Inbox (User Added / Unsorted)

<!-- Add new bugs/requests here. AI sorts them into a section (or wipes them into an OpenSpec change) when processing. -->

---

## 🐛 Fixes

#### [Tests] Price Outlook and Forecast Tests Fail Around Midnight

**Goal:** The test suite passes at any time of day.

**Notes:** Found 2026-12-13 at 23:18 UTC when the pre-push hook failed. 5 tests fail while the UTC date and the Stockholm date differ (23:00–00:00 UTC in winter, 22:00–00:00 in summer): `tests/backend/test_price_outlook.py` (`test_d1_through_d7_range`, `test_daily_aggregation`; days_ahead came out 0–6 instead of 1–7) and `tests/ml/test_price_forecast.py` (`test_d1_fallback_filters_null_predictions`, `test_d1_fallback_dedup`, `test_d1_fallback_keeps_future_slots`; fallback returns None). The tests seed data with naive `datetime.now()` (container is UTC, e.g. `test_price_outlook.py` ~97), while the code counts days in local Swedish time. The same push passed at 00:03 UTC. Fix the tests to use the same timezone as the code, or freeze time. Not checked yet whether the production code itself has a UTC/local mismatch.

---

## 🔧 Improvements

#### [Planner] Investigate Slow Solves for Other Homes

**Goal:** Find out why some homes still hit the solver time limit with HiGHS, and fix it.

**Notes:** Raised 2026-12-23. Plans rebuilt from saved diagnostics bundles (5 homes, 41 solves) with `highs-solver-and-battery-house-cover`: no broken plans, but 11 hit the time limit (17 with the old CBC solver). Worst: a Fronius home with a 10 kWh battery (5 of 10) and a Sungrow home with a 16 kWh battery and no EV (5 of 6). The cause is not known. It is not only the water heater: some of the slow plans have no water heating. Tried 2026-12-23 and dropped: also stopping within 1 SEK of the best possible plan. In 38 replayed plans it fixed 1 of 12 time limit hits, only sped up some plans that already finished, and made small decisions sloppier (4 planner tests failed, e.g. one EV charge split into two). It also uses the home's own currency, so 1 EUR would be about ten times looser. The Fronius home stops 1-2 SEK from the best possible plan at the limit. The Sungrow home has larger gaps (6-14 SEK) and needs its own look. Method: switch off one model part at a time and compare solve times. Data: `~/.cache/pulp-replay/bundles/`. Inputs were rebuilt, not original. Not tested: slower computers such as a Raspberry Pi, and spring or summer plans. All 40 replayed prod runs are from 2026-11-25 to 2026-12-09, when plan totals are high (220-543 SEK). Near-zero totals make the 0.5% stop much stricter, so repeat the replay with archived plans from spring.

#### [Planner/Executor] House Load on Battery While the EV Charges

**Goal:** In expensive slots where the EV must charge, let the battery cover the house base load (never the EV), cutting cost and freeing grid room for the EV.

**Notes:** Raised 2026-12-08. Today any live-plugged charger that charges blocks battery discharge completely, for the house too (`kepler.py` ~713-719, "source isolation" in `per-device-ev-scheduling`), because the inverter cannot tell EV from house and any discharge would partly feed the EV. Needs: the planner to allow discharge up to the house load (excluding EV) in EV slots, keeping EV energy ≤ grid import + PV; the executor to cap discharge at measured house load minus measured EV power, re-checked every tick, falling back to the full block when EV power is unknown or stale. Separate from `fuse-protection-points`. The water heater version (planner rule and executor discharge cap) is built in OpenSpec change `highs-solver-and-battery-house-cover`; reuse its cap here.

#### [Executor] Fronius: Battery Covers House While Water Heats

**Goal:** On Fronius, let the battery cover the house (never the heater) while water heats, as on Deye, Sungrow and generic.

**Notes:** Raised 2026-12-23. Until then Fronius keeps the full discharge block. The integration (callifo/fronius_modbus) lists a "Discharge Limit" storage mode (`profiles/fronius.yaml`, note 9), but the profile only uses Auto, Block Discharging, Charge from Grid and Discharge to Grid. Ask Fronius users on Discord: the exact name and unit of the discharge limit entity, whether the mode still lets PV charge the battery and cover the house, whether the value resets to 0 on mode change (note 3), and the smallest step. Needs a real-hardware test. Depends on `highs-solver-and-battery-house-cover`.

#### [Executor] Deye: Stop Battery Power Reaching the Heater During Manual Actions

**Goal:** Investigate whether manual boost, force heat and force stop on Deye can stop the battery from feeding the water heater, and fix it if so.

**Notes:** Raised 2026-12-23. These actions run idle mode, which on Deye still allows 15 A of discharge (up to about 700 W), and they skip the live-SoC hold that planned and unplanned heating use (`water_hold_soc`, `executor/controller.py`). Force heat also writes SoC target 10, so nothing stops that trickle. Check first: whether the override paths can reuse the live-SoC hold (or the house-load cap), and what force stop should do when no water is heating. `highs-solver-and-battery-house-cover` left this unchanged on purpose (design D7).

#### [Planner/Executor] Setting to Allow Battery Power for EV and Water Heater

**Goal:** Let users choose, per EV charger and per water heater, whether the battery may power that device. Default stays blocked.

**Notes:** Raised 2026-12-13. Today both blocks are always on with no setting: the EV block turns on whenever a charger is plugged in (`kepler.py` ~389, `ev_block_discharge`), and the water heater block came with `water-heater-battery-isolation` (commit 15dcd346, archived 2026-12-13). The toggle must switch off the planner rules (grid + PV only, discharge block) and executor source isolation for that device. As a new user-facing setting it must also cover the onboarding wizard, health checks, unit detection and notification texts. Consider together with "House Load on Battery While the EV Charges": partial cover may make the toggle mostly unnecessary.

#### [Planner] Cancel Superseded Goal Replans

**Goal:** When an EV goal changes while a goal-triggered planner run is in progress, stop that run and plan only with the newest goal.

**Notes:** Raised 2026-12-11 with the dashboard EV card (drag the target bar, then drag again while it re-plans). Today nothing piles up: the card saves only on release, `request_goal_replan` waits 2 s (`GOAL_CHANGE_DEBOUNCE_S`) and later changes join that run, and requests during a run merge into one follow-up run (`planner_service` run coalescing). But the running solve is never cancelled: it finishes (up to the 90 s time limit), publishes a plan for the old goal, and the follow-up replaces it seconds later. Needs: a way to abort the solver mid-run (it runs outside the event loop) and discard its result instead of publishing it, then start the follow-up at once. Only for goal-change runs, not scheduled ones.

---

## ✨ New Features

#### [UI] User-Arranged Dashboard

**Goal:** Let users choose which cards the dashboard shows and where, so optional features (load balancer, EV, water) get their own card only for users who have them.

**Notes:** Raised 2026-10-05 during the Battery & Strategy card redesign. Idea: an edit mode on a grid where cards can be added, moved, resized and grouped into one cell as tabs (like `PowerFlowTabs`), with the layout saved per user. Likely needs a grid library such as `react-grid-layout` (new dependency, ask first). Main cost is not the grid but making every card work at any size, which also makes each later card change more expensive. A cheaper first step: a show/hide toggle for optional cards on the current fixed grid.

#### [EV] Solar-Only Charge Goal

**Goal:** Let a charge goal say "only from surplus solar", so the planner never meets it with grid energy.

**Notes:** Raised 2026-12-11 with the dashboard EV card goal menu (its Surplus PV row only shows the global setting and links to Settings). Today surplus PV for an EV is a global executor setting (`executor.excess_pv.priority[]`, current-type chargers only) that adds to price-based goal charging; the goal itself always allows grid charging to meet the deadline. Needs: a new goal field (schedule body, `ev_multi_day_state.json`, Home Assistant sync), the planner skipping grid-based goal charging for that goal, and a decision on how status and shortfall report a goal the sun cannot meet (not "behind" in the usual sense). Binary chargers cannot follow surplus, so decide whether they can use it at all.

---

## 💡 Future Ideas / Deferred

#### [Planner] Planned 1-Phase Mode For Phase-Switching Chargers

**Goal:** Let the planner choose 1-phase charging for phase-switching EV chargers when that suits the plan, instead of always planning the 3-phase floor.

**Notes:** Low priority: at runtime 1-phase only happens during PV surplus charging or load-balancer relief. Today Kepler has no 1-phase mode (planned power never goes below the 3-phase floor, `backend/core/ev_power.py`), so `ev-single-phase-grid-limit` treats these chargers as 3-phase. Option A: a binary `ev_1p` plus split energy `ev_energy_1p`/`ev_energy_3p` to keep the model linear, and apply the per-line phase row to `ev_energy_1p` on `phase_1_line`. Changes plans and the EV loss model. Size M. Deferred 2026-11-25: no need seen right now. 1-phase charging costs more per kWh (fixed overhead runs longer), so the planner would rarely choose it, and runtime already handles PV surplus and load-balancer relief.

#### [Planner] Per-Phase Load Awareness

**Goal:** Let the planner take expected per-phase house load and the main fuse into account, so it does not schedule EV charging (and other controlled loads) that the load balancer will have to throttle.

**Notes:** `ev-single-phase-grid-limit` added a per-phase limit (main fuse × load-balancing margin) for fixed 1-/2-phase EV chargers, assuming non-EV load spreads evenly over 3 phases. On 2026-09-27 the planner had planned 6.9 kW EV (10 A × 3) while the water heater and microwave sat on L3 (~10 A), forcing throttle to 6 A and then 1-phase relief on L1. Done 2026-11: per-device `water_heaters[].phases`, counted by the planner's per-phase limit and shared with the load balancer (`water-heater-phase-aware-planning`). Still missing: a per-phase house-load forecast (only worth building if real cases show up) and per-phase handling of other single-phase non-EV loads. Deferred 2026-11-25: no need seen right now after the water heater phase fix. Revisit if load-balancer throttling cases show up.

#### [Planner] Power Tariff (Effekttariff) Awareness

**Goal:** Let the planner include a peak-power fee in its costs, so plans that avoid high grid peaks win on the real cost.

**Notes:** Requested on Discord 2026-09-23 by a user in Göteborg, who gets almost no grid cost running the battery on inverter auto. The maintainer stopped work on power tariffs earlier and said he would look again if several users have one. Starting point: `docs/designs/effekttariff-kiss.md` and `docs/designs/effekttariff-advanced.md` (designs only, nothing implemented). A "prefer self-consumption" mode and a way to disable idle were requested in the same conversation; that is a related but separate request. Needs a decision session first. Deferred 2026-11-25: only one known user has a power tariff, and the government stopped the nationwide rollout. Revisit if several users get one.

#### [Planner] Water Heater Tank Temperature Sensor

**Goal:** Let a user connect a tank temperature sensor so the planner heats to a target temperature and learns the hot-water usage pattern instead of heating to maximum every time.

**Notes:** Suggested on Discord 2026-10-01 (only one known user has a tank sensor). Design sketch 2026-11-23: model the tank as a thermal battery (stored energy = volume x 4.19 x (T - T_cold), linear standby loss k x (T - T_room), min/max temperature, separate legionella rule, sensor temperature as start state), keeping today's quota model as fallback without a sensor. Needs a per-slot hot-water draw forecast learned from temperature drops. Deferred: small gain on typical tanks (150 L stores ~6 kWh over 45-80 C) and no sensor data to validate. Revisit when several users have tank sensors or sensor history is available for a backtest.

#### [Planner] Elstöd Refund-Aware Planning

**Goal:** When a Swedish electricity support pays a per-kWh refund on all grid imports, let the planner count it so buy-cheap/sell-high trades that only pay with the refund are taken.

**Notes:** Raised on Discord 2026-12-07 (Jonas A). The Oct–Dec 2026 support pays 0.9 × (monthly average spot − 1.50 kr) per kWh imported (gross import, max 5,000 kWh/month), known only after the month ends. Flat across hours, so it never changes charge timing, only the buy-vs-sell trade-off. Design if built: opt-in, the planner computes a safe minimum refund each run from month-to-date spot + tomorrow + the p10 price forecast for the next days, then 0 kr for the rest of the month, and subtracts it (after VAT) from import prices in that month only. November 2026 replay (own simplified MILP, not Kepler; prod SE4 data; scripts in `scratch/elstod/`, git-ignored): with the 34 kWh battery the gain was about 19 kr/month with p10 and 93 kr at most with perfect knowledge; with 68 kWh about 149 kr and 308 kr at most. Unsafe guesses: "lowest day average so far" overestimated the refund on days 1–11. Deferred 2026-12-08: support ends with December 2026. The 2027 budget deal sets aside 2 bn kr for the first half of 2027 as a backup, reportedly following the Jan–Feb 2026 model (fixed öre/kWh set afterwards, e.g. 29 öre in SE4), which is too small to matter. Revisit when the 2027 rules are final, and build only if they use a monthly price threshold like the 2026 one.
