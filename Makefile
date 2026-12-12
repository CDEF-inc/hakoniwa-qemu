# Builds the plant asset and the RX guest. Run scripts/build-hakoniwa.sh
# first; see README.md. `make linetrace` builds the line-trace demo
# (docs/linetrace.md).
BUILD ?= build
HAKO_PREFIX ?= $(BUILD)/install
RX_GCC ?= rx-elf-gcc
# Stage1 rustc and stage0 cargo of a CDEF-inc/rx-rust tree.
RX_RUST ?= ../rx_rust_toolchain/rx-rust
RX_RUST_HOST ?= $(RX_RUST)/rust/build/x86_64-unknown-linux-gnu

HAKO_CFLAGS = -I$(HAKO_PREFIX)/include/hakoniwa -L$(HAKO_PREFIX)/lib \
	      -Wl,-rpath,$(abspath $(HAKO_PREFIX))/lib -lassets -lconductor

all: $(BUILD)/plant $(BUILD)/rx-baremetal.elf

linetrace: $(BUILD)/linetrace-bridge $(BUILD)/rust/rx-none-elf/release/rx-linetrace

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

$(BUILD)/rust/rx-none-elf/release/rx-linetrace: FORCE
	cd guests/rx-linetrace && RUSTC=$(abspath $(RX_RUST_HOST))/stage1/bin/rustc \
	   RUSTC_BOOTSTRAP=1 $(abspath $(RX_RUST_HOST))/stage0/bin/cargo build \
	   --release --target-dir $(abspath $(BUILD))/rust

clean:
	rm -rf $(BUILD)/plant $(BUILD)/rx-baremetal.elf $(BUILD)/linetrace-bridge \
	   $(BUILD)/rust

FORCE:
.PHONY: all linetrace clean FORCE
