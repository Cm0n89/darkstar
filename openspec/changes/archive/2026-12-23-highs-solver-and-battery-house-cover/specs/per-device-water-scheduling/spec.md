# Spec Delta

## ADDED Requirements

### Requirement: Discharge in heating slots is limited to the house load
In every slot where any heater heats (normal or boost), planned battery discharge SHALL NOT exceed that slot's house load without heaters and EVs. This SHALL also prevent battery export in the slot. It applies with and without an EV charger.

#### Scenario: Battery covers the house
- **WHEN** a heater heats in an expensive slot with 1 kWh house load
- **THEN** planned discharge MAY be up to 1 kWh and SHALL NOT exceed it

#### Scenario: Export price is high while heating
- **WHEN** exporting battery energy would pay in a heating slot
- **THEN** planned discharge still does not exceed the house load

#### Scenario: EV charges in the same slot
- **WHEN** a live-plugged EV charger also charges in the slot
- **THEN** planned discharge is zero

### Requirement: Heater steps are hourly after 12 hours
Heater on/off SHALL be decided per 15-minute slot for slots starting within 12 h of the plan start, and per local wall-clock hour after that. A step SHALL also end where a slot's blocked, forced-on or ready-by membership or its quota day changes. Boost stays per slot.

#### Scenario: Far slots move together
- **WHEN** four later slots share one local hour and no boundary
- **THEN** each heater is on in all four or off in all four

#### Scenario: Partial first hour
- **WHEN** the 12 h mark falls at quarter past
- **THEN** the three remaining slots of that hour form one step

#### Scenario: Repeated DST hour
- **WHEN** a local hour occurs twice at the autumn change
- **THEN** each occurrence is its own step

#### Scenario: Vacation ends mid-hour
- **WHEN** an hour contains both blocked and unblocked slots
- **THEN** the unblocked slots can still heat

## MODIFIED Requirements

### Requirement: Water and EV energy share the grid-and-PV source limit
In every slot, the sum of water heating energy (normal and boost) and planned EV charging energy SHALL NOT exceed grid import plus PV in that slot, with or without an EV charger. In a slot with a forced-on heater, unsupplied energy SHALL stay possible as penalised load shedding. Existing per-charger EV limits SHALL remain.

#### Scenario: Water and EV heat in the same slot
- **WHEN** a heater and an EV charger both run in slot t
- **THEN** water energy plus EV energy in slot t SHALL NOT exceed grid import plus PV in slot t

#### Scenario: Water heats while an assumed-plugged EV charges
- **WHEN** a heater heats and an assumed-plugged charger is planned in slot t
- **THEN** the combined limit SHALL hold and discharge SHALL NOT exceed the house load

#### Scenario: No EV charger
- **WHEN** no EV charger is configured and a heater heats
- **THEN** heater energy SHALL come from grid import and PV only

#### Scenario: Forced heater above the import limit
- **WHEN** a forced-on heater needs more than the import limit plus PV
- **THEN** the plan stays feasible

## REMOVED Requirements

### Requirement: Water heating blocks battery discharge in the plan
**Reason**: Replaced by the house-load limit; the battery may now cover the house.
**Migration**: None, no settings involved.

### Requirement: Executor blocks battery discharge for planned water heating
**Reason**: Replaced by capability `water-heating-house-cover`.
**Migration**: None.

### Requirement: Executor blocks battery discharge for detected water heating
**Reason**: Replaced by capability `water-heating-house-cover`.
**Migration**: None.

### Requirement: Water and EV isolation compose
**Reason**: Replaced by capability `water-heating-house-cover`.
**Migration**: None.
