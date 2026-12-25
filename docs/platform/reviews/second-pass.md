# Second independent review (XP-70): review fixes and the Renode engine

Reviewed at HEAD `922232ec`: `dbb715d5`, `59f6ee0f`, `1ca97df8` against `docs/safety` and the Answer column of
`firmware-xp01-xp02-xp05.md`; `xil/engine/renode`, `xil/targets/stm32g474`, `virtual_bindings` in `xil/world.py`.

## Verdicts

| Part | Verdict |
|---|---|
| (a) Firmware fixes | **Accept with fixes.** The latches, the watchdog gate, E2E discard, encoder timing and current conversion hold in the unit mutations. S1 is a new defect, S2 is a gap in a fix reported as done, S3 is a fail-open E2E default. |
| (b) Renode engine | **Accept with fixes.** It is a startup and message-flow check of three images. Its verdicts about replayed ECUs prove nothing (S5). |

## Findings

| Id | Severity | Where | Concrete failure | Proposed fix |
|---|---|---|---|---|
| S1 | major, new | `firmware/bsw/include/Main_Tick.h:13`; `cvc/src/main.c:632`, `fzc/src/main.c:641`, `rzc/src/main.c:563` | After one stall of the super loop, the 1 ms task drops the lost time (backlog limit 10 ms) but the 100 ms block replays it (limit 1 s). `WdgM_MainFunction` then runs several times back to back with no checkpoints. Harness with the real `WdgM.c` and `Main_Tick.h` (one 10 ms entity, tolerance 3): a stall of 400 to 800 ms leaves the entity EXPIRED for good and the watchdog is not fed again. With the old `last = now` the same stall stays OK. | Do not replay supervision cycles: `last_100ms_us` takes `now` when more than one period late, or give `Main_TickAdvance` a limit in periods per block. Test the loop with a stall. |
| S2 | major | `model/ecu_sidecar.yaml:150`, `cvc/cfg/Rte_Cfg_Cvc.c:261,265`; `tools/arxmlgen/tests/test_com_generator.py:319` | R6 was fixed for FZC and RZC only. On the CVC `Can_MainFunction_BusOff` has priority 1 and `Swc_CanMonitor_MainFunction` 5. Bus-off is detected after the monitor ran; `CanSM` (L1 10 ms, main loop) restarts the controller before the monitor runs again, and the restart clears the POSIX bus-off flag. The "immediate" bus-off reaction of SWR-CVC-024 does not happen. By reading, not run. | Raise the CVC priority above the monitor and add `cvc` to the generator test. |
| S3 | major | `bsw/services/Com/src/Com.c:481`; `rzc/cfg/Com_Cfg_Rzc.c:465` (same on FZC) | Three failed E2E checks write 0 to every RTE slot of the PDU, also `ESTOP_BROADCAST_ACTIVE`. An active E-stop reads as released on RZC and FZC while the corruption lasts, and the deadline path does not restore it. `Swc_Motor` has no E-stop latch, so only the torque value and vehicle state then hold the motor. Before the change the same happened after about 10 errors; it is now 3. By reading. | The safe default of an E-stop is "active": hold the last value or set 1 for this PDU (per signal default in the generator). Test: E-stop active, then three corrupted frames. |
| S4 | major | tests of CVC, FZC brake and steering, `Com`, ECU mains | These fixes can be removed and the named unit tests still pass: CVC monitor arm timeout (`Swc_CanMonitor.c:106`; without it a CVC that never hears a peer never reports silence); CVC monitor bus-off input (`:119`); brake and steering immediate reaction to E2E_FAIL (`Swc_Brake.c:220`, `Swc_Steering.c:348`, TSR-024); 1 ms catch-up `while` in CVC, FZC, RZC `main.c`; `Main_TickAdvance` for the 100 ms block in the same three; `Main_TickRunMs` in BCM (`bcm_main.c:257`). ICU and TCU have no main test, so the F16 answer is unguarded. | One test per item. The main loops need a test that drives the loop with a fake tick. |
| S5 | major | `xil/profiles/zonal_vehicle/worlds/target-image.yaml:33`, `xil/engine/renode/__init__.py:88` | SC, BCM, ICU and TCU are frames replayed by time, and the relay is the constant `gio_pin_state: 1`. An SC kill cannot happen, so relay rules (for example brake with open relay) pass by construction, and `node_alive` passes for nodes that do not run. The verdicts do not say so; only the manifest bindings and a log event do. | Mark verdicts that need a stand-in as not applicable or inconclusive. |
| S6 | minor | `Com.c:825` (F8), `Com.c:444`, `Com.c` timeout path (E2E_FAIL quality kept) | All three can be removed and `test_Com_asild` still passes (34 of 34). The F8 answer says `test_Com_E2E_bad_frames_do_not_restart_deadline` runs inside the start-up delay; it does not notice the removal of that fix. | A test that receives one frame inside the start-up delay, then silence; one for the first frame with a counter offset. |
| S7 | minor | `xil/world.py:172,229`; `xil/engine/renode/README.md:50` | Every renode run is stored as `reproducible: true` because the engine says `clock.virtual`, while the README says two equal runs can differ. A campaign records that as a product finding `not_reproducible`, and `compare` turns time alignment off. | Let the engine say whether it is reproducible; renode says no, or records a send instant near a grid line. |
| S8 | minor | `xil/engine/renode/__init__.py:132,139` | Frames are handed to the images at the end of a grant, and a plant step or scenario step shortens grants. A frame's receive time therefore depends on where the harness stops. Runs with different step times are not comparable at the millisecond. By reading. | Deliver only at grid instants. |
| S9 | minor | `xil/engine/renode/__init__.py:139` | A scenario longer than the recorded stand-in run: SC, BCM, ICU and TCU go silent without any note (`silent` is set only when a node has no frame at all). | Refuse, or log the instant the recording ends. |
| S10 | minor, not tried | `xil/engine/renode/link.py:59,83-90` | Paths go unescaped into Renode monitor `@` arguments. A space in the repository, image or temp path (a user name with a space) breaks the start. | Escape spaces, or copy to the temp folder and use relative names; test with such a path. |
| S11 | minor | `xil/targets/stm32g474/STM32_FDCAN_Loopback.cs:8` | The header points to `licenses/MIT.txt`, which is not in the repository. MIT asks that the permission notice travels with copies; this is a public repository. The copyright line and origin are present. | Add the MIT text at that path or inside the file. |
| S12 | minor | `rzc/src/Swc_RzcSafety.c:97`, `fzc/src/Swc_FzcCanMonitor.c`, `cvc/src/Swc_CanMonitor.c` | Arming without a frame is 1 s on RZC, 2 s on CVC, 5 s on FZC. Peers send after 500 ms, so an RZC that boots about 0.5 s before all peers latches the motor off until power cycle. No requirement gives these times. | Safety owner sets one start-up time; record it. |

## Unit mutations that were noticed

SC intact-frame reference and bus-heard rule; `Com` three-failure limit; motor E2E_FAIL shortcut and both battery
disable levels; FZC monitor first-frame rule; watchdog gate in FZC and RZC; RZC arming; zero-current offset; clipped
current reading; encoder divider of the sensor feeder; `Can` bus-off re-arm.

## Not checked

- No `xil` world or scenario was run; the survivors in S4 and S6 were checked against the named unit tests only.
- No Renode run, no image build, no STM32 or TMS570 build, no ThreadX or OSEK timing, no MISRA or WCET.
- The C# CAN model was not reviewed line by line, nor compared with upstream commit `137582f`.
- `rcc.py`, `board.repl` against the reference manual; `elf.py`; the recorded stand-in run format.
- TCU, ICU and BCM software behaviour at their new periods (timers that count ticks).
- The open items R2, R9 and R11 of `drive-chain.md` were taken as known.
- Harness and mutation scripts are outside the repository (session temp folder `review2`, `~/.cache/xil/review2`).
