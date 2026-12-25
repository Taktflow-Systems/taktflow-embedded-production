# Godot as a plant

The plant kind `godot` moves the car in the vehicle simulation (repository `taktflow-vehicle-sim`) instead of in the
Python motion equation. It steps in lockstep: one 10 ms plant period is one physics tick. The protocol is
`xil.plant/1`, described in that repository in `docs/lockstep-protocol.md`; it needs the simulator with the lockstep
link (`godot/scripts/xil_link.gd`).

## What comes from where

`GodotPlant` (`xil/plant/godot.py`) is the lockstep link and knows no vehicle. The drive model comes from the profile:
`GodotVehicle` (`xil/profiles/zonal_vehicle/godot.py`), named by the option `model`. It builds on `VehiclePlant`.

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

Options of the plant: `model` (needed, `module:Class`), `model_options` (for this model: parameters of
`VehiclePlant`), `command`, `project`, `host` (empty: 127.0.0.1, searched as below in WSL), `port` (0: a free one),
`window`, `timeout_s` (10), `start`, `connect_timeout_s` (60 s, or 600 s with `start: false`), `car`, `traffic`.

The plant opens the server, Godot connects out to it; Godot listens on nothing. Every `reset` starts a new Godot, so
runs start from the same state. A wrong or missing step number, an answer later than `timeout_s`, a closed
connection or a physics tick counter that did not grow by one raises `PlantLinkError` and ends the run.

`window: true` leaves out `--headless`; the display then limits the speed to its frame rate.

## World in WSL, Godot in Windows

The lockstep engine needs Linux. The plant in WSL starts a Godot in Windows itself. Name the console program, as a
Windows path or as its `/mnt/...` path, and the folder:

```
export XIL_GODOT=C:/<godot-folder>/Godot_v4.6.1-stable_win64_console.exe
export XIL_GODOT_PROJECT=/mnt/<drive>/<vehicle-sim>/godot
python -m xil run xil/profiles/zonal_vehicle/scenarios/basic/drive-and-coast.yaml --world xil/profiles/zonal_vehicle/worlds/sil-godot.yaml
```

- A program that ends in `.exe` gets Windows paths (`wslpath`).
- Address: the plant listens on 127.0.0.1 first (localhost forwarding or mirrored networking). If the simulator does
  not connect, it listens on the address of WSL on its default route, read at run time. The address that answered is
  tried first at the next reset. The option `host` sets one address and turns the search off.
- Godot runs headless and opens no window. It uses the console of the caller, so a background job starts WSL hidden.

With `start: false` and `port: 7400` the plant only waits and prints the command:

```
start the simulator: <godot> --headless --path <vehicle-sim>/godot --fixed-fps 100 -- --xil=127.0.0.1:7400 --seed=1 --car=0 --no-traffic
```

One start serves one run; the plant waits for the next one at the next `reset`.

## The world with the ECU programs

Run on 2026-12-25: platform in WSL (NAT networking, 127.0.0.1 answered), Godot 4.6.1 headless in Windows, each
scenario twice.

| Scenario | Trace hash (both runs) | Top speed | End position |
|---|---|---|---|
| start-and-idle | `7e642a7c35572a2875a1e4bce6c354a0` | 0 m/s | 0 m |
| drive-and-coast | `2e152ea6a8c8b3108029e55779602546` | 1.19 m/s | 9.05 m |

The recorded streams of the two runs of a scenario were equal. The hashes belong to the ECU programs and the
platform of that day. Runs with
`window: true` (900 steps, twice, on a hidden desktop, window 1038 by 614) gave the values of the headless run bit for bit,
in 9 to 19 s instead of 3 s.

## Tests

```
timeout 300 python -m pytest xil/tests/test_godot_plant.py
```

The tests of the protocol, the vehicle model and the start from WSL use fakes and run everywhere. The tests with a real headless Godot run when
`XIL_GODOT` and `XIL_GODOT_PROJECT` are set.

On a desktop PC a headless run makes about 15 simulated seconds per second (1500 to 2000 ticks per second), the
start of Godot (about 1 s) not counted.
