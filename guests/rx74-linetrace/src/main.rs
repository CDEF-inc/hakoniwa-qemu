//! RX guest for the EK-RX74M: the line-trace controller of rx-linetrace,
//! on the board's own peripherals through rx74-hal. The same program runs
//! on QEMU's ek-rx74m and on the board.
//!
//! - The line sensor is an analog input, AN000 (P400): 0 V on black tape,
//!   3.3 V on the white floor. In QEMU, hakoniwa-asset's `in-map` sets the
//!   voltage from the bridge every step.
//! - The two wheels are PWM outputs at 1 kHz, 0 to 100 % of full speed
//!   forward: the left one GPTW8 on PF05 (LED1), the right one GPTW14 on
//!   P807 (LED2). In QEMU, hakoniwa-asset's `out-duty` measures their
//!   duty every step; on the board the LEDs show it.
//! - An async task on rx-rt's executor runs the control loop every 10 ms,
//!   with embassy-time on CMTW0 / CMTW1 (rx74-hal's time driver). While it
//!   waits the executor sleeps in `wait`.
//!
//! The control is rx-linetrace's: PD control on the reflectance around 50
//! traces the outer edge of the tape, the oval driven counter-clockwise.
//! Forward speed and turn rate become the two wheels' duties.

#![no_std]
#![no_main]

use core::mem::MaybeUninit;
use core::panic::PanicInfo;

use embassy_time::{Duration, Ticker};
use embedded_hal::pwm::SetDutyCycle;
use rx_rt::executor::{Executor, Spawner};
use rx74_hal::adc::Adc;
use rx74_hal::clock::Config;
use rx74_hal::gpio::{Analog, Parts, Pin};
use rx74_hal::icu::Priority;
use rx74_hal::pac::{self, Peripherals};
use rx74_hal::pwm::Pwm;

rx74_hal::bind_time_interrupts!();

/// The control period: one Hakoniwa step of the demo (`delta-us`).
const PERIOD: Duration = Duration::from_millis(10);
const PWM_HZ: u32 = 1_000;
/// Full scale of the 12-bit A/D result (VREFH0, 3.3 V).
const ADC_FULL: i32 = 4095;

type Sensor = Pin<0x04, 0, Analog>;
type LeftWheel = Pwm;
type RightWheel = Pwm<pac::Gptw14, 0x08, 7>;

#[embassy_executor::task]
async fn control(mut adc: Adc, sensor: Sensor, mut left: LeftWheel, mut right: RightWheel) {
    let mut ticker = Ticker::every(PERIOD);
    let mut prev_err = 0;
    loop {
        ticker.next().await;
        // Reflectance 0 (black) .. 100 (white); full scale if the
        // conversion fails, which steers away from the tape.
        let raw = adc.read(&sensor).map_or(ADC_FULL, i32::from);
        let reflect = (raw * 100 + ADC_FULL / 2) / ADC_FULL;
        let err = reflect - 50;
        let turn = (8 * err + 20 * (err - prev_err)).clamp(-1000, 1000);
        let forward = 600 - 4 * err.abs();
        prev_err = err;

        // Per mille of full speed; + turn = left, so the right wheel runs
        // faster. The wheels only go forward: a sharp turn slows one to 0.
        let l = (forward - turn / 2).clamp(0, 1000) as u16;
        let r = (forward + turn / 2).clamp(0, 1000) as u16;
        // The fraction is at most 1: set_duty_cycle_fraction cannot fail.
        let _ = left.set_duty_cycle_fraction(l, 1000);
        let _ = right.set_duty_cycle_fraction(r, 1000);
    }
}

#[unsafe(no_mangle)]
fn main() -> ! {
    let p = Peripherals::take().unwrap();
    let clocks = Config::pll_480mhz_from_24mhz().configure(&p.sysc, &p.sram, &p.mram);
    rx74_hal::time::init(p.cmtw0, p.cmtw1, &clocks, Priority::new(5).unwrap());
    let pins = Parts::take().unwrap();
    let adc = Adc::adc16h(p.adc_b, &clocks);
    let sensor = pins.p400.into_analog();
    let left = Pwm::gptw8(p.gptw8, pins.pf05, PWM_HZ, &clocks);
    let right = Pwm::gptw14(p.gptw14, pins.p807, PWM_HZ, &clocks);

    static mut EXECUTOR: MaybeUninit<Executor> = MaybeUninit::uninit();
    let executor = unsafe { (&raw mut EXECUTOR).as_mut().unwrap().write(Executor::new()) };
    executor.run(|spawner: Spawner| spawner.spawn(control(adc, sensor, left, right).unwrap()))
}

#[panic_handler]
fn panic(_: &PanicInfo) -> ! {
    loop {}
}
