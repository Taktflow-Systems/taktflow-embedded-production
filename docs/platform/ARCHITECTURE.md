---
document_id: XIL-ARCH
title: "Exploration platform: architecture"
version: "1.0"
status: active
---

# Exploration platform: architecture

## How to read this

Audience: an engineer or AI worker who builds, extends or reviews the platform. Sections 1 and 2 say what it is
for and what stood in the way. Sections 3 to 10 are the architecture. Section 11 holds the decisions with the
rejected alternatives, section 12 the measurements behind them, section 13 the limits. The work steps, with
acceptance criteria and gates, are in `docs/plans/plan-exploration-platform.md`. The contracts are code:
`xil/contract.py`, `xil/scenario.py`, `xil/world.py`.

## 1. Goal

One platform that **monitors** the zonal vehicle and **keeps exploring** it without a person choosing the next
test: in software, on the bench, in mixtures of both, on more than one kind of target, and in a world with real
vehicle physics. It is reached when all five statements hold:

1. A campaign runs unattended for days, invents scenarios, and spends its time on behaviour not seen before.
2. Every finding is a small scenario file that reproduces the failure with one command.
3. The same scenario file runs on pure software, on the mixed bench and on the full bench. What a world cannot do
   is reported as *not applicable*, never as passed.
4. The physical world reacts to what the zone controllers really drive, and the vehicle can be watched live and in
   replay, together with coverage and findings.
5. A difference between two worlds (software against hardware, one target against another) is itself a finding.

## 2. Where the project stood (audit of `main` at 2a89ead, 2026-12-25)

The parts are strong: seven ECUs from one code base, a DBC as single source, end-to-end protection, a table-driven
vehicle state machine, a container SIL with a public demo, fault injection, XCP on the ECUs. As an exploration
platform they do not yet work together:

| # | Gap | Evidence |
|---|---|---|
| G1 | Nothing can be reproduced: no run stores its bus traffic, seed or build, nothing is replayed | `test/sil/verdict_checker.py` keeps frames in memory only; `load_replay` in `tools/can-monitor/core/recorder.py` has no caller |
| G2 | Time is wall-clock time. The accelerated SIL scales six ECUs, but the Safety Controller reads the unscaled clock, so its supervision runs ten times too slow in the nightly | `firmware/platform/posix/src/sc_hw_posix.c`, `rtiIsTickPending`; no use of `Sil_Time` in that file |
| G3 | To survive scheduling jitter the SIL relaxes safety timing (SC heartbeat timeout 1500 ms instead of 100 ms, E2E windows 14 errors of 16), so the SIL cannot judge the fault tolerant time | `platform_posix` against `platform_target` configuration headers |
| G4 | The Safety Controller does not build for POSIX on `main`: `sc_os_cfg.c` needs a header off its include path, and `dcan1_get_diag_request` has no POSIX version | `make -f firmware/platform/posix/Makefile.posix TARGET=sc` |
| G5 | Checks that cannot fail. 12 value checks in 8 SIL scenarios use a key the runner ignores; HIL-001, 002 and 030 to 033 use keys the runner does not read; the HIL fault payload key `fault` is not the key `type` the plant reads | `verdict_checker.py` `_verdict_can_message`; `test/hil/hil_runner.py` `_verdict_signal_range`, `_verdict_vehicle_state` |
| G6 | The physics loop goes around the zone controllers: the plant reads the CVC's torque *request* from CAN, not the RZC's motor output. It also sends `Motor_Status` in the RZC's name, which hides that the RZC reports 0 rpm | `gateway/plant_sim_py/simulator.py`, `_process_rx`, `_tx_motor_status` |
| G7 | The vehicle cannot be steered or braked through the ECUs: the CVC sends steering 0 always and brakes only in the safe state | `firmware/ecu/cvc/src/Swc_CvcCom.c`, steering and brake publication |
| G8 | The Godot loop is stale against the DBC (relay flag, steering scale, DTC layout), free-running and unseeded | `gateway/godot_bridge/bridge.py` |
| G9 | Three scenario dialects and three runners (SIL, HIL, PIL) that share six words | `test/sil`, `test/hil`, `test/pil` |
| G10 | No exploration at all: no random, coverage-guided or search-based test exists above unit level | whole repository |
| G11 | Bench and SIL data cannot be told apart in the telemetry, and no HIL scenario run is on record | `gateway/can_gateway/mqtt_publisher.py`; `docs/aspice/verification/xil/hil-report.md` |
| G12 | Safety goals exist only as prose, and the fault tolerant times disagree between documents | `docs/safety/concept/safety-goals.md`, `docs/safety/analysis/ftti-complete.md`, `tools/pipeline/step1_validate_dbc.py` |

## 3. Principles

1. **The product code is not touched to be tested.** The SIL runs the same binaries the containers run.
2. **One scenario, one set of judges, many worlds.** A world is data (a manifest), not a new runner.
3. **A run is a value.** Scenario, seed and build give the same frames, bit for bit, wherever time is simulated.
4. **The plant sees only what is driven, and never speaks for an ECU.** Physics reads motor, servo and relay
   outputs; a frame that an ECU owns is sent by that ECU or not at all.
5. **No silent pass.** Unknown keys are errors. A missing capability is *not applicable*. A judge that never saw what
   it needs is *inconclusive*.
6. **Core without domain.** `xil/` knows frames, nodes, plants and judges. DBC, ECUs, vehicle states and safety goals
   live in the profile `xil/profiles/zonal_vehicle/`. Another system is another profile.
7. **Everything is replaceable by name** through `xil/registry.py`: engine, plant, profile.
8. **Simulated time only where the engine controls the time of every node.** Models and software, and emulated nodes
   whose emulator takes time grants. One real node puts the world on wall-clock time, and jitter is then part of the
   evidence. `World` refuses the wrong combination.

## 4. Structure

```mermaid
flowchart TB
  subgraph explore["Explore: decides what to try next"]
    GEN[Generator and mutator] --> POOL[World pool, one CPU per world]
    POOL --> COV[Coverage map]
    COV --> CORP[Corpus]
    CORP --> GEN
    POOL --> TRI[Triage and shrinker] --> FIND[Findings]
  end
  subgraph world["World: one system under test, described by a manifest"]
    SCN[Scenario] --> LOOP[World loop]
    LOOP --> ENG[Engine: nodes, buses, clock]
    LOOP --> PLT[Plant: physics]
    LOOP --> PRO[Profile: codec, wiring, rules]
    LOOP --> ORA[Oracles]
  end
  subgraph engines["Engines"]
    LOCK[lockstep: unmodified ECU binaries, simulated time]
    REAL[realtime: vcan, bench, mixed]
    REPL[replay: a recorded run]
  end
  subgraph plants["Plants"]
    VEH[vehicle: seeded Python model]
    GOD[godot: rigid-body world, lockstep]
    NONE[none: the hardware is the plant]
  end
  POOL --> LOOP
  ENG --- engines
  PLT --- plants
  LOOP --> STORE[Run store]
  LOOP --> MON[Console and telemetry]
  FIND --> STORE
  FIND --> REG[Regression scenarios in the repository]
  FIND --> HILQ[Confirmation queue for the bench]
```

| Folder | Content |
|---|---|
| `xil/contract.py`, `scenario.py`, `world.py`, `registry.py` | contracts, scenario format, world loop, plugin tables |
| `xil/engine/lockstep`, `realtime`, `replay` | the three engines |
| `xil/plant` | plants that need no domain knowledge: `none`, `godot` client |
| `xil/profiles/zonal_vehicle` | codec, wiring, physics, rules, coverage features, worlds and scenarios of this vehicle |
| `xil/oracle` | judges that hold for any system, and the rule engine |
| `xil/record` | run store, replay source, comparison of runs, export |
| `xil/explore` | generator, coverage, corpus, shrinker, campaign service |
| `xil/monitor` | web console and telemetry sink |
| `xil/targets` | registry of boards: how to flash, reset and identify them |

## 5. Engines

**lockstep** (Linux). A preload library stands between each unmodified ECU program and the C library. It serves the
clock, timers, sleeps, the CAN socket, the UDP socket and the fault-memory files. A kernel in C owns the time: it
wakes the program with the earliest deadline, collects what it sends, passes it through a bus model (bitrate,
identifier arbitration, frame time) and delivers it. Nothing reads host time, so equal inputs give equal runs. Because
there is no jitter, the ECUs run with the **production** timing configuration. Extra capabilities: bus faults (drop,
delay, corrupt, replay, flood), node faults (kill, restart, freeze, clock error), probes by symbol name, and *branch*:
a whole world is forked at any instant, so many futures are tried from one interesting state without replaying the past.

**realtime** (any python-can interface). Wall-clock time. Nodes are programs on a virtual bus, containers, or boards.
Bus faults that need a device in the line are declared only when such a device is configured. This engine carries the
bench and the mixed bench, and the same engine on a virtual bus tests it without hardware.

**renode** (an emulator that takes time grants). The real STM32 images of CVC, FZC and RZC in simulated time, slower
than real time, without faults and branching. The other ECUs are frames of a recorded `sil` run and do not react.

**replay**. A recorded run as an engine: new judges and new views can be applied to old data.

A further engine attaches by name through the registry. Running one scenario on two engines and comparing the results
is the check of the engines themselves.

## 6. Worlds: software, bench, mixed, multi-target

Every node has a binding: `model`, `software`, `emulated` or `real`. The world manifest is the only place that says so.

| World | CVC, FZC, RZC | SC | BCM, ICU, TCU | Plant | Clock |
|---|---|---|---|---|---|
| `sil` | software | software | software | vehicle | simulated |
| `sil-godot` | software | software | software | godot | simulated |
| `target-image` | emulated, the real images | recorded frames | recorded frames | vehicle, relay stated closed | simulated |
| `sil-realtime` | software on a virtual bus | software | software | vehicle | wall clock |
| `bench-mixed` | any subset real | software or real | software | vehicle or godot | wall clock |
| `bench` | real | real | software | vehicle, or none with real actuators | wall clock |

*Multi-target* means two things, and both are worlds: one system whose ECUs sit on different processors at the same
time (STM32G4, STM32F4, TMS570, POSIX), and the same ECU on two targets in two worlds that run the same scenario and
are compared. `xil/targets` holds one entry per board type and a local, ignored file for serial numbers and ports.

## 7. Physics

A plant steps with a fixed period (10 ms) on the world's clock: it gets actuator values, returns sensor values, and
publishes its true state on a channel no ECU can see. Judges compare that truth with what the ECUs claim.

- **vehicle**: longitudinal vehicle motion with mass, drag, rolling resistance and grade; motor and thermal model;
  battery; steering and brake actuators; distance to an obstacle. Seeded, no host time.
- **godot**: the same contract served by a Godot process, headless or with a window. The physics step waits for the
  world, so simulation speed is free and the scene can be watched while it is explored. Godot connects out to the
  world; the message carries a sequence number, and a lost step is an error, not a stale value.

Motor power comes from the RZC's PWM **and** the SC's relay output. If the SC opens the relay the car really loses
drive, whatever the CVC asks for.

## 8. Scenario and judges

A scenario (`xil.scenario/1`) is a list of timed actions plus expectations. Actions are named by what happens in the
world, not by how a tool does it: `driver.pedal`, `env.obstacle`, `plant.overcurrent`, `bus.corrupt`, `node.freeze`.
The reader is strict. The identity of a scenario is the hash of what it does.

Judges are of two kinds. **Standing rules** watch every run: vehicle state changes only along the transition table; no
drive output in a safe state; reaction within the fault tolerant time; end-to-end counters and checksums correct; cycle
times within tolerance; no node ends by itself; ECU claims agree with the physical truth. **Expectations** belong to one
scenario. The transition table is extracted from `Swc_VehicleState.c`, not copied. Fault tolerant times come from
`docs/safety/concept/safety-goals.md`, the approved concept; where other documents disagree the rule file records the
conflict for the safety owner.

## 9. The exploration loop

1. Take a parent from the corpus, preferring those that recently led to something new.
2. Mutate it: move, add, drop or repeat an action, push a value to a boundary, combine two parents, or branch from a
   stored state of the world.
3. Run it. In simulated time each CPU core runs its own world.
4. Extract features: state changes, state with active fault, fault codes, relay and mode of the SC, reaction-time
   classes, signal ranges, and optionally executed code edges. A run with a new feature joins the corpus.
5. A failed verdict goes to triage. Equal signatures are one finding. The shrinker removes actions and rounds values
   until nothing more can go.
6. The finding is stored with its trace and its command, and is offered as a regression scenario.
7. When a bench is attached, findings and the most diverse corpus entries are queued for it. A different outcome on the
   bench is a finding about the model.

In simulated time only the scenario of a passing run is kept, because the run can be repeated exactly. Runs on
wall-clock time always keep their full trace.

## 10. Monitoring

The run store is the source of truth. Two views read from it and from live worlds:

- **Console** (`python -m xil console`): campaign progress, coverage, findings, a live world with its state, signals
  and vehicle picture, and replay of any stored run. It shows recorded and decoded values only and computes none.
- **Telemetry**: the campaign publishes to the existing broker under `taktflow/xil/<world>/...`. The world's name is in
  the topic, which separates software from bench data. The existing Grafana stack gets one more dashboard.

## 11. Decisions

| # | Decision | Why | Rejected |
|---|---|---|---|
| D1 | Lockstep by a preload library under unmodified programs | same binaries as the containers; no firmware change; proven (section 12) | a second POSIX platform layer: a new variant of the code under test |
| D2 | A small engine of our own in this repository | public, runs on hosted CI, 6 to 9 times real time per core, supports branching | containers with wall-clock scaling: not reproducible, no production timing. A general SIL framework measured on the same seven programs reached 0.5 to 0.8 times real time; it can attach as a second engine for cross-checks |
| D3 | Parallelism by worlds, one CPU per world | cross-CPU wake-ups cost more than the ECU code | threads inside a world |
| D4 | Probes by symbol, XCP for the same names on hardware | one name for one value in every world | test-only outputs in the firmware |
| D5 | Behaviour features first, code edges as an option | states and reactions are what the safety concept talks about | line coverage as the target |
| D6 | Godot as a plant behind the plant contract | the physics can be swapped without touching a scenario | Godot as a special bridge with its own message layout |
| D7 | Legacy scenarios are imported, their runners stay until parity is shown | the 58 existing scenarios are knowledge | deleting the runners now |

## 12. Measurements behind the decisions

One Linux virtual machine with 24 logical CPUs, all seven ECU programs built from `main` (Safety Controller with the
two repairs of G4), constant sensor values, bus model at 500 kbit/s:

| Question | Result |
|---|---|
| Are runs repeatable? | 40 of 40 runs of 12 s with an identical hash over every frame, sender and time, on 20 CPUs in parallel |
| What broke it at first? | fault memory in `/tmp`, shared by runs: the fault counter grew from run to run. The engine gives every node its own folder |
| How fast? | one world 8 to 9 times real time; twelve worlds together 63 times real time |
| Without one CPU per world? | 0.9 times real time |
| Does production timing work? | yes: with the target configuration of CVC, FZC and SC the vehicle reaches RUN at 5.0 s and stays there for the 40 s tested, six identical runs |
| Bus load | 22 percent of 500 kbit/s |

These are results of a prototype. The engine's own tests replace them.

## 13. Limits

- Computation takes no simulated time in lockstep. Execution time, stack use and interrupt behaviour are the
  bench's business.
- The bus model has frame times and arbitration, no bit errors and no stuffing.
- The microcontroller drivers are not in the software worlds. The STM32G4 ADC, SPI and PWM drivers are stubs today, so
  a bench run proves CAN, timing and the operating system, not the sensor circuits.
- The bench build switches off several fault reactions (`PLATFORM_HIL`). Until that is removed, bench verdicts on
  those reactions are not applicable.
- A finding is a statement about code, model or rule. Triage decides which of the three is wrong.
