/*
 * Line-trace bridge asset: the "ECU harness" between the MuJoCo TurtleBot3
 * (hakoniwa-mujoco-robots' tb3_sim) and the RX guest in QEMU.
 *
 *   TB3/base_link_pos --> reflectance of a downward line sensor --> RX/sensor
 *   RX/actuator (forward, turn) --> TB3/hako_cmd_game (gamepad axes)
 *
 * It also runs the conductor. Each guest step (STEP_US) is two halves,
 * like the QEMU device: sensor written in the first half, the actuator
 * read in the second (docs/protocol.md).
 *
 * With "pwm" (the EK-RX74M guest), the guest sees only the board's own
 * devices, through hakoniwa-asset's in-map and out-duty: RX/sensor's
 * first word is the line sensor's voltage on AN000 in microvolts, and
 * RX/actuator holds the duties of the left and the right wheel's PWM pins
 * in parts per million. Forward speed and turn rate come from those.
 */
#include "hako_asset.h"
#include "hako_conductor.h"
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Must match course.py. */
#define COURSE_L      1.0
#define COURSE_R      0.5
#define TAPE_WIDTH    0.03
#define SENSOR_AHEAD  0.06   /* line_sensor body in the world, from base_link */
#define SENSOR_SPOT   0.01   /* radius the sensor averages over */

#define TB3           "TB3"
#define TB3_CMD_GAME  0      /* hako_msgs/GameControllerOperation */
#define TB3_BASE_POS  1      /* geometry_msgs/Twist: position + euler */
#define RX            "RX"
#define RX_SENSOR     0
#define RX_ACTUATOR   1

#define META_SIZE     24
#define MAGICNO       0x12345678u
#define VERSION       1u

struct rx_sensor {
    int32_t reflect;   /* 0 (black) .. 100 (white) */
    uint32_t seq;
    int32_t x_mm, y_mm;
};
struct rx_actuator {
    int32_t forward;   /* -1000 .. 1000 of the TB3's max linear velocity */
    int32_t turn;      /* -1000 .. 1000 of max yaw rate, + = left */
    uint32_t ticks;    /* guest timer ticks in the last step */
    uint32_t steps;    /* steps the guest handled */
};

/* RX/actuator with "pwm": the wheels' duties, 0 .. 1000000 ppm */
struct rx_duty {
    int32_t left, right;
    uint32_t unused[2];
};

/* With "pwm": reflectance 100 (white) is 3.3 V, the A/D's full scale. */
#define UV_PER_REFLECT 33000

static long step_us = 10000;
static int pwm;

static double clampd(double v, double lo, double hi)
{
    return v < lo ? lo : v > hi ? hi : v;
}

/* Signed distance from the centre line of the tape, + outside the oval. */
static double course_distance(double x, double y)
{
    double half = COURSE_L / 2;
    if (x > half) {
        return hypot(x - half, y - COURSE_R) - COURSE_R;
    }
    if (x < -half) {
        return hypot(x + half, y - COURSE_R) - COURSE_R;
    }
    return fabs(y - COURSE_R) - COURSE_R;
}

/* A spot of radius SENSOR_SPOT straddling the tape edge reads 50. */
static int reflectance(double d)
{
    double edge = TAPE_WIDTH / 2;
    double f = (fabs(d) - (edge - SENSOR_SPOT)) / (2 * SENSOR_SPOT);
    return (int)lround(100 * clampd(f, 0, 1));
}

static int read_pose(double *x, double *y, double *yaw)
{
    unsigned char buf[72];
    uint32_t magic, base;

    if (hako_asset_pdu_read(TB3, TB3_BASE_POS, (char *)buf, sizeof(buf)) != 0) {
        return -1;
    }
    memcpy(&magic, buf, 4);
    memcpy(&base, buf + 8, 4);
    if (magic != MAGICNO || base + 48 > sizeof(buf)) {
        return -1;   /* tb3_sim has not published yet */
    }
    memcpy(x, buf + base, 8);        /* linear.x */
    memcpy(y, buf + base + 8, 8);    /* linear.y */
    memcpy(yaw, buf + base + 40, 8); /* angular.z */
    return 0;
}

/* tb3_sim maps axis[3] to forward (negated) and axis[0] to yaw (negated). */
static void write_command(const struct rx_actuator *a)
{
    unsigned char buf[136] = { 0 };
    uint32_t meta[5] = { MAGICNO, VERSION, META_SIZE, META_SIZE + 108,
                         META_SIZE + 108 };
    double turn_axis = -clampd(a->turn / 1000.0, -1, 1);
    double fwd_axis = -clampd(a->forward / 1000.0, -1, 1);

    memcpy(buf, meta, sizeof(meta));
    memcpy(buf + META_SIZE + 0 * 8, &turn_axis, 8);
    memcpy(buf + META_SIZE + 3 * 8, &fwd_axis, 8);
    hako_asset_pdu_write(TB3, TB3_CMD_GAME, (const char *)buf, sizeof(buf));
}

static int on_initialize(hako_asset_context_t *ctx) { (void)ctx; return 0; }
static int on_reset(hako_asset_context_t *ctx) { (void)ctx; return 0; }

/*
 * The command from the wheels' duties (per mille of full speed: duty =
 * forward -/+ turn / 2 for the left / right wheel). steps counts the steps
 * with a wheel turning: the guest is alive.
 */
static void command_from_duty(const struct rx_duty *d, struct rx_actuator *a)
{
    a->forward = (d->left + d->right) / 2000;
    a->turn = (d->right - d->left) / 1000;
    a->ticks = 0;
    if (d->left > 0 || d->right > 0) {
        a->steps++;
    }
}

static int on_manual_timing_control(hako_asset_context_t *ctx)
{
    (void)ctx;
    struct rx_sensor s = { 100, 0, 0, 0 };
    struct rx_sensor in;
    struct rx_actuator a = { 0, 0, 0, 0 };
    struct rx_duty d = { 0, 0, { 0, 0 } };
    double x = 0, y = 0, yaw = 0;

    for (;;) {
        if (read_pose(&x, &y, &yaw) == 0) {
            double sx = x + SENSOR_AHEAD * cos(yaw);
            double sy = y + SENSOR_AHEAD * sin(yaw);
            s.reflect = reflectance(course_distance(sx, sy));
            s.x_mm = (int32_t)lround(x * 1000);
            s.y_mm = (int32_t)lround(y * 1000);
        }
        in = s;
        if (pwm) {
            in.reflect = s.reflect * UV_PER_REFLECT;
        }
        hako_asset_pdu_write(RX, RX_SENSOR, (const char *)&in, sizeof(in));
        if (hako_asset_usleep(step_us / 2) != 0) {
            break;
        }
        if (pwm) {
            hako_asset_pdu_read(RX, RX_ACTUATOR, (char *)&d, sizeof(d));
            command_from_duty(&d, &a);
        } else {
            hako_asset_pdu_read(RX, RX_ACTUATOR, (char *)&a, sizeof(a));
        }
        write_command(&a);
        if (hako_asset_usleep(step_us / 2) != 0) {
            break;
        }
        if (s.seq % 10 == 0) {
            printf("t=%8.2f s  x=%7.3f y=%7.3f yaw=%7.1f deg  reflect=%3d"
                   "  forward=%5d turn=%5d  ticks=%u steps=%u\n",
                   hako_asset_simulation_time() / 1e6, x, y,
                   yaw * 180 / M_PI, s.reflect, a.forward, a.turn, a.ticks, a.steps);
            fflush(stdout);
        }
        s.seq++;
    }
    return 0;
}

static hako_asset_callbacks_t callbacks = {
    .on_initialize = on_initialize,
    .on_manual_timing_control = on_manual_timing_control,
    .on_reset = on_reset,
};

int main(int argc, const char *argv[])
{
    if (argc < 2 || argc > 4 || (argc == 4 && strcmp(argv[3], "pwm") != 0)) {
        fprintf(stderr, "usage: %s pdudef.json [STEP_US [pwm]]\n", argv[0]);
        return 1;
    }
    if (argc >= 3) {
        step_us = atol(argv[2]);
    }
    pwm = argc == 4;
    /* tb3_sim steps 1 ms; the guest and this bridge step_us / 2. */
    hako_conductor_start(1000, step_us);
    if (hako_asset_register("LineTraceBridge", argv[1], &callbacks,
                            step_us / 2, HAKO_ASSET_MODEL_PLANT) != 0) {
        fprintf(stderr, "hako_asset_register: %s\n", hako_asset_last_error());
        return 1;
    }
    hako_asset_start();
    hako_conductor_stop();
    return 0;
}
