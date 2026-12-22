# Builds the plant asset and the RX guest. Run scripts/build-hakoniwa.sh
# first; see README.md. `make linetrace` builds the line-trace demo
# (docs/linetrace.md), `make linetrace-rx74` its EK-RX74M guest.
BUILD ?= build
HAKO_PREFIX ?= $(BUILD)/install
RX_GCC ?= rx-elf-gcc
# The Rust guest: an unpacked CDEF-inc/rx-rust toolchain archive,
# toolchain-2026-11-18 or later (cargo, rustc, rx-elf-objcopy), and a clone of
# CDEF-inc/rx-rust that rx-rt (with its executor) is taken from at RX_RT_REV.
RX_TOOLCHAIN ?=
RX_RUST ?= ../rx_rust_toolchain/rx-rust
RX_RT_REV ?= 41e6f7dec29c7b04dba1f0f6cf16ad2c1458db72
# The guest's CPU: rxv1 (QEMU's default RX62N core) or rxv2, rxv3, rxv3e
# (run with the same RX_CPU so that QEMU gets -cpu).
RX_CPU ?= rxv1
# Extra Cargo flags for callers with a prepared offline cache.
RX_CARGO_FLAGS ?=
# The EK-RX74M guest takes rx-rt, rx74-hal and the crates rx74-hal builds
# from (its PAC needs e2 studio's RX74M.sfrx) at RX74_REV.
RX74_REV ?= 6b242ae7518a7c9176ce69e24658341b0627f8e2
RX74_CRATES = rx-rt rx74-hal rx74-pac sfrx-pac

HAKO_CFLAGS = -I$(HAKO_PREFIX)/include/hakoniwa -L$(HAKO_PREFIX)/lib \
	      -Wl,-rpath,$(abspath $(HAKO_PREFIX))/lib -lassets -lconductor

all: $(BUILD)/plant $(BUILD)/rx-baremetal.elf

linetrace: $(BUILD)/linetrace-bridge $(BUILD)/rx-linetrace.rom

linetrace-rx74: $(BUILD)/linetrace-bridge $(BUILD)/rx74-linetrace.elf

$(BUILD)/plant: assets/plant/plant.c
	@mkdir -p $(BUILD)
	cc -O2 -Wall -o $@ $< $(HAKO_CFLAGS)

$(BUILD)/linetrace-bridge: demos/linetrace/bridge.c
	@mkdir -p $(BUILD)
	cc -O2 -Wall -o $@ $< $(HAKO_CFLAGS) -lm

$(BUILD)/rx-baremetal.elf: guests/rx-baremetal/start.S guests/rx-baremetal/guest.c
	@mkdir -p $(BUILD)
	$(RX_GCC) -O2 -nostdlib -ffreestanding -Wl,-e,_start -Wl,-Ttext=0x1000 \
	   -o $@ $^

$(BUILD)/rx-rt/.rev-$(RX_RT_REV):
	rm -rf $(BUILD)/rx-rt && mkdir -p $(BUILD)/rx-rt
	git -C "$(RX_RUST)" archive $(RX_RT_REV) crates/rx-rt \
	   | tar -x --strip-components=2 -C $(BUILD)/rx-rt
	touch $@

$(BUILD)/rust/rx-none-elf/release/rx-linetrace: $(BUILD)/rx-rt/.rev-$(RX_RT_REV) FORCE
	@test -x "$(RX_TOOLCHAIN)/bin/cargo" || \
	   { echo "set RX_TOOLCHAIN to an rx-rust toolchain (docs/linetrace.md)"; exit 1; }
	cd guests/rx-linetrace && RUSTC=$(abspath $(RX_TOOLCHAIN))/bin/rustc \
	   CARGO_TARGET_RX_NONE_ELF_RUSTFLAGS="-C target-cpu=$(RX_CPU)" \
	   $(abspath $(RX_TOOLCHAIN))/bin/cargo build \
	   --release --target-dir $(abspath $(BUILD))/rust $(RX_CARGO_FLAGS)

# The 512 KB code flash image (with the reset vector) for -bios.
$(BUILD)/rx-linetrace.rom: $(BUILD)/rust/rx-none-elf/release/rx-linetrace
	$(RX_TOOLCHAIN)/bin/rx-elf-objcopy -O binary $< $@

$(BUILD)/rx74-crates/.rev-$(RX74_REV):
	rm -rf $(BUILD)/rx74-crates && mkdir -p $(BUILD)/rx74-crates
	git -C "$(RX_RUST)" archive $(RX74_REV) $(addprefix crates/,$(RX74_CRATES)) \
	   | tar -x --strip-components=1 -C $(BUILD)/rx74-crates
	touch $@

# Its own target directory: the RXv3e flags would rebuild the RXv1 guest's.
$(BUILD)/rust-rx74/rx-none-elf/release/rx74-linetrace: $(BUILD)/rx74-crates/.rev-$(RX74_REV) FORCE
	@test -x "$(RX_TOOLCHAIN)/bin/cargo" || \
	   { echo "set RX_TOOLCHAIN to an rx-rust toolchain (docs/linetrace.md)"; exit 1; }
	cd guests/rx74-linetrace && RUSTC=$(abspath $(RX_TOOLCHAIN))/bin/rustc \
	   $(abspath $(RX_TOOLCHAIN))/bin/cargo build \
	   --release --target-dir $(abspath $(BUILD))/rust-rx74 $(RX_CARGO_FLAGS)

# An ELF file, for -kernel (and for the board's debugger).
$(BUILD)/rx74-linetrace.elf: $(BUILD)/rust-rx74/rx-none-elf/release/rx74-linetrace
	cp $< $@

clean:
	rm -rf $(BUILD)/plant $(BUILD)/rx-baremetal.elf $(BUILD)/linetrace-bridge \
	   $(BUILD)/rust $(BUILD)/rx-rt $(BUILD)/rx-linetrace.rom \
	   $(BUILD)/rust-rx74 $(BUILD)/rx74-crates $(BUILD)/rx74-linetrace.elf

FORCE:
.PHONY: all linetrace linetrace-rx74 clean FORCE
