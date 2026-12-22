# Line-trace demo: Rust on QEMU RX drives a MuJoCo TurtleBot3

A Rust program on the RX in QEMU traces a line with the TurtleBot3 Burger
of [hakoniwa-mujoco-robots](https://github.com/hakoniwalab/hakoniwa-mujoco-robots)
(MIT). The course is an oval of black tape on a white floor, shown in the
MuJoCo viewer.

```
QEMU (RX62N, Rust guest) --RX/actuator--> bridge --TB3/hako_cmd_game--> tb3_sim (MuJoCo)
                         <--RX/sensor----        <--TB3/base_link_pos--
```

| Part | Where | What it does |
| --- | --- | --- |
| `guests/rx-linetrace` | QEMU RX | An async task on rx-rt's executor. Each 10 ms step: reads the line sensor (0 black .. 100 white), PD control on the tape's outer edge, writes forward speed and turn rate |
| `demos/linetrace/bridge.c` | host | Computes the downward line sensor from the TB3 pose and the course; turns the guest's command into the gamepad PDU tb3_sim reads; runs the conductor |
| `demos/linetrace/course.py` | host | The course: generates the MuJoCo world (TB3 Burger + tape) |
| tb3_sim | host | hakoniwa-mujoco-robots' TB3 simulator and viewer, unmodified |

The line sensor is computed, not rendered: tb3_sim's camera could see the
tape, but a 320x240 image does not fit the 256-byte PDU window and costs
rendering time.

## The guest

`guests/rx-linetrace` runs on rx-rt (CDEF-inc/rx-rust): its reset
handler, vector tables and `link.x`, and its embassy executor (feature
`executor`). The control loop is one `async` task:

```rust
loop {
    next_step(&mut step).await;   // sleeps until the device's STEP changes
    // read IN[0], PD control, write OUT[0..3]
}
```

The hakoniwa-asset device has no interrupt line, so CMT0 interrupts every
1 ms; its handler reads STEP and wakes the task when it has changed.
While no task is ready the executor sleeps in `wait`, and QEMU's CPU
thread is idle. OUT[2] reports the CMT0 ticks between two steps (10) and
OUT[3] the steps handled; the bridge logs both.

The rx-hal crates (rx72-hal, rx74-hal) are for the RX72M and RX74 boards;
QEMU's gdbsim-r5f562n8 is an RX62N, so the guest drives CMT0 by address.

## Build

1. Build Hakoniwa and QEMU as in the README (`scripts/build-hakoniwa.sh`,
   `scripts/build-qemu.sh`).
2. Build hakoniwa-mujoco-robots against the same Hakoniwa install, so
   that all assets share one shared-memory layout. Its submodule pins an
   older core-pro; it builds against `HAKO_REF` unchanged.

   ```bash
   sudo apt-get install -y libglfw3-dev libboost-dev
   git clone https://github.com/hakoniwalab/hakoniwa-mujoco-robots.git ../hakoniwa/hakoniwa-mujoco-robots
   cd ../hakoniwa/hakoniwa-mujoco-robots
   git submodule update --init --recursive
   export HAKONIWA_CORE_ROOT=/path/to/hakoniwa-qemu/build/install
   python3 thirdparty/hakoniwa-pdu-endpoint/tools/hako.py build \
     --config config/build/hakoniwa-pdu-endpoint-core.yaml
   python3 thirdparty/hakoniwa-pdu-endpoint/tools/hako.py install \
     --config config/build/hakoniwa-pdu-endpoint-core.yaml --install-dir ../mj-install
   HAKONIWA_PDU_ENDPOINT_ROOT=$(realpath ../mj-install) ./build.bash
   ```

   Tested with hakoniwa-mujoco-robots 4fa33d8.
3. Build the bridge and the guest:

   ```bash
   make linetrace RX_TOOLCHAIN=/path/to/rx-toolchain-x86_64-linux
   ```

   `RX_TOOLCHAIN` is an unpacked CDEF-inc/rx-rust toolchain archive,
   `toolchain-2026-11-18` or later (stable RX inline assembly, prebuilt
   RXv1 core). rx-rt is taken from a clone of CDEF-inc/rx-rust (`RX_RUST`,
   default `../rx_rust_toolchain/rx-rust`) at `RX_RT_REV` into
   `build/rx-rt`. The guest is a 512 KB code-flash image,
   `build/rx-linetrace.rom`, which QEMU loads with `-bios`.

   `RX_CPU` picks the core the guest is built for: `rxv1` (default, the
   RX62N's), `rxv2`, `rxv3` or `rxv3e`. For RXv2 and later the executor's
   atomics use `movli`/`movco`, so such a guest only runs on QEMU with the
   same `-cpu`. On RXv3 and later the CMT0 handler saves the registers in
   register bank 1 (`save #1` / `rstr #1`) instead of on the stack. Only the core changes: the board stays gdbsim-r5f562n8,
   with the RX62N's memory map and peripherals.

   ```bash
   make linetrace RX_TOOLCHAIN=/path/to/rx-toolchain-x86_64-linux RX_CPU=rxv3e
   ```

## Run

```bash
scripts/run-linetrace.sh 80     # seconds; MUJOCO_ROBOTS=checkout if elsewhere
RX_CPU=rxv3e scripts/run-linetrace.sh 80   # a guest built with RX_CPU=rxv3e
```

`RX_CPU` must match the build: it adds `-cpu` to QEMU. An RXv3e guest on
the default core never handles a step, and the script reports the short
trace. The RXv2 and later cores come from CDEF-inc/qemu's rx/v11.1, merged
into hakoniwa/v11.1.

The script writes the course world and a TB3 manifest that uses it into
the hakoniwa-mujoco-robots checkout (`models/tb3/linetrace_world.xml`,
`config/assets/tb3-linetrace-asset.json`), starts the bridge, tb3_sim and
QEMU, and logs every 100 ms to `build/linetrace/bridge.log`.
`HAKO_TB3_DISABLE_VIEWER=1` runs without the window.

tb3_sim is started without its own conductor, without the gamepad
deadzone (it would zero small corrections), and with higher yaw rate and
acceleration limits than its gamepad defaults.

## The EK-RX74M guest

`guests/rx74-linetrace` is the same controller written for a real board,
Renesas's EK-RX74M, using only the board's own peripherals through
rx74-hal (CDEF-inc/rx-rust). It runs on CDEF-inc/qemu's `ek-rx74m`,
where hakoniwa-asset connects the PDUs to those peripherals, and the same
ELF runs on the board:

| Signal | EK-RX74M | In QEMU |
| --- | --- | --- |
| Line sensor | AN000 (P400), 0 V black .. 3.3 V white, ADC16H 12 bits | `in-map` sets `/machine/mcu/adc/an0-uv` from RX/sensor's first word |
| Left wheel | GPTW8 PWM on PF05 (GTIOC8B, LED1), 1 kHz | `out-duty` puts `pin[245]`'s duty in RX/actuator's first word |
| Right wheel | GPTW14 PWM on P807 (GTIOC14B, LED2), 1 kHz | `out-duty`, `pin[135]`, second word |
| Period | embassy-time `Ticker` every 10 ms (CMTW0 / CMTW1) | the step is 10 ms of virtual time |

The wheels only go forward: their duties are forward speed minus and plus
half the turn rate, 0 to 100 % of full speed. The bridge, started with
`pwm`, writes the sensor as microvolts (reflectance x 33000) and turns the
duties back into forward speed and turn rate for tb3_sim. No MMIO window
is mapped and the guest does not see the Hakoniwa step; its 10 ms ticker
is not aligned with the steps, so a duty change can land mid-step and
show as a blend for one step. The bridge's `steps` counts the steps with a
wheel turning.

Build it with a clone of CDEF-inc/rx-rust that has `RX74_REV` (rx-rt,
rx74-hal and its PAC are taken from there into `build/rx74-crates`), and
e2 studio's `RX74M.sfrx`, from which rx74-pac generates the registers: it
is looked for under e2 studio's support files (also from WSL, under
`/mnt/c/Users/*`), or set `RX74M_SFRX` to it. The first build compiles the
PAC and takes a few minutes.

```bash
make linetrace-rx74 RX_TOOLCHAIN=/path/to/rx-toolchain-x86_64-linux
RX_BOARD=ek-rx74m scripts/run-linetrace.sh 80
```

On the board (2026-12-22, EK-RX74M through an E2 Lite with rx-rust's
`scripts/hw/e2-server.sh`), the same `build/rx74-linetrace.elf` runs from
the code MRAM. With AN000 left open it read about 1035 (0.83 V,
reflectance 25); stopping the CPU every 2 s showed the left and the right
duty at 600 and 400 per mille, the controller's output for that reading,
with both GPTW channels at 1 kHz. LED1 and LED2 light while their pin is
High, so a brighter LED means a higher duty; the two LEDs differ in
colour, though, so compare each one with itself. It also runs on its own
once the E2 Lite cable is unplugged and SW3 pressed: with the debugger
connected the MCU does not run after a reset (rx-rust#187).

QEMU needs the `ek-rx74m` board with GTIOC14B on P807, which came with
CDEF-inc/qemu#28 (rx/v11.1, merged into hakoniwa/v11.1). `make linetrace`
and the RX62N guest are unchanged. `tools/hako.py` builds and installs
this guest with `build.rx_board` set to `ek-rx74m` (README).

## Timing

The guest steps 10 ms (`delta-us=10000`); the bridge follows the same
two-half protocol as the QEMU device. tb3_sim steps 1 ms and does not
follow that protocol, so runs are not bit-for-bit repeatable. tb3_sim
paces itself to real time; with `-icount shift=7` QEMU keeps up (about
0.97x real time in a headless run, 0.85x without the idle sleeps below).

CPU use in a headless run (RXv3e guest, 20 s window from 20 s, % of one
core), with the assets' idle sleep off and on:

| Thread | `HAKO_ASSET_IDLE_SLEEP_USEC=0` | `=100` (run script) |
| --- | --- | --- |
| QEMU's CPU thread | 3.4% | 3.8% |
| QEMU's hakoniwa-asset thread | 80.0% | 3.6% |
| QEMU's main thread | 3.0% | 3.2% |
| bridge, asset (main) thread | 103.1% | 3.2% |
| bridge, conductor thread | 2.8% | 2.9% |
| tb3_sim | 13.5% | 3.1% |
| simulated time after 50 s | 43.3 s | 48.3 s |

While an asset waits for the world time, `hako_asset_usleep` asks again
at once unless `HAKO_ASSET_IDLE_SLEEP_USEC` is set (core-pro #121); the
conductor has the same choice (`HAKO_CONDUCTOR_IDLE_SLEEP_USEC`). The run
script sets both to 100 us. Only the waiting changes: the guest still
gets 10 CMT0 ticks per step, and the run is no slower (an 80 s run laps
the oval at about 53 s, as before). `run-demo.sh` and
`test/determinism.sh` leave both unset, so the P-control demo runs as
fast as it can.
