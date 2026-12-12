//! RX guest in Rust: line-trace controller for the MuJoCo TurtleBot3.
//!
//! Each step of the hakoniwa-asset device it reads the downward line
//! sensor (IN) and writes a forward speed and a turn rate (OUT). It traces
//! the outer edge of the tape while driving the oval counter-clockwise:
//! white (outside) turns left, black (on the tape) turns right.

#![no_std]
#![no_main]
#![feature(asm_experimental_arch)]

use core::panic::PanicInfo;
use core::ptr::{read_volatile, write_volatile};

const HAKO: usize = 0x00e0_0000;
const STEP: *const u32 = (HAKO + 0x008) as _;
const IN: *const i32 = (HAKO + 0x100) as _;
const OUT: *mut i32 = (HAKO + 0x200) as _;

/// Reflectance at the tape edge (0 black .. 100 white).
const TARGET: i32 = 50;
/// Forward speed on a straight, per mille of the TB3's maximum.
const BASE_SPEED: i32 = 600;
/// Turn rate per unit of reflectance error, and per unit of its change.
const KP: i32 = 8;
const KD: i32 = 20;

// The QEMU loader jumps to the ELF entry with no stack set up.
core::arch::global_asm!(
    ".section .text.start,\"ax\"",
    ".global _start",
    "_start:",
    "mov.l #__stack_top, r0",
    "mov.l #{entry}, r1",
    "jmp r1",
    entry = sym main,
);

extern "C" fn main() -> ! {
    let mut last = 0;
    let mut polls: u32 = 0;
    let mut prev_err = 0;

    loop {
        polls = polls.wrapping_add(1);
        // SAFETY: the hakoniwa-asset MMIO window.
        let step = unsafe { read_volatile(STEP) };
        if step == last {
            continue;
        }
        last = step;

        let reflect = unsafe { read_volatile(IN) };
        let err = reflect - TARGET;
        let turn = (KP * err + KD * (err - prev_err)).clamp(-1000, 1000);
        // Slow down while far off the edge, e.g. entering a curve.
        let forward = BASE_SPEED - 4 * err.abs();
        prev_err = err;

        unsafe {
            write_volatile(OUT, forward);
            write_volatile(OUT.add(1), turn);
            write_volatile(OUT.add(2), polls as i32);
        }
        polls = 0;
    }
}

#[panic_handler]
fn panic(_: &PanicInfo) -> ! {
    loop {}
}
