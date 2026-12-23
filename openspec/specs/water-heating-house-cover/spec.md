# water-heating-house-cover Specification

## Purpose

While a water heater heats, lets the home battery supply the house load but not the heater, re-checked every executor tick (a change between two ticks can briefly put some battery power into the heater), falling back to a full discharge block whenever that cannot be guaranteed.

## Requirements

### Requirement: Planned and detected heating limit discharge
Heating is active when the current slot plans any heater above 0.1 kW (normal or boost), or the enabled heaters' power sensors sum above 0.1 kW. While active, the executor SHALL limit battery discharge, re-evaluated every tick, identically for both causes.

#### Scenario: Unplanned heating
- **WHEN** no heating is planned and a heater draws 2 kW
- **THEN** discharge is limited until the draw is 0.1 kW or less

#### Scenario: Planned, not drawing
- **WHEN** heating is planned and the heater reads a fresh 0 kW
- **THEN** discharge is limited to the house load

#### Scenario: Heater stops mid-slot
- **WHEN** an unplanned heater stops drawing
- **THEN** the limit is removed on the next tick

### Requirement: The discharge limit is the measured house load
The limit SHALL be the measured total load minus all heater and EV power, not below zero, taking the lower of this and the previous tick's value, rounded down to the inverter's step.

#### Scenario: Two heaters
- **WHEN** total load is 6 kW and two heaters draw 3 kW and 2 kW
- **THEN** discharge is limited to 1 kW or less

#### Scenario: Sensors update at different times
- **WHEN** the load sensor shows a new heater before the heater sensor does
- **THEN** the previous tick's lower house load is used

### Requirement: Full block when the limit cannot be trusted
While heating is active the executor SHALL block discharge fully if total load is missing, non-numeric or stale; any registered heater reading is unavailable; a planned heater has no power sensor or a stale reading; or the limit is below the inverter's smallest usable value.

#### Scenario: Stale load
- **WHEN** the load reading is older than the freshness limit
- **THEN** discharge is blocked

#### Scenario: Planned heater without a sensor
- **WHEN** a planned heater has no power sensor
- **THEN** discharge is blocked

#### Scenario: Unplanned heater sensor unavailable
- **WHEN** nothing else indicates heating and a heater sensor is unavailable
- **THEN** discharge is not blocked for that reason alone

### Requirement: Profiles that cannot limit discharge use the full block
The limit SHALL only be used when the inverter profile writes a discharge limit in its self-consumption mode. Otherwise heating SHALL block discharge fully.

#### Scenario: Profile without a limit
- **WHEN** heating is active on the Fronius profile
- **THEN** the inverter is put in idle

### Requirement: Generic profile restores the discharge limit
The generic profile's self-consumption mode SHALL write the discharge limit, so a limit set by idle or by water heating does not remain afterwards.

#### Scenario: After idle
- **WHEN** a generic inverter goes from idle to self-consumption with no heating
- **THEN** the discharge limit is set to the configured maximum

### Requirement: A limit that cannot be applied becomes a full block
The discharge limit SHALL be written before the inverter is allowed to discharge. If the write fails, the entity is unavailable, or its range forces a higher value, the executor SHALL apply the full block in the same tick.

#### Scenario: Write fails
- **WHEN** writing the discharge limit fails
- **THEN** idle mode is applied instead

### Requirement: The limit never enlarges what the plan allows
A slot with no planned discharge and no PV charging SHALL stay idle. Planned grid charging and the minimum-SoC guard SHALL keep precedence. While heating is active the battery SHALL NOT export; a planned export slot runs as limited self-consumption or idle.

#### Scenario: Hold slot
- **WHEN** heating is detected unplanned in a slot with zero planned discharge and charge
- **THEN** the inverter stays idle

#### Scenario: Export slot
- **WHEN** heating is active in a planned battery export slot
- **THEN** no battery energy is exported

#### Scenario: PV charging slot
- **WHEN** heating is active in a PV charging slot
- **THEN** PV charging continues and discharge is limited

### Requirement: EV isolation wins over the water limit
When EV source isolation applies, discharge SHALL be fully blocked regardless of heating, and the tick reason SHALL name both causes. When EV isolation ends while heating continues, the water limit SHALL apply.

#### Scenario: Both at once
- **WHEN** an EV charges and a heater heats
- **THEN** discharge is blocked and the reason names EV and water

### Requirement: Limit changes are damped
A lower limit SHALL be written immediately. A higher limit SHALL be written only when it exceeds the current one by the profile's write threshold and at least 5 minutes have passed since the last limit write. The normal limit SHALL be restored when heating ends.

#### Scenario: Small rise
- **WHEN** house load rises by less than the write threshold
- **THEN** nothing is written

#### Scenario: Heating ends
- **WHEN** heating is no longer active
- **THEN** the next self-consumption tick writes the configured maximum

### Requirement: Full water block holds the battery
Where a profile's idle mode still allows discharge, a water full block SHALL also hold the SoC target at no less than the live SoC, when SoC is readable.

#### Scenario: Deye unplanned heating with unknown load
- **WHEN** a full block applies in a discharge slot with a low SoC target
- **THEN** the written SoC target is at least the live SoC
