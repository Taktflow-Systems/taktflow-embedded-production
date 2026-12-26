---
document_id: XIL-PLAN
title: "Plan: exploration platform"
version: "1.0"
status: active
---

# Plan: exploration platform

**Status**: BUILT and landed on `main`; XP-64 waits for the bench
**Created**: 2026-12-25
**Goal**: the five statements of `docs/platform/ARCHITECTURE.md` section 1

## How to read this

Audience: an AI worker or engineer who starts without context. Read `docs/platform/ARCHITECTURE.md` first, then
`xil/contract.py`. Each step has an ID that never changes, a goal, inputs, deliverables, acceptance criteria, a gate
and one sentence that says when it is done. The gates are defined below. Steps of one phase that do not name each
other as input can be built at the same time; one writer per folder.

## Gates

| Gate | Check |
|---|---|
| GX-1 | the step's own tests pass, `python -m pytest xil/tests` stays green, `ruff check xil --line-length 120` is clean |
| GX-2 | determinism: 20 parallel runs of one scenario have one trace hash |
| GX-3 | independent review by someone who did not write the step, recorded in `docs/platform/reviews/` |
| GX-4 | change to firmware or a safety rule: traced to a safety goal or requirement, all unit tests of the ECU pass |

## Order

P0 and P1 first; P2, P3, P4 and the software part of P6 beside P1, against the contracts and the toy system; then
P5; the bench last. The critical path is XP-10, XP-12, XP-20, XP-32, XP-33.

## Overview

| Step | Goal | Status |
|---|---|---|
| XP-00 | Freeze the contracts so that all parts can be built side by side. | DONE |
| XP-01 | Make the Safety Controller build and keep correct time in the software world. | DONE: reviewed (`docs/platform/reviews/firmware-xp01-xp02-xp05.md`), findings fixed; not run on a board |
| XP-02 | Let the RZC report its own speed and stop the plant from speaking for it. | DONE: the RZC reports its speed, the FZC sends its lidar distance itself (R16) |
| XP-03 | Make every existing check able to fail. | BUILT: strict runners; no hardware run yet |
| XP-04 | Repair the SIL nightly. | BUILT, the workflow has not run; it is switched off on GitHub |
| XP-05 | Make the vehicle drive with production timing. | DONE except open decisions of the safety owner: `drive-and-coast` passes; three reviews (`docs/platform/reviews/`), findings fixed; open rows in `docs/platform/reports/drive-chain.md` |
| XP-10 | Run all seven unmodified ECU programs in simulated time. | BUILT, reviewed, findings fixed (`docs/platform/reviews/lockstep-engine.md`) |
| XP-11 | Inject bus and node faults inside the engine. | BUILT, reviewed, findings fixed (`docs/platform/reviews/lockstep-engine.md`) |
| XP-12 | Read and write internal values by symbol name. | BUILT, reviewed, findings fixed (`docs/platform/reviews/lockstep-engine.md`) |
| XP-13 | Branch a world at any instant. | BUILT, reviewed, findings fixed (`docs/platform/reviews/lockstep-engine.md`) |
| XP-14 | Offer executed code edges as features. | BUILT, reviewed, findings fixed (`docs/platform/reviews/third-pass-platform.md`) |
| XP-20 | Bind the vehicle to the contracts. | BUILT, reviewed, findings answered (`docs/platform/reviews/vehicle-profile.md`) |
| XP-21 | Give the vehicle physics that react to what is driven. | BUILT, reviewed, findings answered (`docs/platform/reviews/vehicle-profile.md`) |
| XP-22 | Turn the safety concept into executable rules. | BUILT, reviewed, findings answered (`docs/platform/reviews/vehicle-profile.md`) |
| XP-23 | Import the 58 existing scenarios. | BUILT, reviewed, findings answered (`docs/platform/reviews/vehicle-profile.md`) |
| XP-30 | Keep runs, replay them and compare them. | BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`) |
| XP-31 | Generate, select and shrink scenarios. | BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`) |
| XP-32 | Run the campaign as a service and every night. | BUILT: the workflow passes on a hosted runner (push), the container runs a campaign in podman; the schedule starts on `main` |
| XP-33 | Run the first real campaign and triage what it finds. | DONE: 12021 runs, 44.5 h; six code defects fixed, eleven open questions for the safety owner; confirming campaigns c002 to c005 (`docs/platform/reports/campaign-001.md`); reviewed (`docs/platform/reviews/triage-campaign-001.md`) |
| XP-34 | Let the explorer use branching and code edges. | BUILT: +4 to 17 % coverage per CPU hour; reviewed, findings fixed (`docs/platform/reviews/third-pass-platform.md`) |
| XP-35 | Keep an endless campaign within its disk space. | BUILT, reviewed, findings fixed (`docs/platform/reviews/third-pass-platform.md`) |
| XP-40 | Show campaigns, coverage, findings, live worlds and replays. | BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`) |
| XP-41 | Feed the existing telemetry stack. | BUILT, proven end to end with the same images in podman; the compose file itself was not run |
| XP-50 | Step a Godot world in lockstep. | BUILT: the vehicle drives in Godot under the real ECU programs with equal hashes, with and without a window; reviewed, findings fixed (`docs/platform/reviews/third-pass-platform.md`) |
| XP-51 | Let the driver steer and brake through the ECUs. | DONE in software: reviewed twice, findings fixed (`docs/platform/reviews/XP-51.md`), report `docs/platform/reports/driver-steer-brake.md`; the sensors are not bought |
| XP-60 | Run worlds on wall-clock time. | DONE: start-and-idle passes 10 of 10 on a quiet host with real-time priority (`docs/platform/reports/fidelity-sil-realtime.md`) |
| XP-61 | Describe boards as data. | BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`); no board attached yet |
| XP-62 | Read the same probes over XCP. | BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`); boards need a build identifier first |
| XP-63 | Measure the distance between two worlds. | DONE: 185 of 198 wall-clock runs give the verdicts of simulated time, the rest is explained (`docs/platform/reports/fidelity-sil-realtime.md`) |
| XP-64 | Run the first campaign on the bench. | BLOCKED (bench not assembled) |
| XP-65 | Decide on an emulated target. | DONE: yes for CVC, FZC and RZC in Renode, no for the SC |
| XP-66 | Run the real STM32 images as a world. | BUILT: three images on one bus, equal hashes, CVC self test passes; start-and-idle fails on the image (stubbed drivers); reviewed (`docs/platform/reviews/second-pass.md`) |
| XP-70 | Have everything reviewed by someone who did not write it. | DONE: review documents in `docs/platform/reviews/`, each finding answered |
| XP-71 | Land the branch. | DONE: pull request 31 here, pull request 1 in the simulator repository |

## P0: Repair the ground

Nothing above can be trusted while these hold.

### XP-00

- **Goal**: Freeze the contracts so that all parts can be built side by side.
- **Status**: DONE
- **Inputs**: `docs/platform/ARCHITECTURE.md`
- **Deliverables**:
  - `xil/contract.py`, `xil/scenario.py`, `xil/world.py`, `xil/registry.py`
  - `xil/oracle/core.py`, `xil/plant/none.py`, `xil/testing/toy.py`
  - `xil/tests/test_core.py`
- **Acceptance criteria**:
  - `python -m pytest xil/tests/test_core.py` passes
  - the toy world finds its built-in defect and passes without it
  - a misspelt key in a scenario or manifest is an error that names the key
- **Gate**: GX-1
- **Definition of done**: The contract test file is green on Linux and Windows.

### XP-01

- **Goal**: Make the Safety Controller build and keep correct time in the software world.
- **Status**: DONE: reviewed (`docs/platform/reviews/firmware-xp01-xp02-xp05.md`), findings fixed; not run on a board
- **Inputs**: `firmware/platform/posix/Makefile.posix`; `firmware/platform/posix/src/sc_hw_posix.c`
- **Deliverables**:
  - `firmware/platform/posix/Makefile.posix`: POSIX source list of `sc`
  - `firmware/platform/posix/src/sc_hw_posix.c`: `dcan1_get_diag_request`, `rtiIsTickPending` and `rtiClearTick` on the scaled clock
- **Acceptance criteria**:
  - all seven targets build from a clean copy
  - with `SIL_TIME_SCALE=10` the SC sends ten times as many `SC_Status` frames per wall-clock second as with 1
  - the existing SC unit tests pass
- **Gate**: GX-1, GX-4
- **Definition of done**: `make -f firmware/platform/posix/Makefile.posix TARGET=sc` ends with 0 on `main`.

### XP-02

- **Goal**: Let the RZC report its own speed and stop the plant from speaking for it.
- **Status**: DONE: the RZC reports its speed, the FZC sends its lidar distance itself (R16)
- **Inputs**: `firmware/ecu/rzc/src/Swc_RzcSensorFeeder.c`, `Swc_Encoder.c`; `gateway/plant_sim_py/simulator.py`
- **Deliverables**:
  - the firmware file that loses the speed, with a unit test in `firmware/ecu/rzc/test/`
  - `gateway/plant_sim_py/simulator.py` without `_tx_motor_status` in the loop
- **Acceptance criteria**:
  - a sensor speed of 1000 rpm on 0x601 gives `Motor_Status_MotorSpeed_RPM` of 1000 plus or minus 5 percent from the RZC
  - no frame owned by an ECU in the DBC is sent by the plant
- **Gate**: GX-1, GX-4
- **Definition of done**: The RZC's own frame carries the speed in a software world.

### XP-03

- **Goal**: Make every existing check able to fail.
- **Status**: BUILT: strict runners; no hardware run yet
- **Inputs**: `test/sil/verdict_checker.py`; `test/hil/hil_runner.py`, `test/hil/can_helpers.py`, `test/hil/scenarios/`
- **Deliverables**:
  - both runners: unknown verdict and step keys are errors; value checks by signal name are evaluated
  - corrected keys in the HIL scenarios 001, 002, 030 to 034
  - `test/tools/test_scenario_checks.py`
- **Acceptance criteria**:
  - for each repaired check a test shows it fails on a wrong value
  - all SIL and HIL scenario files load under the strict reader
- **Gate**: GX-1
- **Definition of done**: No scenario file contains a key that its runner ignores.

### XP-04

- **Goal**: Repair the SIL nightly.
- **Status**: BUILT, the workflow has not run; it is switched off on GitHub
- **Inputs**: `.github/workflows/sil-nightly.yml`; `test/sil/run_sil.sh`
- **Deliverables**:
  - `.github/workflows/sil-nightly.yml`: only existing scenarios, one compose file, accepted options
- **Acceptance criteria**:
  - every scenario named in the matrix exists
  - the workflow builds the compose file that the script starts
- **Gate**: GX-1
- **Definition of done**: A script check over the workflow and the scenario folder is green.

### XP-05

- **Goal**: Make the vehicle drive with production timing.
- **Status**: DONE except open decisions of the safety owner: `drive-and-coast` passes; three reviews (`docs/platform/reviews/`), findings fixed; open rows in `docs/platform/reports/drive-chain.md`
- **Inputs**: XP-01, XP-20
- **Deliverables**:
  - fixes in `firmware/ecu/{cvc,fzc,rzc,sc,bcm}/src` with tests
  - `docs/platform/reports/drive-chain.md`
- **Acceptance criteria**:
  - all basic scenarios do what the safety concept says, or the reason is a recorded decision of the safety owner
  - item O1: `Motor_Current` period 10 ms in the DBC (SWR-RZC-007), generated files regenerated, never edited
  - items O2 to O12 are closed or have an owner
- **Gate**: GX-3, GX-4
- **Definition of done**: `drive-and-coast` passes in `sil`.

## P1: Lockstep engine

Reproducible, fast, with the production timing.

### XP-10

- **Goal**: Run all seven unmodified ECU programs in simulated time.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/lockstep-engine.md`)
- **Inputs**: XP-00; ECU programs built by `Makefile.posix`
- **Deliverables**:
  - `xil/engine/lockstep/shim.c`, `kernel.c`, `protocol.h`, `Makefile`
  - `xil/engine/lockstep/__init__.py`: `LockstepEngine`
  - `xil/engine/lockstep/README.md`
  - `xil/tests/test_lockstep.py`
- **Acceptance criteria**:
  - 20 runs of 10 s in parallel have one trace hash
  - at least 5 times real time for one world on one CPU
  - a clock, timer or socket call the library does not serve ends the run and names the call
  - fault memory of a run is invisible to every other run
- **Gate**: GX-1, GX-2, GX-3
- **Definition of done**: The test file is green in Linux with the seven programs.

### XP-11

- **Goal**: Inject bus and node faults inside the engine.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/lockstep-engine.md`)
- **Inputs**: XP-10
- **Deliverables**:
  - `xil/engine/lockstep`: `bus.drop`, `bus.delay`, `bus.corrupt`, `bus.replay`, `bus.inject`, `bus.flood`, `node.kill`, `node.restart`, `node.freeze`, `node.clock`
  - `xil/tests/test_lockstep_faults.py`
- **Acceptance criteria**:
  - one test per action shows its effect on the bus and its end after `for_ms`
  - runs with faults keep GX-2
- **Gate**: GX-1, GX-2
- **Definition of done**: Each action of the capability list has a green test.

### XP-12

- **Goal**: Read and write internal values by symbol name.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/lockstep-engine.md`)
- **Inputs**: XP-10
- **Deliverables**:
  - `xil/engine/lockstep`: probe subscription in the step message, `probe.poke`
  - `xil/tests/test_lockstep_probes.py`
- **Acceptance criteria**:
  - `rzc.pwm_duty`, `cvc.current_state` and `sc.gio_pin_state` are read in a running world
  - an unknown symbol is refused before the run starts
- **Gate**: GX-1
- **Definition of done**: The profile gets actuator values without a firmware change.

### XP-13

- **Goal**: Branch a world at any instant.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/lockstep-engine.md`)
- **Inputs**: XP-10
- **Deliverables**:
  - `xil/engine/lockstep`: `snapshot`, `restore`, `discard`
  - `xil/tests/test_lockstep_branch.py`
- **Acceptance criteria**:
  - two branches with equal futures have equal hashes and equal those of the unbranched run
  - a branch costs less than 50 ms
- **Gate**: GX-1, GX-2
- **Definition of done**: The explorer can continue 100 futures from one state.

### XP-14

- **Goal**: Offer executed code edges as features.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/third-pass-platform.md`)
- **Inputs**: XP-10
- **Deliverables**:
  - `xil/engine/lockstep`: edge map fed by `-fsanitize-coverage=trace-pc` builds
  - build option in `xil/engine/lockstep/Makefile`
- **Acceptance criteria**:
  - the edge map is equal for equal runs
  - the engine works unchanged with programs built without the option
- **Gate**: GX-1, GX-2
- **Definition of done**: `edges` is in the capability list when the programs carry it.

## P2: The vehicle as a profile

Codec, physics, rules.

### XP-20

- **Goal**: Bind the vehicle to the contracts.
- **Status**: BUILT, reviewed, findings answered (`docs/platform/reviews/vehicle-profile.md`)
- **Inputs**: XP-00; `gateway/taktflow_vehicle.dbc`; `gateway/lib/dbc_encoder.py`
- **Deliverables**:
  - `xil/profiles/zonal_vehicle/__init__.py`: `ZonalVehicle`
  - `codec.py`, `wiring.py`, `features.py`, `actions.py` in the same folder
  - `xil/profiles/zonal_vehicle/worlds/sil.yaml`
  - `xil/tests/test_profile.py`
- **Acceptance criteria**:
  - actuators come from FZC, RZC and SC outputs only
  - every action in the action space has a range or a choice list
  - decoding uses the DBC, no byte offsets by hand
- **Gate**: GX-1
- **Definition of done**: `World` runs the vehicle with this profile.

### XP-21

- **Goal**: Give the vehicle physics that react to what is driven.
- **Status**: BUILT, reviewed, findings answered (`docs/platform/reviews/vehicle-profile.md`)
- **Inputs**: `gateway/plant_sim_py/*_model.py`
- **Deliverables**:
  - `xil/profiles/zonal_vehicle/plant.py`: `VehiclePlant`
  - `xil/tests/test_vehicle_plant.py`
- **Acceptance criteria**:
  - an open relay removes drive power whatever the PWM says
  - energy never appears from nothing: with no drive the speed falls to 0
  - same seed and inputs give the same outputs
  - documented parameters with their source
- **Gate**: GX-1
- **Definition of done**: Launch, coast, brake, stall and obstacle tests are green.

### XP-22

- **Goal**: Turn the safety concept into executable rules.
- **Status**: BUILT, reviewed, findings answered (`docs/platform/reviews/vehicle-profile.md`)
- **Inputs**: `docs/safety/concept/safety-goals.md`; `firmware/ecu/cvc/src/Swc_VehicleState.c`; `gateway/taktflow_vehicle.dbc`
- **Deliverables**:
  - `xil/oracle/rules.py`: rule engine
  - `xil/profiles/zonal_vehicle/rules.yaml` and `oracles.py`
  - `xil/tests/test_oracles.py`
- **Acceptance criteria**:
  - each rule has a stream that passes, one that fails and one that is inconclusive
  - the transition table is read from the C source and a change there changes the rule
  - every rule names its safety goal or requirement
  - conflicting fault tolerant times are listed in the rule file
- **Gate**: GX-1, GX-4
- **Definition of done**: The standing rules judge every run of the vehicle.

### XP-23

- **Goal**: Import the 58 existing scenarios.
- **Status**: BUILT, reviewed, findings answered (`docs/platform/reviews/vehicle-profile.md`)
- **Inputs**: `test/sil/scenarios`, `test/hil/scenarios`, `test/pil/scenarios`
- **Deliverables**:
  - `xil/legacy.py`
  - `xil/profiles/zonal_vehicle/scenarios/legacy/*.yaml`
  - `xil/tests/test_legacy.py`
- **Acceptance criteria**:
  - each file is imported or listed with the reason it cannot be
  - nothing is dropped silently: an action or check without a counterpart is named
- **Gate**: GX-1
- **Definition of done**: The import report covers 58 of 58 files.

## P3: Exploration

The platform chooses the next test.

### XP-30

- **Goal**: Keep runs, replay them and compare them.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`)
- **Inputs**: XP-00
- **Deliverables**:
  - `xil/record/store.py`, `recorder.py`, `compare.py`, `export.py`
  - `xil/engine/replay/__init__.py`: `ReplayEngine`
  - `xil/tests/test_record.py`
- **Acceptance criteria**:
  - a stored run replayed gives the same verdicts and hash
  - export opens in python-can as ASC
  - comparison reports the first difference in states and the signals outside tolerance
- **Gate**: GX-1
- **Definition of done**: A run can be reproduced from its folder alone.

### XP-31

- **Goal**: Generate, select and shrink scenarios.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`)
- **Inputs**: XP-00
- **Deliverables**:
  - `xil/explore/mutate.py`, `coverage.py`, `corpus.py`, `shrink.py`, `campaign.py`
  - `xil/tests/test_explore.py`
- **Acceptance criteria**:
  - on the toy system the defect is found within 2000 runs for 10 of 10 seeds and shrunk to two actions
  - the campaign can be stopped and continued without loss
  - a finding is confirmed by a second run before it is reported
- **Gate**: GX-1
- **Definition of done**: `python -m xil explore` works on the toy and the vehicle.

### XP-32

- **Goal**: Run the campaign as a service and every night.
- **Status**: BUILT: the workflow passes on a hosted runner (push), the container runs a campaign in podman; the schedule starts on `main`
- **Inputs**: XP-10; XP-20; XP-31
- **Deliverables**:
  - `xil/__main__.py`: `run`, `explore`, `replay`, `compare`, `shrink`, `import`, `console`, `doctor`
  - `.github/workflows/explore-nightly.yml`
  - `docker/docker-compose.explore.yml`
  - `xil/README.md`
- **Acceptance criteria**:
  - the workflow runs on a hosted runner without kernel modules or containers
  - findings and coverage are kept as artifacts and the corpus is carried to the next night
- **Gate**: GX-1
- **Definition of done**: One command starts an endless campaign.

### XP-33

- **Goal**: Run the first real campaign and triage what it finds.
- **Status**: DONE: 12021 runs, 44.5 h; six code defects fixed, eleven open questions for the safety owner; confirming campaigns c002 to c005 (`docs/platform/reports/campaign-001.md`); reviewed (`docs/platform/reviews/triage-campaign-001.md`)
- **Inputs**: XP-32; XP-22
- **Deliverables**:
  - `docs/platform/reports/campaign-001.md`
  - `xil/profiles/zonal_vehicle/scenarios/found/*.yaml`
- **Acceptance criteria**:
  - at least 10 simulated hours
  - each finding is classed as code, model or rule, with its scenario and command
  - coverage at the start and at the end
- **Gate**: GX-1, GX-3
- **Definition of done**: The report is in the repository.

### XP-34

- **Goal**: Let the explorer use branching and code edges.
- **Status**: BUILT: +4 to 17 % coverage per CPU hour; reviewed, findings fixed (`docs/platform/reviews/third-pass-platform.md`)
- **Inputs**: XP-13, XP-14, XP-31
- **Deliverables**:
  - `xil/world.py`: branch of a whole world (plant, judges, features, hash)
  - `xil/explore`: futures from a kept state, edges as features
- **Acceptance criteria**:
  - a branched run equals the unbranched run
  - coverage per CPU hour is higher than without branching on the same budget
- **Gate**: GX-1, GX-2
- **Definition of done**: A campaign reports runs that started from a kept state.

### XP-35

- **Goal**: Keep an endless campaign within its disk space.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/third-pass-platform.md`)
- **Inputs**: XP-30, XP-31
- **Deliverables**:
  - `xil/record/store.py`, `xil/explore/campaign.py`: size limit that keeps one full trace per finding
- **Acceptance criteria**:
  - a campaign with a limit of 1 GB stays below it
  - no finding loses its trace
- **Gate**: GX-1
- **Definition of done**: The container runs with a limit.

## P4: Monitoring

See it happen.

### XP-40

- **Goal**: Show campaigns, coverage, findings, live worlds and replays.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`)
- **Inputs**: XP-30; XP-31
- **Deliverables**:
  - `xil/monitor/server.py`, `xil/monitor/live.py`, `xil/monitor/static/`
  - `xil/tests/test_monitor.py`
- **Acceptance criteria**:
  - works without internet access and without a package that `xil/requirements.txt` does not name
  - bound to localhost unless told otherwise
  - a page that loses its source says so
- **Gate**: GX-1
- **Definition of done**: `python -m xil console` shows a running campaign.

### XP-41

- **Goal**: Feed the existing telemetry stack.
- **Status**: BUILT, proven end to end with the same images in podman; the compose file itself was not run
- **Inputs**: `docker/cloud-local`; `gateway/mosquitto/acl`
- **Deliverables**:
  - `xil/monitor/mqtt.py`
  - `docker/cloud-local/grafana/dashboards/exploration.json` and the Telegraf input
- **Acceptance criteria**:
  - the topic carries the world's name
  - the contract test of the cloud stack covers the new topics
- **Gate**: GX-1
- **Definition of done**: The dashboard shows a campaign in the local stack.

## P5: Real physics

Godot as a plant.

### XP-50

- **Goal**: Step a Godot world in lockstep.
- **Status**: BUILT: the vehicle drives in Godot under the real ECU programs with equal hashes, with and without a window; reviewed, findings fixed (`docs/platform/reviews/third-pass-platform.md`)
- **Inputs**: XP-00; the vehicle simulation repository
- **Deliverables**:
  - `xil/plant/godot.py`: `GodotPlant`
  - vehicle simulation repository: lockstep script, start options, seeded scene
  - `xil/profiles/zonal_vehicle/worlds/sil-godot.yaml`
  - `xil/tests/test_godot_plant.py`
- **Acceptance criteria**:
  - headless and with a window
  - a lost or late step is an error
  - two headless runs give equal sensor values
  - the protocol test runs without Godot
- **Gate**: GX-1, GX-2
- **Definition of done**: The vehicle drives in Godot under the real ECU code.

### XP-51

- **Goal**: Let the driver steer and brake through the ECUs.
- **Status**: DONE in software: reviewed twice, findings fixed (`docs/platform/reviews/XP-51.md`), report `docs/platform/reports/driver-steer-brake.md`; the sensors are not bought
- **Inputs**: `docs/safety/concept/hara.md`; `firmware/ecu/cvc/src/Swc_CvcCom.c`
- **Deliverables**:
  - requirement, architecture and firmware change for driver steering and service brake input, as its own plan `docs/plans/plan-driver-steer-brake.md`
- **Acceptance criteria**:
  - the chain from hazard to signal is complete before code
  - existing safe-state overrides keep priority
- **Gate**: GX-4
- **Definition of done**: The plan is reviewed by the safety owner.

## P6: Hardware and more targets

The same scenarios on boards.

### XP-60

- **Goal**: Run worlds on wall-clock time.
- **Status**: DONE: start-and-idle passes 10 of 10 on a quiet host with real-time priority (`docs/platform/reports/fidelity-sil-realtime.md`)
- **Inputs**: XP-00; XP-20
- **Deliverables**:
  - `xil/engine/realtime/__init__.py`: `RealtimeEngine`
  - `xil/profiles/zonal_vehicle/worlds/sil-realtime.yaml`, `bench-mixed.yaml`, `bench.yaml`
  - `xil/tests/test_realtime.py`
- **Acceptance criteria**:
  - tested on a virtual bus with the seven programs
  - each run records its timing jitter
  - capabilities depend on what is configured
- **Gate**: GX-1
- **Definition of done**: One scenario passes in `sil` and in `sil-realtime`.

### XP-61

- **Goal**: Describe boards as data.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`); no board attached yet
- **Inputs**: `scripts/hil/`; `tools/bench/hardware-map.example.toml`
- **Deliverables**:
  - `xil/targets/__init__.py`, `xil/targets/boards.yaml`
  - `xil/tests/test_targets.py`
- **Acceptance criteria**:
  - flash and reset call the existing scripts
  - serial numbers and ports come only from the local ignored file
  - a board is identified before it is flashed
- **Gate**: GX-1
- **Definition of done**: `python -m xil doctor` lists what is attached and what is missing.

### XP-62

- **Goal**: Read the same probes over XCP.
- **Status**: BUILT, reviewed, findings fixed (`docs/platform/reviews/explorer-console-targets.md`); boards need a build identifier first
- **Inputs**: `firmware/bsw/services/Xcp`; `tools/xcp`
- **Deliverables**:
  - `xil/engine/realtime/xcp.py`
  - `xil/tests/test_xcp_probe.py`
- **Acceptance criteria**:
  - the same probe gives the same value by symbol in `sil` and by XCP in `sil-realtime`
- **Gate**: GX-1
- **Definition of done**: The profile works unchanged on wall-clock worlds.

### XP-63

- **Goal**: Measure the distance between two worlds.
- **Status**: DONE: 185 of 198 wall-clock runs give the verdicts of simulated time, the rest is explained (`docs/platform/reports/fidelity-sil-realtime.md`)
- **Inputs**: XP-30; XP-60
- **Deliverables**:
  - `docs/platform/reports/fidelity-sil-realtime.md`
- **Acceptance criteria**:
  - the legacy scenarios both worlds can run are compared
  - each difference is explained or recorded as a finding
- **Gate**: GX-3
- **Definition of done**: The report is in the repository.

### XP-64

- **Goal**: Run the first campaign on the bench.
- **Status**: BLOCKED (bench not assembled)
- **Inputs**: XP-60 to XP-62; a powered bench with CVC, FZC, RZC and SC; firmware without the `PLATFORM_HIL` suppressions, or the list of rules that are not applicable
- **Deliverables**:
  - `docs/platform/reports/bench-001.md`
- **Acceptance criteria**:
  - inventory of boards, firmware hashes and wiring
  - at least 20 scenarios with full traces
  - comparison with `sil` for each
- **Gate**: GX-3, GX-4
- **Definition of done**: The report is in the repository.

### XP-65

- **Goal**: Decide on an emulated target.
- **Status**: DONE: yes for CVC, FZC and RZC in Renode, no for the SC
- **Inputs**: `firmware/platform/stm32f4/Makefile.stm32f4`
- **Deliverables**:
  - `docs/platform/decision-emulated-target.md`
- **Acceptance criteria**:
  - states whether one real ECU image runs in an emulator with its CAN controller, with the measured speed
  - names what blocks it otherwise
- **Gate**: GX-3
- **Definition of done**: The decision is recorded with its evidence.

### XP-66

- **Goal**: Run the real STM32 images of CVC, FZC and RZC as a world with emulated time.
- **Status**: BUILT: three images on one bus, equal hashes, CVC self test passes; start-and-idle fails on the image (stubbed drivers); reviewed (`docs/platform/reviews/second-pass.md`)
- **Inputs**: `docs/platform/decision-emulated-target.md`; Renode 1.17.1 named by the environment variable `XIL_RENODE`; the STM32CubeG4 package (HAL sources are not in the repository)
- **Deliverables**:
  - `xil/engine/renode/__init__.py`: `RenodeEngine` (virtual time, CAN frames in and out, no branching)
  - `xil/targets/stm32g474/`: platform description and the CAN controller with internal loopback
  - `xil/profiles/zonal_vehicle/worlds/target-image.yaml`
  - `xil/tests/test_renode.py`: skipped with its reason when the emulator or an image is missing
  - `xil/world.py`: a node of binding `emulated` is accepted by an engine that grants it virtual time
- **Acceptance criteria**:
  - the CVC passes its own CAN loopback self test without an echo from the test script
  - CVC, FZC and RZC images run on one bus and each heartbeat keeps its DBC period
  - two equal runs give one trace hash
  - start-and-idle runs with the other ECUs replaced by stated stand-ins, and the difference to `sil` is listed
- **Gate**: GX-1, GX-2, GX-3
- **Definition of done**: `python -m xil run` runs a scenario on the unmodified STM32 images.

## P7: Review and landing

Nothing lands on `main` before this.

### XP-70

- **Goal**: Have everything reviewed by someone who did not write it.
- **Status**: DONE: review documents in `docs/platform/reviews/`, each finding answered
- **Inputs**: all built steps
- **Deliverables**:
  - `docs/platform/reviews/<step>.md`
- **Acceptance criteria**:
  - firmware changes of XP-01, XP-02 and XP-05 first, against the safety requirements
  - lockstep engine: what it serves against Linux, and a cross-check with a second engine
  - each finding is fixed or recorded
- **Gate**: GX-3
- **Definition of done**: Each built step has a review record.

### XP-71

- **Goal**: Land the branch.
- **Status**: DONE: pull request 31 here, pull request 1 in the simulator repository
- **Inputs**: XP-70
- **Deliverables**:
  - merge of `workstation/exploration-platform` and of `workstation/lockstep-plant` in the simulator repository
- **Acceptance criteria**:
  - CI of the branch is green or its failures were there before
  - private network addresses are gone from the simulator scripts, probe serial numbers from `scripts/hil/flash_stm32.sh`
- **Gate**: GX-1, GX-3
- **Definition of done**: Both branches are merged.

## Relation to earlier plans

| Plan | Effect |
|---|---|
| `plan-sil-hil-cloud-endgame.md` | phases 5 and 6 (parallel SIL and HIL, automation) continue here as P6 and XP-32 |
| `plan-sil-hil-nightly.md` | the combined nightly is replaced by XP-04 and XP-32; the merge script stays |
| `plan-godot-bridge-pi.md` | phase 4 is replaced by XP-50; the bridge stays until XP-50 is done |
| `plan-hil-mixed-bench.md` | flash and bridge scripts are used by XP-61; validation moves to XP-64 |
