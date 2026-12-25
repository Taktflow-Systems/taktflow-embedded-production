# Godot as a plant

The plant kind `godot` moves the car in the vehicle simulation (repository `taktflow-vehicle-sim`) instead of in the
Python motion equation. It steps in lockstep: one 10 ms plant period is one physics tick. The protocol is
`xil.plant/1`, described in that repository in `docs/lockstep-protocol.md`; it needs the simulator with the lockstep
link (`godot/scripts/xil_link.gd`).

## What comes from where

| Part | Computed by |
|---|---|
| Motor torque and current, relay, servos, motor temperature, battery, sensor noise, stimuli | `VehiclePlant` (Python) |
| Speed, position, pose, grade and brake effect, obstacle distance | rigid body and ray cast in Godot |

There is one motor model, not two: the Python plant says what the hardware does, Godot says how the body moves. The
names of actuators, sensors, truth and stimuli are those of `VehiclePlant`, so a scenario does not change. Truth
adds `x`, `y`, `z` and `yaw`. The body has the mass of the plant's parameters (20 kg), in the shape of the
simulator's car. `obstacle_m` is what the ray sees (up to 100 m), also objects of the scene itself.

On a flat road speed and position agree with the Python plant within 0.02 m/s and 0.05 m (tested). `plant.stall`
stops the body with a strong brake within a few ticks, not at once.

## Set up

- Godot 4.6, the console program. `XIL_GODOT` names it (or the option `command`, a list).
- The folder `godot/` of the simulator: option `project` (relative to the world file) or `XIL_GODOT_PROJECT`.

```
world file: xil/profiles/zonal_vehicle/worlds/sil-godot.yaml
```

Options of the plant: `command`, `project`, `host` (127.0.0.1), `port` (0: a free one), `window`, `timeout_s` (10),
`start`, `connect_timeout_s` (60 s, or 600 s with `start: false`), `car`, `traffic`, `model`, `model_options`
(parameters of `VehiclePlant`).

The plant opens the server, Godot connects out to it; Godot listens on nothing. Every `reset` starts a new Godot, so
runs start from the same state. A wrong or missing step number, an answer later than `timeout_s`, a closed
connection or a physics tick counter that did not grow by one raises `PlantLinkError` and ends the run.

`window: true` leaves out `--headless`; the display then limits the speed to its frame rate.

## World in WSL, Godot in Windows

The lockstep engine needs Linux. To use a Godot in Windows, copy the world file and set
`options: {start: false, port: 7400}`. At each run the plant prints

```
start the simulator: <godot> --headless --path <vehicle-sim>/godot --fixed-fps 100 -- --xil=127.0.0.1:7400 --seed=1 --car=0 --no-traffic
```

Start that command in Windows with the console program and the Windows path of `godot/`. A server in WSL is
reachable from Windows at `127.0.0.1`. One start serves one run; the plant waits for the next one at the next
`reset`.

## Tests

```
timeout 300 python -m pytest xil/tests/test_godot_plant.py
```

The protocol tests use a fake simulator and run everywhere. The tests with a real headless Godot run when
`XIL_GODOT` and `XIL_GODOT_PROJECT` are set.

On a desktop PC a headless run makes about 15 simulated seconds per second (1500 to 2000 ticks per second), the
start of Godot (about 1 s) not counted.
