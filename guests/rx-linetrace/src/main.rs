//! RX guest in Rust: line-trace controller for the MuJoCo TurtleBot3, on
//! rx-rt's embassy executor. QEMU's gdbsim-r5f562n8 is an RX62N.
//!
//! The hakoniwa-asset device at 0xE00000 bumps STEP once per Hakoniwa step
//! (10 ms of virtual time) with the downward line sensor in IN[0]. The
//! device has no interrupt, so CMT0 interrupts every 1 ms and wakes the
//! control task when STEP has changed. While no task is ready the executor
//! sleeps in `wait`.
//!
//! The task traces the outer edge of the tape while driving the oval
//! counter-clockwise: PD control on the reflectance around 50.
//!
//! - IN[0]: reflectance, 0 (black) .. 100 (white)
//! - OUT[0]: forward speed, OUT[1]: turn rate (+ = left), both per mille
//! - OUT[2]: CMT0 ticks since the previous step (10 when on time)
//! - OUT[3]: steps handled

#![no_std]
#![no_main]

use core::cell::RefCell;
use core::future::poll_fn;
use core::mem::MaybeUninit;
use core::panic::PanicInfo;
use core::ptr::{read_volatile, write_volatile};
use core::sync::atomic::{AtomicU32, Ordering};
use core::task::{Poll, Waker};

use critical_section::Mutex;
use rx_rt::executor::{Executor, Spawner};

mod reg {
    // hakoniwa-asset (-device hakoniwa-asset,addr=0xe00000,...).
    pub const STEP: *const u32 = 0x00E0_0008 as _;
    pub const IN: *const u32 = 0x00E0_0100 as _;
    pub const OUT: *mut u32 = 0x00E0_0200 as _;
    // CMT0 and its interrupt (vector 28: IER03 bit 4, IPR04).
    pub const CMSTR0: *mut u16 = 0x0008_8000 as _;
    pub const CMCR0: *mut u16 = 0x0008_8002 as _;
    pub const CMCOR0: *mut u16 = 0x0008_8006 as _;
    pub const IER03: *mut u8 = 0x0008_7203 as _;
    pub const IPR04: *mut u8 = 0x0008_7304 as _;
}

/// CMT0 counts per 1 ms: PCLK / 8, PCLK 48 MHz (QEMU's 12 MHz crystal x 4).
const CMT0_COUNTS_PER_MS: u16 = 6000;

/// The last STEP value the CMT0 handler saw.
static STEP_SEEN: AtomicU32 = AtomicU32::new(0);
/// CMT0 interrupts so far.
static TICKS: AtomicU32 = AtomicU32::new(0);
/// The task waiting for the next step.
static STEP_WAKER: Mutex<RefCell<Option<Waker>>> = Mutex::new(RefCell::new(None));

// The handler is not re-entered and the task only reads the counters, so a
// load and a store do (RXv1 has no atomic read-modify-write).
extern "C" fn cmi0() {
    TICKS.store(TICKS.load(Ordering::Relaxed) + 1, Ordering::Relaxed);
    let step = unsafe { read_volatile(reg::STEP) };
    if step != STEP_SEEN.load(Ordering::Relaxed) {
        STEP_SEEN.store(step, Ordering::Release);
        critical_section::with(|cs| {
            if let Some(w) = STEP_WAKER.borrow_ref_mut(cs).take() {
                w.wake();
            }
        });
    }
}
// RXv3 and later save the registers in register bank 1 (`save` / `rstr`);
// the bank is CMT0's priority level, and nothing else uses it.
#[cfg(target_feature = "rxv3")]
rx_rt::interrupt!(28, cmi0, bank = 1);
#[cfg(not(target_feature = "rxv3"))]
rx_rt::interrupt!(28, cmi0);

fn start_cmt0() {
    unsafe {
        write_volatile(reg::CMCOR0, CMT0_COUNTS_PER_MS - 1);
        write_volatile(reg::CMCR0, 1 << 6); // CMIE, CKS = PCLK/8
        write_volatile(reg::IPR04, 1); // the bank number on RXv3
        write_volatile(reg::IER03, read_volatile(reg::IER03) | 1 << 4);
        write_volatile(reg::CMSTR0, 1);
    }
}

/// Waits until the step differs from `*last`, and keeps the new one there.
async fn next_step(last: &mut u32) {
    poll_fn(|cx| {
        let mut changed = || {
            let s = STEP_SEEN.load(Ordering::Acquire);
            let new = s != *last;
            *last = s;
            new
        };
        if changed() {
            return Poll::Ready(());
        }
        critical_section::with(|cs| *STEP_WAKER.borrow_ref_mut(cs) = Some(cx.waker().clone()));
        // A step may have come in before the waker was stored.
        if changed() { Poll::Ready(()) } else { Poll::Pending }
    })
    .await
}

fn out(i: usize, v: u32) {
    unsafe { write_volatile(reg::OUT.add(i), v) };
}

#[embassy_executor::task]
async fn control() {
    let mut step = 0;
    let mut steps = 0u32;
    let mut prev_err = 0i32;
    let mut prev_ticks = TICKS.load(Ordering::Relaxed);
    loop {
        next_step(&mut step).await;
        let reflect = unsafe { read_volatile(reg::IN) } as i32;
        let err = reflect - 50;
        let turn = (8 * err + 20 * (err - prev_err)).clamp(-1000, 1000);
        let forward = 600 - 4 * err.abs();
        prev_err = err;

        let ticks = TICKS.load(Ordering::Relaxed);
        steps += 1;
        out(0, forward as u32);
        out(1, turn as u32);
        out(2, ticks.wrapping_sub(prev_ticks));
        out(3, steps);
        prev_ticks = ticks;
    }
}

#[unsafe(no_mangle)]
fn main() -> ! {
    start_cmt0();
    static mut EXECUTOR: MaybeUninit<Executor> = MaybeUninit::uninit();
    let executor = unsafe { (&raw mut EXECUTOR).as_mut().unwrap().write(Executor::new()) };
    executor.run(|spawner: Spawner| spawner.spawn(control().unwrap()))
}

#[panic_handler]
fn panic(_: &PanicInfo) -> ! {
    loop {}
}
