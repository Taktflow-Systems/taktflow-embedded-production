# Campaign 001: what the first exploration found (XP-33)

Three campaigns on 2026-12-25 with the seven ECU programs in simulated time. They found five defects in the firmware
and its simulation drivers and one in the simulated bus, 13 places where a rule judged wrongly, and nine questions for
the safety owner. All defects are fixed; a confirming campaign on the fixed programs found no
further defect, only one more rule to correct.

## Runs

| Campaign | World | Runs | Simulated hours | Speed | Signatures | Coverage after 1 min | At the end |
|---|---|---|---|---|---|---|---|
| c001-sil | `sil.yaml`, seed 101, 22 min | 4091 | 21.8 | 59 x | 47 | 235 features | 949 |
| c001-edges | `sil.yaml`, code edges, 8 futures per kept world, seed 102, 14 min | 5496 | 10.6 | 42 x | 25 | 14564 | 22087 |
| c001-races | `sil-races.yaml` (shifted starts), seed 103, 14 min | 2434 | 12.1 | 50 x | 24 | 255 | 837 |
| **Together** | commit `62d20ca4` | **12021** | **44.5** | | **51 different** | | |
| c002-sil (confirming) | `sil.yaml`, seed 201, 15 min, commit `e1de2c85` | 2557 | 12.3 | 47 x | 14 | | 730 |

- 20 workers on a computer with 24 threads. Coverage still grew slowly at the end of each campaign: more hours will
  find more.
- Command of the first campaign (`XIL_ECUS` names the folder with the seven programs):

```
python -m xil explore --world xil/profiles/zonal_vehicle/worlds/sil.yaml --state <folder> --settle-ms 6000 \
  --minutes 22 --workers 20 --seed 101 --seeds xil/profiles/zonal_vehicle/scenarios/basic
```

- Every scenario below runs with
  `python -m xil run <scenario> --world xil/profiles/zonal_vehicle/worlds/sil.yaml`.
- The scenarios are in `xil/profiles/zonal_vehicle/scenarios/found/`. `xil/tests/test_found.py` runs them all: a fixed
  one must stay fixed, an open one must still show and be on the list of known findings.

## Classes

- **Code**: firmware or a driver breaks a requirement.
- **Model**: the simulated bus does what no hardware does.
- **Rule**: the rule asked something the requirement does not ask, or did not see the safe state.
- **Owner**: documents contradict each other or are silent. Not decided here.

## Code and model: fixed

| Signatures | Class | Cause | Fix | Scenario |
|---|---|---|---|---|
| `brake_fault_event_reaction` | code | The CVC took 59 ms from the brake fault event to SAFE_STOP, SG-004 gives 50 ms: it waited for the 50 ms status, and every second good event frame was thrown away (E2E windows of 0). | R27 | `brake-fault-event` |
| `uncommanded_current`, `rzc_heartbeat_loss` after an SC restart | code | A restarted Safety Controller closed the relay and ignored a lost heartbeat for up to 5 s. | R28 | `heartbeat-lost-after-sc-restart` |
| `cycle_time` of FZC messages to the end of the run | code (POSIX driver) | After an overflow of the receive socket the send confirmations were gone and the FZC sent only its heartbeat. | R29 | `sensors-silent-after-a-freeze` |
| `state_transitions:SAFE_STOP>INIT` after a steering fault | code | The servo stays off until a restart, but the fault status cleared and the CVC went back to RUN. | R30 | `steering-fault-stays` |
| 17 of `cycle_time:*` and `node_outage:*`, 5 of `heartbeat_cycle_time:*`, `cycle_time:SC_Status`, `e2e_protection:SC_Status` | model | A repeating injector queued without limit. After a flood 2500 frames held the bus for up to 0.8 s; two injectors filled the room of every node. | one waiting frame per identifier, replaced frames are counted | `injector-behind-a-flood` |

R numbers: `docs/platform/reports/drive-chain.md`. The fifth code defect belongs to the first row (two causes).

## Rules: corrected

Each correction has a test that the real defect still fails.

| Signatures | What was wrong | Scenario |
|---|---|---|
| `emergency_stop_*:not_latched`, `request_zero_at_released_pedal` | An injected or corrupted frame was read as the state of the node. Rules now judge a node by its own valid frames. | `forged-state-and-estop` |
| `brake_fault_reaction`, `steering_fault_reaction`, `brake_follows_command`, `derating_degrades_state` | A replayed or delayed `Vehicle_State` hid that the CVC was in the safe state. Its full brake command or its heartbeat show it too, and count only while the scenario disturbs the message. | `replayed-state-and-brake-fault` |
| `steering_follows_command` | With `Steering_Status` flooded away the FZC reaches the local safe state. | none, covered by a unit test |
| `no_brake_without_command` | The FZC brakes for invalid brake commands (TSR-024) and for an invalid lidar. | `brake-commands-flooded` |
| `brake_fault_backup` | The CVC had reached the safe state before it was killed. | none, unit test |
| `brake_fault_event_reaction` | The event with the value "no fault" after a start of the FZC counted as a fault; forged frames on 0x210 itself. | none, unit test |
| `obstacle_braking`, `obstacle_emergency`, `obstacle_braking_force` | With the relay open the servo has no supply (that is `brake_with_open_relay`); an obstacle of 20 ms is what the median filter is there to drop; FZC and SC frozen together. | `obstacle-with-open-relay` |
| `derating_degrades_state` | The relay was open: no power, nothing to derate. | `hot-motor-without-cvc` |
| `motor_speed_agrees` | The signal ends at 10000 rpm, a vehicle rolling downhill turns faster. | `rolling-faster-than-the-signal` |
| `relay_status_agrees` | The status is sent right after the pin moved, the plant looks every 10 ms. | none, unit test (seen in `sil-races` only) |
| `cycle_time:Brake_Status` 1 ms | Two delays in force together add up. | `overlapping-delays` |
| `relay_closed_onto_current` | TSR-052 allows 25 ms, which shows as 30 ms on 10 ms samples. | none, unit test |
| `request_zero_at_released_pedal` after a flood | The frame that waited leaves with the old value. | none, unit test |

One rule became stricter: after a restart of the SC a lost heartbeat was excused for 5 s, now for 0.2 s after boot.

## Open: for the safety owner

| Signatures | Question | Row | Scenario in `found/open/` |
|---|---|---|---|
| `cvc/fzc/rzc_heartbeat_loss:late` | 130 ms against the 100 ms of SG-008 | O2 | basic `fzc-heartbeat-loss` |
| `brake_with_open_relay` | What brakes the vehicle when the relay takes the supply of the servo | TSR-029 | basic `estop-while-driving` |
| `derating_opens_relay` | A derated motor looks like a fault to the SC | R17 | none |
| `uncommanded_current`, `overcurrent_cutoff`, `current_within_request` | Is a lost `Motor_Current` a fault of its own | R23 | `shorted-switch-without-current-message` |
| `state_transitions:RUN>LIMP` | FSR-019 against the state machine document | known list | `battery-message-flooded` |
| `state_transitions:SAFE_STOP>INIT` | May the CVC leave SAFE_STOP on its own | R31 | `recovery-to-init` |
| `drive_torque_lost` | Is motor off without brake enough when the RZC distrusts the state, or at low battery | R32, R33 | `forged-state-motor-off`, `battery-low-late-brake` |
| `derating_degrades_state` | What does the CVC do without `Motor_Temperature` | R34 | `derating-message-lost` |
| `steering_fault_reaction` with forged frames | The CVC does not react to a lost `Steering_Status` | R35 | none |

Two findings are not on the known list on purpose, because a row would hide too much:

- `cvc_heartbeat_loss` (cd8a6ef2b2f2b083): the SC was frozen 120 ms after the last heartbeat, 10 ms before its late
  opening. Same question as O2.
- `relay_closed_onto_current` (two scenarios): a restarted SC closes the relay onto a creep current and cannot see it
  because the RZC restarts or `Vehicle_State` is corrupted at that moment. Same question as R23.

## Confirming campaign

- All scenarios kept from the three campaigns (1286) were replayed on the fixed programs. What still fails has one of
  the open causes above; each `uncommanded_current` and `overcurrent_cutoff` was checked for its cause one by one.
- c002-sil: 13 of its 14 signatures are known causes. The last one, a flood on 0x210 itself, was a rule: fixed after the
  campaign, the scenario passes.

## Limits

- Everything here ran in simulated time on a PC. No board, no real bus.
- The rules decide what is a finding. What no rule asks is not found; the corrections above were made by the same
  people who wrote the firmware fixes and need an independent look (GX-3).
- Only up to 40 further scenarios per signature are kept, so a rare second cause behind a frequent signature can be
  missed. The replay showed several such second causes; the kept ones were traced.
