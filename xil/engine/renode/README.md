# Engine "renode": the STM32G474 images in an emulator

World: `xil/profiles/zonal_vehicle/worlds/target-image.yaml`. Board and CAN model: `xil/targets/stm32g474/`.

## Environment

| Variable | Content |
|---|---|
| `XIL_RENODE` | Renode 1.17.1: the executable or its folder |
| `XIL_IMAGES` | folder with `cvc.elf`, `fzc.elf`, `rzc.elf` |
| `XIL_STANDIN_RUN` | folder of one stored run of world `sil`; its frames of SC, BCM, ICU and TCU are replayed |

Record the stand-in run on Linux:

```bash
python -m xil run xil/profiles/zonal_vehicle/scenarios/basic/start-and-idle.yaml \
  --world xil/profiles/zonal_vehicle/worlds/sil.yaml --store <store>
# XIL_STANDIN_RUN is the folder <store>/runs/<run id>
```

## Building the images

Needs `arm-none-eabi-gcc` (13.2 and 13.3 were used) and the STM32CubeG4 package 1.6.3. The HAL sources are not part
of this repository and must not be committed. Build in a copy of the tree:

```bash
tar cf - firmware | tar xf - -C <copy>
D=<copy>/firmware/ecu/cvc/cfg/Drivers
P=<STM32Cube_FW_G4>/Drivers
mkdir -p $D/CMSIS/Device/ST/STM32G4xx $D/BSP
cp -r $P/STM32G4xx_HAL_Driver $D/
cp -r $P/CMSIS/Include $D/CMSIS/
cp -r $P/CMSIS/Device/ST/STM32G4xx/Include $D/CMSIS/Device/ST/STM32G4xx/
cp -r $P/BSP/STM32G4xx_Nucleo $D/BSP/
cd <copy>
make -f firmware/platform/stm32/Makefile.stm32 TARGET=cvc    # also fzc, rzc
# result: build/stm32/<ecu>/<ecu>.elf
```

## How it works

- One Renode process, one machine per image, serial execution, seed 1. Time passes only inside a grant
  (`grant_us`, 1000 by default).
- The script `inside.py` connects to a socket on 127.0.0.1 that the engine opens. Nothing listens on a network
  address, so no firewall question appears.
- The images are not connected to a Renode CAN hub. Their frames go through the bus model in `bus.py` (frame times
  and arbitration at 500 kbit/s) and are handed to the other images at the next grid instant, also when a plant or
  scenario step stops the emulator in between.
- The send instant of an image moves by some 50 us between equal runs. It is rounded up to a grid of one grant, half a
  grant off the millisecond ticks. So a frame of an image is up to one grant late on the bus, and up to two at the
  receiver. A send instant that falls right on a grid line can still make two runs differ, so the engine says that
  its runs are not reproducible: a difference is no finding, and `compare` aligns the runs in time.
- The nodes without an image and the values stated in `constants` are made up. A verdict that does not come out the
  same without them is `not_applicable`; truth of the plant counts as made up when any probe is stated. For checks
  that pass on absence see "Stand-ins and absence checks" in `xil/README.md`.
- When a scenario is longer than the recorded run, a log event `stand_in: ended` marks where the stand-ins go silent.
- The images and the board files are copied into the temporary folder, so spaces in paths are safe: the monitor
  gets names without a folder (it ends a path at a space); only the quoted path in `board.repl` is absolute.
- Probes read the memory of a machine at the address of the symbol. A value an image does not have must be stated in
  the world file (`constants`).

## Speed

Three images, 1 ms grants: 12 s of virtual time in 70 to 110 s on a shared Windows computer (about 0.15 times real time).

## Not there

Bus and node faults, `branch`, `edges`, datagrams. Sensors: the STM32 ADC, SPI and PWM drivers are stubs.
Clock tree, ADC, SPI, PWM, SYSCFG, EXTI and DWT are not modelled. This is not target timing: Renode runs a fixed
number of instructions per virtual second. Linux has not been tried.
