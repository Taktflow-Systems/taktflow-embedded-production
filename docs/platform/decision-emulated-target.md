# Decision: an emulated target (XP-65)

## Recommendation

**Yes. Add Renode as a small "target image" world for CVC, FZC and RZC. Do not put it in the exploration campaign.**

- The real STM32G474 image of the CVC builds, boots in Renode 1.17.1, runs its periodic tasks, sends its heartbeat
  and answers a diagnostic request. No firmware change was needed.
- It catches what the POSIX programs cannot: compiler, start-up code, linker script, vendor HAL, the FDCAN register
  driver, interrupts and the tick.
- It is slow next to lockstep (about 8 to 9 times real time for the seven POSIX programs, `ARCHITECTURE.md`
  section 12; 0.1 to 2 times here for one emulated ECU), so it suits a few fixed scenarios, not exploration.
- TMS570 (Safety Controller): **no**. No emulator with a DCAN model was found.

## Microcontrollers and emulators

| ECU | MCU | CAN | Renode 1.17.1 | QEMU 8.2.2 |
|---|---|---|---|---|
| CVC, FZC, RZC | STM32G474RE (`Makefile.stm32`) | FDCAN1 | Model for the L5 variant only, used here for G4 (works for what was tried) | No STM32G4 machine |
| RZC, second port | STM32F413ZH (`Makefile.stm32f4`) | bxCAN1 | bxCAN model `CAN.STMCAN` in `stm32f4.repl`; not tried | STM32F4 boards exist, **CAN is listed as missing** |
| SC | TMS570LC4357 (`Makefile.tms570`) | DCAN1 | No TMS570 platform or DCAN model in the package | No TMS570 machine |
| BCM, ICU, TCU | none: no microcontroller build in the repository | | | |

Sources:

- QEMU STM32 documentation (CAN under "Missing devices"): <https://www.qemu.org/docs/master/system/arm/stm32.html>
- Renode FDCAN model (accepts only the L5 series; loopback bit `LBCK` is not implemented):
  <https://github.com/renode/renode-infrastructure/blob/master/src/Emulator/Peripherals/Peripherals/CAN/STM32_FDCAN.cs>
- Renode platform files, read in the 1.17.1 package: `platforms/cpus/stm32f4.repl`, `stm32l552.repl`. There is no
  STM32G4 and no TMS570 file.

## What is needed to build the image

`reports/drive-chain.md` says that the image cannot be linked because the HAL sources are not in the repository.
That is true for the repository, but not for the computer used here:

- `arm-none-eabi-gcc` 13.2 (Linux) and 13.3 (Windows) are installed.
- The STM32CubeG4 package (1.6.2 and 1.6.3) and STM32CubeF4 1.28.3 from STM32CubeMX are installed.

Build used: firmware copied out of the tree, `Drivers/STM32G4xx_HAL_Driver`, `Drivers/CMSIS` (`Include` and
`Device/ST/STM32G4xx/Include`) and `Drivers/BSP/STM32G4xx_Nucleo` of package 1.6.3 copied to
`firmware/ecu/cvc/cfg/Drivers/`, then:

```
make -f firmware/platform/stm32/Makefile.stm32 TARGET=cvc    # also fzc, rzc
```

All three end with 0, with `-Werror` for all sources. CVC: text 39596, data 160, bss 7664 bytes (commit 875e724b).
The `.ioc` file names package 1.6.2; 1.6.3 was used.

The F413 port was not built: its CubeMX project (`firmware/ecu/rzc_f4/`: linker script, start-up file,
configuration header, interrupt file) is not in the repository.

## What ran

Image of commit 875e724b, 10 s of virtual time, one ECU alone on the bus:

| Observation | Result |
|---|---|
| CVC heartbeat `0x010` | every 50.0 ms from 0.65 s |
| `0x001`, `0x100` to `0x103` | every 10.0 ms from 0.61 s |
| `0x350` | every 100.0 ms from 0.70 s |
| Request `02 3E 00` on `0x7E0` at 1.000 s | `02 7E 00` on `0x7E8` at 1.001 s |
| FZC image, 3 s | heartbeat `0x011` every 50 ms from 0.65 s |
| RZC image, 3 s | heartbeat `0x012` every 50 ms from 0.10 s, with one gap of 550 ms |
| Two equal runs, 30 s | 15577 frames, equal times and bytes |

"Scheduler" means the tick loop in `main.c` of the default build. The OSEK kernel build (`OSEK=1`) was not tried.

**One defect of the model changes the behaviour.** The CVC self test sends a frame in FDCAN internal loopback. The
model has no loopback: the frame (`0x7FF`) goes to the bus, the test times out after 100 ms and the CVC reports
`SELF_TEST_FAIL`. Its `0x100` frame then shows mode 5 (SHUTDOWN). As a check, the test script gave frame `0x7FF`
back to the controller: the CVC reported `SELF_TEST_PASS` and stayed in mode 0 (INIT), waiting for the other ECUs.
That echo is a probe, not a solution. The FZC and RZC images also put `0x7FF` on the bus.

## Speed

One Windows computer that was also running other builds, one CVC image, AdvanceImmediately on, CPU set to
170 million instructions per second. The 30 s and time grant figures are from an image of the working tree on
2026-12-25 before commit 875e724b.

| Way of running | Virtual time / wall time |
|---|---|
| Free run, quantum 0.1 ms, 30 s | 0.7 to 0.9 |
| Free run, quantum 1 ms, 30 s | 1.7 to 1.9 |
| Free run, quantum 1 ms, 10 s, image 875e724b | 1.3 |
| Grants of 10 ms from a script inside Renode (4.9 ms each) | 2.0 |
| Grants of 1 ms (1.5 ms each) | 0.68 |
| Grants of 0.1 ms (0.8 ms each) | 0.13 |
| Grants typed into the Renode console from outside (56 to 95 ms each) | 0.01 to 0.18, unusable |

Quantum 0.1 ms and 1 ms gave the same frames and bytes; send times differed by at most 0.3 ms.

This is not target timing. Renode executes a fixed number of instructions per virtual second. It says nothing about
execution time, processor load or interrupt latency.

## Joining the lockstep contract

Virtual time in Renode is granted and reproducible
(<https://renode.readthedocs.io/en/latest/advanced/time_framework.html>), so an emulated ECU can be a lockstep node.

| `Engine` call | Renode side | Tried |
|---|---|---|
| `advance(until_us)` | run for the difference; collect sent frames with their virtual time | yes, from inside Renode |
| `send(bus, id, data)` | hand the frame to `fdcan1`; bus timing and faults stay in our bus model | yes |
| `probe(key)` | read memory at the symbol address | no |
| `apply(node.kill, restart)` | stop or reset the machine | no |
| `branch`, `edges` | do not declare them | no |

- **Link.** Renode 1.17.1 has an external control protocol with "run for" and CAN send and receive
  (`tools/external_control_client` in the package). This is the right link. It was not started here: Renode's
  socket server class listens on all interfaces
  (<https://github.com/renode/renode-infrastructure/blob/master/src/Emulator/Main/Utilities/SocketServerProvider.cs>),
  which can open a Windows firewall dialog.
- **Other link.** A SocketCAN bridge to `vcan` for the `realtime` engine works on Linux only
  (<https://renode.readthedocs.io/en/latest/host-integration/can.html>).
- **Contract.** `xil/world.py` refuses an emulated node in simulated time, and principle 8 of `ARCHITECTURE.md`
  says the same. For an emulator that takes time grants this can be relaxed. That is an architecture decision.
- **Grant size.** A frame reaches the ECU at the next grant. 1 ms grants add up to 1 ms of delay and run slower
  than real time here; exact frame times need grants near 0.1 ms and run at about an eighth of real time.

## What blocks a full world, and the next step

| Blocker | Effect | Work |
|---|---|---|
| FDCAN model has no internal loopback | CVC self test fails | small change in the model (C#), to be sent upstream |
| Model is declared for L5, not G4 | only transmit, receive by polling and filter set-up were exercised | compare with the G4 reference manual while adding loopback |
| No Linux Renode here | the Linux lockstep engine cannot host it | install the Linux package of 1.17.1 |
| HAL not in the repository | CI cannot build the image | give the build the package path; do not commit vendor files without a licence check |
| No models used for clock tree, ADC, SPI, PWM, SYSCFG, EXTI, DWT | these drivers are not tested | add only when a scenario needs them |

**Smallest next step** (no firmware change, nothing to install on Windows):

1. Put the board files below under `xil/targets/` and add the loopback to the model.
2. Add one test that builds nothing: given an ELF and a Renode path, boot the CVC, require `SELF_TEST_PASS`, the
   50 ms heartbeat and the `0x7E8` answer; skip when either is missing.

That is about four files and a few hundred lines. The lockstep adapter is a second, larger step: Linux Renode, a
client for the control protocol and a mixed engine that drives both kinds of nodes.

## Board files used for the evidence

Kept outside the repository during this decision. Platform description (`g474.repl`):

```
flash: Memory.MappedMemory @ sysbus 0x08000000
    size: 0x80000
sram: Memory.MappedMemory @ sysbus 0x20000000
    size: 0x20000
nvic: IRQControllers.NVIC @ sysbus 0xE000E000
    priorityMask: 0xF0
    systickFrequency: 170000000
    IRQ -> cpu@0
cpu: CPU.CortexM @ sysbus
    cpuType: "cortex-m4f"
    nvic: nvic
rcc: Python.PythonPeripheral @ sysbus 0x40021000
    size: 0x400
    initable: true
    filename: "<absolute path>/rcc.py"
pwr: Memory.ArrayMemory @ sysbus 0x40007000
    size: 0x400
flashRegs: Memory.ArrayMemory @ sysbus 0x40022000
    size: 0x400
gpioPortA: GPIOPort.STM32_GPIOPort @ sysbus <0x48000000, +0x400>
    numberOfAFs: 16
gpioPortB: GPIOPort.STM32_GPIOPort @ sysbus <0x48000400, +0x400>
    numberOfAFs: 16
gpioPortC: GPIOPort.STM32_GPIOPort @ sysbus <0x48000800, +0x400>
    numberOfAFs: 16
usart2: UART.STM32F7_USART @ sysbus 0x40004400
    frequency: 170000000
    IRQ -> nvic@38
i2c1: I2C.STM32F7_I2C @ sysbus 0x40005400
    EventInterrupt -> nvic@31
    ErrorInterrupt -> nvic@32
fdcanRAM: Memory.ArrayMemory @ sysbus 0x4000A400
    size: 0x400
fdcan1: CAN.STM32_FDCAN @ sysbus 0x40006400
    series: .L5
    messageRam: fdcanRAM
    Int0 -> nvic@21
    Int1 -> nvic@22
```

Clock controller stand-in (`rcc.py`): every "on" bit reads back as "ready".

```python
if request.IsInit:
    regs = {0x00: 0x500}
elif request.IsWrite:
    regs[request.Offset] = request.Value
elif request.IsRead:
    v = regs.get(request.Offset, 0)
    if request.Offset == 0x00:
        for on, rdy in ((8, 10), (16, 17), (24, 25)):
            v = (v & ~(1 << rdy)) | (((v >> on) & 1) << rdy)
    elif request.Offset == 0x08:
        v = (v & ~0xC) | ((v & 3) << 2)
    elif request.Offset in (0x90, 0x94, 0x98):
        v = (v & ~2) | ((v & 1) << 1)
    request.Value = v
```

Monitor commands:

```
mach create "ecu"
machine LoadPlatformDescription @g474.repl
sysbus LoadELF @cvc.elf
cpu PerformanceInMips 170
emulation SetGlobalQuantum "0.001"
emulation SetGlobalAdvanceImmediately true
emulation CreateCANHub "hub"
connector Connect sysbus.fdcan1 hub
emulation RunFor "10"
```

Frames were recorded from the `FrameSent` event of `fdcan1` and injected with its `OnFrameReceived` method.
