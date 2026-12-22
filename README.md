# hakoniwa-qemu

Run a QEMU guest as an asset of a [Hakoniwa](https://github.com/hakoniwalab/hakoniwa-core-pro)
(箱庭) co-simulation: the guest's time advances in lock step with the
Hakoniwa simulation time, and it exchanges PDUs with the other assets
through an MMIO window.

The QEMU side is the `hakoniwa-asset` device in
[CDEF-inc/qemu](https://github.com/CDEF-inc/qemu), branch `hakoniwa/v11.1`
(QEMU v11.1.2 plus the device). This repository has the rest: the PDU
definitions, a plant asset, guests, build scripts and a determinism test.

## Demo: RX controller in the loop

```
plant (host asset, also runs the conductor)
   │  PDU "sensor"   x  →
   │  PDU "actuator" u  ←
QEMU gdbsim-r5f562n8, -icount shift=4,sleep=off
   └─ -device hakoniwa-asset,addr=0xe00000,delta-us=1000,...
        └─ guests/rx-baremetal: u = (1000 - x) * 4 once per step
```

The plant integrates `x += u / 100` every 1 ms step, and x settles at 1000.

## Demo: line trace with a MuJoCo TurtleBot3

A Rust controller on the RX in QEMU drives the TurtleBot3 of
hakoniwa-mujoco-robots around an oval of tape, shown in the MuJoCo
viewer. See [docs/linetrace.md](docs/linetrace.md).

## Build and run

Needs cmake, ninja, a host C/C++ compiler, the QEMU build dependencies,
and `rx-elf-gcc` (set `RX_GCC` if it is not on `PATH`). Everything is
built and installed under `build/`; nothing needs sudo.

```sh
scripts/build-hakoniwa.sh      # hakoniwa-core-pro, pinned in scripts/env.sh
scripts/build-qemu.sh          # CDEF-inc/qemu hakoniwa/v11.1 (QEMU_SRC=... for a local checkout)
make                           # build/plant and build/rx-baremetal.elf
scripts/run-demo.sh 3          # trace in build/run/trace.txt
test/determinism.sh 5          # 5 runs: identical, and equal to test/model.py
```

`scripts/env.sh` lists every path and version; each one can be set from
the environment.

### Building with tools/hako.py

Use Python 3.12 or later on native Apple-silicon macOS or x86-64 Linux
(including WSL2). On macOS, use the Xcode Command Line Tools and
Homebrew's `cmake`, `ninja`, `pkgconf`, `glib` and `pixman`. On Ubuntu
24.04, use `build-essential`, `git`, `cmake`, `ninja-build`, `pkg-config`,
`libglib2.0-dev`, `libpixman-1-dev`, `zlib1g-dev` and the
`venv` package for your Python (for example `python3.12-venv`).

Prepare the hakoniwa-core-pro checkout with its submodules and the
CDEF-inc QEMU checkout. `configure` may download pinned QEMU subprojects
and Core's FetchContent sources. QEMU fetches `keycodemapdb` when needed
and uses its pinned `dtc` for `libfdt` if neither a local `subprojects/dtc`
nor a usable system `libfdt` is available. For offline Core configuration,
`paths.nlohmann_json_root` and `paths.cxxopts_root` can point to unpacked
nlohmann/json 3.11.3 and cxxopts 3.2.0 sources.

```sh
python3.12 tools/hako.py doctor
python3.12 tools/hako.py configure
python3.12 tools/hako.py build
python3.12 tools/hako.py test               # same check as smoke determinism
python3.12 tools/hako.py install
python3.12 tools/hako.py smoke determinism  # trace comparison and elapsed time
```

[config/build/default.json](config/build/default.json) uses the sibling
checkouts `../hakoniwa-core-pro` and `../cdef-qemu` and looks for
`rx-elf-gcc` on `PATH`. Use `--config` to select another JSON file and
set `toolchains.rx_gcc` to the path to your RX GCC if needed. Relative
paths in the manifest start at this repository. Relative command-line
paths start at the working directory.

`--build-dir` defaults to `build/` and `--install-dir` defaults to the
`install/` subdirectory of the build directory. A caller such as
Hakoniwa Business Pack can set both explicitly. Use the same directories
for each command. Run `configure` before `build` to prepare Core and a
QEMU source copy under the build directory and record the source revisions
in `resolved.json`. `build` installs Core into the prefix, refreshes
QEMU's configuration to find Core using the prepared subprojects, and
builds QEMU and the plant and guest. `install` adds
`bin/qemu-system-rx`, `bin/plant` and `share/hakoniwa-qemu/rx-baremetal.elf`
to the prefix. Use `doctor --for install` or `doctor --for smoke` to
check the products those commands need. The QEMU copy leaves out
git-ignored top-level directories of the checkout, such as an in-tree
`build/`.

Two environment variables, both optional, are read for callers such as
the Business Pack Recipe:

- `HAKONIWA_RECIPE_INSTALL`: the install directory when `--install-dir`
  is not given.
- `HAKONIWA_FOUNDATION_INSTALL`: a prefix added to `CMAKE_PREFIX_PATH`
  for `configure` and `build`.

#### Line trace

To build line trace as well, add `paths.rx_rust_root` (a CDEF-inc/rx-rust
checkout containing the `RX_RT_REV` in the Makefile) and
`toolchains.rx_rust` (the toolchain directory containing `bin/rustc`,
`bin/cargo` and `bin/rx-elf-objcopy`) to the manifest. `build.rx_cpu`
defaults to `rxv1`. Set it to `rxv2`, `rxv3` or `rxv3e` to build a ROM
for that core, and use the same core when running QEMU. With the default
manifest, `doctor` reports line trace as not configured and `build` and
`install` handle the plant demo.

`build.rx_board` picks the guest: `gdbsim` (default, the RX62N guest
above) or `ek-rx74m`, the EK-RX74M guest on rx74-hal
([docs/linetrace.md](docs/linetrace.md#the-ek-rx74m-guest)), built for
RXv3e (`build.rx_cpu` must then be unset or `rxv3e`). Its
`paths.rx_rust_root` must contain the `RX74_REV` in the Makefile. Its PAC
is generated from e2 studio's `RX74M.sfrx`, which is not redistributed:
set `paths.rx74m_sfrx` to the file, or leave it unset for rx74-pac to look
in e2 studio's support files. The first build of the PAC takes about ten
minutes. `install` then adds `share/hakoniwa-qemu/rx74-linetrace.elf` (for
`-kernel`) instead of the ROM.

```json
"build": { "rx_board": "ek-rx74m" }
```

`configure` stages the guest and its pinned `rx-rt` (for `ek-rx74m`,
`rx74-crates`: rx-rt, rx74-hal and its PAC crates) in the build tree.
Populate `cargo-home` there with the locked guest dependencies before
the first build. For example, after `configure`, use the toolchain's
Cargo in an explicit network step (set `BUILD_DIR` and `RX_TOOLCHAIN`
to absolute paths):

```sh
cd "$BUILD_DIR/linetrace-source/guests/rx-linetrace"   # or rx74-linetrace
CARGO_HOME="$BUILD_DIR/cargo-home" RUSTC="$RX_TOOLCHAIN/bin/rustc" \
  "$RX_TOOLCHAIN/bin/cargo" fetch --locked --target rx-none-elf
```

Run `build` and `install` with the same manifest and directories.
`doctor` (after `configure`) and `build` check that these dependencies are
in `cargo-home` before building and print this command if not. `build`
stages the guest, `bridge.c` and the `Makefile` again, so changes made
after `configure` are built. `install` adds `bin/linetrace-bridge` and
`share/hakoniwa-qemu/rx-linetrace.rom`, and places the course generator,
generated `linetrace_world.xml` and QEMU demo PDU JSON files under
`share/hakoniwa-qemu/linetrace/`. The caller supplies `tb3_sim` and
`tb3-pdutypes.json` from hakoniwa-mujoco-robots. See
[docs/linetrace.md](docs/linetrace.md) for the runtime setup.

#### RX toolchain setup

These explicit commands print their network use and output directory
before fetching or building. Use a separate `--build-dir` for the
toolchains.

```sh
# x86-64 Linux, for the line-trace guest
python3.12 tools/hako.py toolchain fetch --build-dir "$PWD/build/toolchains"

# Linux for the bare-metal guest, or macOS for both guests
python3.12 tools/hako.py toolchain build --build-dir "$PWD/build/toolchains" \
  --rx-rust-root ../rx-rust
```

On Linux, `fetch` checks the SHA-256 digests of the `toolchain-2026-11-18`
RX Rust archive and release `VERSIONS` file and unpacks
`rx-toolchain-x86_64-linux/`. Use that directory for `toolchains.rx_rust`.
The archive has no `rx-elf-gcc`. On both hosts `build` makes GNU RX GCC
14.2.0 and Binutils 2.43 from verified source archives. Set
`toolchains.rx_gcc` to the resulting `rx-gnu/install/bin/rx-elf-gcc`.
On Ubuntu the GNU build also needs `patch`, `bison`, `flex`, `libgmp-dev`,
`libmpfr-dev`, `libmpc-dev` and `zlib1g-dev`. On macOS use Homebrew's
`make`, `gmp`, `mpfr` and `libmpc`.

`build` uses a caller-prepared CDEF-inc/rx-rust checkout at
`41e6f7dec29c7b04dba1f0f6cf16ad2c1458db72`. On macOS, initialize its
`rust` submodule and Rust's `src/llvm-project`, `library/backtrace` and
`src/tools/cargo` submodules at their pinned revisions before running
the command. The macOS build also builds RX LLVM and Rust, which can take
hours, and exposes `rx-rust-toolchain/` for `toolchains.rx_rust`. Keep
that toolchain at its original build path so Rust can find its sysroot.

## Timing and ordering

See [docs/protocol.md](docs/protocol.md). In short: `delta-us` is the
guest step, and every other asset and the conductor must step by
`delta-us / 2`, writing PDUs in the first half step and reading them in
the second. Then each read sees exactly the writes of the same step, and
runs are reproducible.

## Layout

| Path | What |
|---|---|
| `pdu/` | Hakoniwa robot and PDU definitions (`custom.json`, `pdutypes.json`) |
| `assets/plant/` | Host plant asset; also starts the conductor |
| `guests/rx-baremetal/` | Bare-metal RX guest: P controller polling the MMIO window |
| `guests/rx-linetrace/` | Rust RX guest: line-trace controller |
| `guests/rx74-linetrace/` | The same controller for the EK-RX74M, on rx74-hal (A/D in, PWM out) |
| `demos/linetrace/` | Line-trace course, PDU definitions, and the TB3 bridge asset |
| `scripts/` | Build and run scripts |
| `test/` | Reference model and determinism test |
| `docs/` | Protocol and device notes |
