# Third independent review (XP-70): the parts of the platform no reviewer had seen

Reviewed at commit `4328ceca` (exported copy; other work in the shared tree was not looked at, also where it touches
`xil/oracle`, `xil/engine/realtime` and `xil/world.py`). Vehicle simulation: branch `workstation/lockstep-plant`,
read only, run from a copy. Line numbers are those of the commit.

## Verdicts

| Part | Verdict |
|---|---|
| (a) Rules after the triage | **Reject as they are.** Five excuses hide a real violation (U1 to U5), the obstacle judges pass a fifth of the required brake force (U6), and a known-findings row accepts other causes (U8). |
| (b) Kept worlds and code edges (XP-34) | **Accept with a fix.** Branched runs equal plain runs in every comparison made and the findings reproduce. The simulated time is counted too high (U10). |
| (c) Size limit (XP-35) | **Accept with a fix.** The lock and the limit held under kills; run folders without an index row are never trimmed (U11). |
| (d) Godot plant (XP-50) | **Accept with a fix.** Protocol, lockstep and repeatability held. The lidar reads "clear" when the car hits the obstacle (U12). |
| (e) Wall-clock priority and comparison (XP-60, XP-63) | **Accept with fixes** (U9, U13, U14). |

## Findings

| Id | Severity | Where | Concrete failure | Proposed fix | Answer |
|---|---|---|---|---|---|
| U1 | major | `xil/oracle/rules.py:606`, `:581`; `xil/profiles/zonal_vehicle/rules.yaml:39` (`node_lost`) | The second-fault excuse is asked at `pending + late_us`, not at the limit, and the obligation is then dropped when the loss ends. Stream: CVC frozen 450 ms, relay closed the whole time: `cvc_heartbeat_loss` FAIL. Add a 10 ms freeze of the SC 200 ms after the loss (the deadline of 100 ms is already past): NOT_APPLICABLE. CVC killed for good and SC killed 204 ms later: also NOT_APPLICABLE instead of FAIL. The same holds for the FZC and RZC rules. | Set aside only when the SC is down before `pending + limit_us`; the late allowance must not widen the excuse. Do not drop an obligation whose deadline passed while the SC was up. | |
| U2 | major | `rules.yaml:45` (`cvc_lost`), used at `:215`, `:245` and in the brake fault rules | The CVC row has no `min_for_ms` (`cvc_dead` asks 255 ms) and the SC row lasts boot plus 5 s after a restart. Stream: brake fault from 4 s to 6 s, CVC never reacts: `brake_fault_reaction` FAIL. Add an SC restart at 1.0 s and a CVC freeze of 1 ms at 1.1 s: NOT_APPLICABLE. The CVC is the first reactor and is healthy when the fault comes. | Ask the CVC row to cover the deadline (as `cvc_dead`, `min_for_ms: 255`, and still in force at the deadline). | |
| U3 | major | `rules.py:372-383`; `rules.yaml:361` (`derating_opens_relay`) | Any listed stimulus, on any node or message, excuses the rule; without `for_ms` for the rest of the run. Stream: warm motor, SC opens the relay with FaultReason 2: FAIL. The same after one `bus.drop` of `Lidar_Distance`, or one `node.restart` of the ICU: INCONCLUSIVE. | Excuse only stimuli that reach the inputs of the SC check (torque request, motor current, the SC, CVC, RZC), and end the excuse after their recovery time. | |
| U4 | major | `rules.py:706`; `rules.yaml:268` (`relay_status_agrees`) | After an SC freeze of 1.65 s or more the agreement is off until a power cycle, in both directions. Stream: SC says "relay open" while it is closed: FAIL. The same stream after a 1.7 s freeze 6.5 s earlier: PASS ("5 claims agreed", all from before). | Excuse only the direction the watchdog explains: claim "energized" with the relay open. | |
| U5 | major | `rules.yaml:86`; `rules.py:383` (`no_torque_in_safe_state`) | One `plant.creep_current` of 1 mA without `for_ms` excuses the rule for good. Stream: drive torque with 450 mA in SAFE_STOP: FAIL; with that creep injected at 0.1 s: NOT_APPLICABLE. Below 500 mA `uncommanded_current` does not look either. | Excuse only samples whose current is within the injected value plus noise, and only while the stimulus lasts. | |
| U6 | major | `rules.yaml:397`, `:409` (`obstacle_braking`, `obstacle_emergency`) | TSR-019 asks 50 percent from 50 cm and 100 percent from 20 cm; both judges accept 10 percent. Stream: 10 percent brake at 10 cm, held: both PASS. A FZC that never brakes harder is not found. In the software world the force reaches 100 percent after about 600 ms, so 10 percent within 200 ms only shows the onset. | Keep the onset rule and add one that asks the full force of the zone within the servo ramp time. | |
| U7 | minor | `rules.yaml:562-570` (`no_brake_without_command`) | The rule does not know the obstacle brake of SSR-FZC-012. `env.obstacle` 0.5 m with the pedal released: FAIL in `sil` and in `sil-godot`, although the FZC does what it shall. A campaign reported it 4 times; it is not in the known list. | Add "true obstacle distance above 0.5 m" to the `while` condition, with the release time after it goes. | |
| U8 | major | `xil/explore/report.py:50-51`; `zonal_vehicle/known-findings.yaml:7-35` | A further scenario of a known signature only has to share one action with the accepted list, and `driver.pedal` is in every row. `known_as` says "yes" for `state_transitions:RUN>LIMP` with a further scenario `{driver.pedal, plant.motor_temp}` or `{driver.pedal, node.kill}`, and for `derating_opens_relay` with `{driver.pedal, plant.stall}`. Only 5 further scenarios are kept, so a sixth cause is not seen at all. | Do not count `driver.pedal` as a shared action, or shrink one further scenario whose action set is new and apply the subset rule to it. Record the action sets of all occurrences, not of the first 5. | |
| U9 | minor | `rules.py:908` | The allowance for late intervals also forgives early ones. With the values of `sil-realtime.yaml`, `Battery_Status` (1000 ms) sent twice within 1 ms: strict FAIL, with the allowance PASS. For slow messages the allowance can only forgive early frames, as a late one is above `max_ms`. | Forgive only `t - last` above the upper bound. | |
| U10 | minor | `xil/world.py:288`; `xil/explore/campaign.py:362` | A branched result carries the time from zero, and the campaign adds it for every future, so the shared start is counted once per future. In the run below (25 kept worlds, 199 branched results, start 6 s or more) at least 174 x 6 s = 1044 s of the 3349 s in `simulated_hours` were never simulated; `speed` is high by the same amount. | For a branched outcome add `simulated_us - at_ms`, and add the start once per kept world. | |
| U11 | minor | `xil/record/store.py:172`, `:243` | `save` renames the run folder before it writes the index row; `trim` removes indexed rows only. A writer killed in between leaves a run that counts against the limit for ever. Test: 4 such folders, limit 300 kB, three trims: 1.49 MB stays. The kill loop below did not produce one; the pool kills busy workers, so it can happen. | In `trim`, remove run folders without an index row that are older than `STALE_S`, or index them again first. | |
| U12 | major | vehicle simulation `godot/scripts/xil_link.gd:218-223` (ray starts at `main.gd:371`, on the front face of the car body); `xil/profiles/zonal_vehicle/godot.py:55` | The ray does not report a hit from inside a shape. At the impact the lidar and the truth jump from 0 to the far wall (10 m) while the car stands against the block: 39 samples (390 ms) at 0.6 m and 60 percent pedal, 27 at 0.6 m and 100 percent, 13 at 3 m and 100 percent. The FZC is fed "clear", and the obstacle judges see the condition end and drop their obligation. The Python plant stays at 0.0. | Set `hit_from_inside` on the ray, or start it behind the front face and subtract that offset. Test: drive into the block and ask that the distance never rises. | |
| U13 | minor | `xil/engine/realtime/__init__.py:164-166`, `:477`; `nodes.py:51-68` | Priority is set on the first start only, and the spawner thread keeps the policy of the world that created it. In one process: after a world with priority 20, a world with priority 0 runs its nodes under SCHED_RR and reports 0; after a world with priority 0, a node restarted in a priority 20 world runs as a normal process while the run reports 20. | Set the policy of the child after every start, to SCHED_RR or back to normal. | |
| U14 | minor | `xil/record/compare.py:59-61` | `same` does not look at the message counts it computes. Two wall-clock runs with 1 and 200 `Brake_Fault` frames of equal content: `same: yes`. | Make a count or cycle difference beyond a tolerance part of `same`, at least for event messages. | |

## What held under test

- Unit tests of the reviewed parts: 433 passed, 6 skipped (`test_oracles`, `test_profile`, `test_explore`,
  `test_world_branch`, `test_branch`, `test_record`, `test_godot_plant`); `test_godot_plant` with Godot 4.6.1
  headless: 34 passed.
- Node outage grouping: it changes the signature, not the verdict. A message that was wrong for longer than the outage
  and its recovery still failed under its own name.
- Branched against plain runs: 24 comparisons (hash, verdicts, features) with branch instants at 6007, 6313, 6455,
  6600, 7003 and 7500 ms while delay, flood, replay, freeze, kill and obstacle were in force: no difference.
- Campaign, `sil` with code edges, 8 workers, `--futures 8`, ended by `timeout` at 210 s: 199 runs from 25 kept
  worlds, 18 audits, 0 mismatches, 12692 features, 8 findings. 42 stored scenarios of them (shrunk, original and
  further ones) run from zero all showed their signature; the time limit ended this before the last few.
- A second campaign on a state folder in use was refused (exit 2).
- `--max-state-mb 3`, the campaign killed with SIGKILL four times (at 33 to 46 s, 4 or 6 workers): every run folder
  indexed, no temporary folder, every finding kept a stream, size 0.9 to 3.2 MB.
- Godot: two headless runs of one scenario gave the same trace hash; with a standing car `sil` and `sil-godot` gave
  the same hash. No Godot process was left.

## Not checked

- U1 to U6 and U9 were shown on made streams of the judges, not provoked in the programs. Excuses of `bus.corrupt`,
  `overcurrent_cutoff`, `uncommanded_current`, `current_within_request`, `drive_torque_lost` (`rzc_lost`),
  `relay_closed_onto_current`, `commanded_by` and `motor_speed_agrees` were read, with no stream of their own for most.
- Two campaigns on one folder across containers or computers; a full disk; the 1 GB limit of the acceptance
  criterion and a run of hours; a hard kill during shrinking.
- Godot: a run with a window, a late or lost step injected into the real program (the protocol tests cover it
  without one), a campaign with `--futures` on `sil-godot`, long drives into the scenery.
- Wall-clock: no `sil-realtime` run of the seven programs, no jitter measurement, XCP and the inline device.
- `actions.py`, `codec.py`, `wiring.py` changes of the range; the scripts of this review are outside the repository
  (`~/.cache/xil/review70c/scripts`).
