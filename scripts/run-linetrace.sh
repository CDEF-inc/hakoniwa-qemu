#!/bin/bash
# Line-trace demo: the Rust controller in QEMU's RX drives the MuJoCo
# TurtleBot3 of hakoniwa-mujoco-robots around an oval of tape.
#   run-linetrace.sh [SECONDS]
# RX_CPU picks QEMU's core (default rxv1, the RX62N's); it must match the
# RX_CPU that `make linetrace` built the guest for.
# RX_BOARD=ek-rx74m runs the EK-RX74M guest of `make linetrace-rx74`
# instead, on QEMU's ek-rx74m: the sensor on its A/D converter and the
# wheels on its PWM pins (RX_CPU does not apply).
# MUJOCO_ROBOTS is a hakoniwa-mujoco-robots checkout built against
# $HAKO_PREFIX (docs/linetrace.md). HAKO_TB3_DISABLE_VIEWER=1 runs headless.
set -u
. "$(dirname "$0")/env.sh"
seconds=${1:-60}
mj=${MUJOCO_ROBOTS:-$ROOT/../hakoniwa/hakoniwa-mujoco-robots}
mj=$(cd "$mj" && pwd) || exit 1
out=$BUILD/linetrace
qemu=$QEMU_BUILD/qemu-system-rx
tb3=$mj/src/cmake-build/main_for_sample/tb3/tb3_sim
step_us=10000
asset_opts="asset=RxLineTrace,config=rx.json,robot=RX,delta-us=$step_us,in-channel=0,out-channel=1,in-size=16,out-size=16"
case ${RX_BOARD:-gdbsim} in
  gdbsim)
    guest=$BUILD/rx-linetrace.rom
    rx_cpu=${RX_CPU:-rxv1}
    case $rx_cpu in
      rxv1) cpu_opt=() ;;
      rxv2|rxv3|rxv3e) cpu_opt=(-cpu "$rx_cpu") ;;
      *) echo "RX_CPU must be rxv1, rxv2, rxv3 or rxv3e" >&2; exit 1 ;;
    esac
    # The guest reads and writes the PDUs at 0xE00000.
    machine=(-M gdbsim-r5f562n8 "${cpu_opt[@]}" -bios "$guest"
             -device "hakoniwa-asset,$asset_opts,addr=0xe00000")
    bridge_mode=()
    ;;
  ek-rx74m)
    guest=$BUILD/rx74-linetrace.elf
    # The sensor's voltage goes to AN000; the duties of PF05 (GTIOC8B,
    # left wheel) and P807 (GTIOC14B, right wheel) come back.
    # The lists need the JSON form of -device.
    machine=(-M ek-rx74m -kernel "$guest" -device "{\"driver\": \"hakoniwa-asset\",
        \"asset\": \"RxLineTrace\", \"config\": \"rx.json\", \"robot\": \"RX\",
        \"delta-us\": $step_us, \"in-channel\": 0, \"out-channel\": 1,
        \"in-size\": 16, \"out-size\": 16,
        \"in-map\": [\"0=/machine/mcu/adc/an0-uv\"],
        \"out-duty\": [\"0=/machine/mcu/port/pin[245]\", \"4=/machine/mcu/port/pin[135]\"]}")
    bridge_mode=(pwm)
    ;;
  *) echo "RX_BOARD must be gdbsim or ek-rx74m" >&2; exit 1 ;;
esac

for f in "$qemu" "$tb3" "$BUILD/linetrace-bridge" "$guest"; do
  [ -x "$f" ] || [ -f "$f" ] || { echo "missing $f; see docs/linetrace.md" >&2; exit 1; }
done
if pgrep -f "$BUILD/linetrace-bridge" > /dev/null || pgrep -f tb3_sim > /dev/null \
   || pgrep -f "hakoniwa-asset" > /dev/null; then
  echo "an earlier run is still alive" >&2
  exit 1
fi

# PDU definitions, the course world and a TB3 manifest that uses it.
mkdir -p "$out/pdu"
cp "$ROOT"/demos/linetrace/pdu/*.json "$mj/config/tb3-pdutypes.json" "$out/pdu/"
python3 "$ROOT/demos/linetrace/course.py" > "$mj/models/tb3/linetrace_world.xml" || exit 1
python3 - "$mj" <<'EOF' || exit 1
import json, sys
mj = sys.argv[1]
m = json.load(open(f"{mj}/config/assets/tb3-hakoniwa-asset.json"))
m["name"] = "tb3_linetrace_asset"
m["description"] = "TurtleBot3 Burger on the hakoniwa-qemu line-trace course."
m["model"] = "../../models/tb3/linetrace_world.xml"
m["components"] = [c for c in m["components"] if c["id"] != "color_camera"]
json.dump(m, open(f"{mj}/config/assets/tb3-linetrace-asset.json", "w"), indent=2)
EOF

hako-cmd recover > /dev/null 2>&1
# The bridge's conductor thread sleeps 100 us when the world time cannot
# move, instead of yielding in a loop: one core less, same speed.
export HAKO_CONDUCTOR_IDLE_SLEEP_USEC=${HAKO_CONDUCTOR_IDLE_SLEEP_USEC:-100}
# The assets (QEMU's device, the bridge and tb3_sim) sleep 100 us while
# they wait for the world time, instead of asking again at once (core-pro
# #121): about one core less each, same speed.
export HAKO_ASSET_IDLE_SLEEP_USEC=${HAKO_ASSET_IDLE_SLEEP_USEC:-100}
cd "$out/pdu"
"$BUILD/linetrace-bridge" bridge.json $step_us "${bridge_mode[@]}" > "$out/bridge.log" 2>&1 &
bridge=$!
sleep 1
# tb3_sim: no conductor of its own, no gamepad deadzone, and a TB3 that
# can follow the controller's turn commands.
(cd "$mj" && HAKO_TB3_DISABLE_CONDUCTOR_START=1 \
    HAKO_TB3_MANIFEST_PATH=config/assets/tb3-linetrace-asset.json \
    HAKO_TB3_COMMAND_DEADZONE=0 HAKO_TB3_MAX_YAW_RATE=2.5 \
    HAKO_TB3_MAX_YAW_ACCELERATION=20 HAKO_TB3_MAX_LINEAR_ACCELERATION=1 \
    exec "$tb3") > "$out/tb3.log" 2>&1 &
tb3_pid=$!
"$qemu" "${machine[@]}" -display none -serial none -monitor none \
    -icount shift=7,sleep=off > "$out/qemu.log" 2>&1 &
qemu_pid=$!

# A process that exits before the stop is a failed run: report it with
# its exit status and the end of its log.
failed=0
check_alive() {
  local name pid log st
  for name in bridge tb3_sim qemu; do
    case $name in
      bridge) pid=$bridge log=bridge.log ;;
      tb3_sim) pid=$tb3_pid log=tb3.log ;;
      qemu) pid=$qemu_pid log=qemu.log ;;
    esac
    kill -0 $pid 2>/dev/null && continue
    wait $pid 2>/dev/null
    st=$?
    echo "$name exited early (status $st); end of $out/$log:" >&2
    tail -5 "$out/$log" >&2
    failed=1
  done
  return $failed
}

sleep 4
if check_alive; then
  hako-cmd start > /dev/null 2>&1
  echo "running for $seconds s; progress in $out/bridge.log"
  for i in $(seq "$seconds"); do
    sleep 1
    check_alive || break
  done
fi
hako-cmd stop > /dev/null 2>&1
sleep 1
hako-cmd reset > /dev/null 2>&1
for i in $(seq 50); do
  kill -0 $qemu_pid 2>/dev/null || kill -0 $bridge 2>/dev/null || break
  sleep 0.1
done
kill $tb3_pid 2>/dev/null
sleep 1
kill -9 $qemu_pid $bridge $tb3_pid 2>/dev/null
wait 2>/dev/null
grep '^t=' "$out/bridge.log" | tail -3
[ $failed = 0 ] || exit 1
# The trace must show simulated time going on (QEMU runs at about 0.85x
# real time) and the guest handling steps.
awk -v need="$seconds" '/^t=/ { t = $2; for (i = 1; i <= NF; i++) if ($i ~ /^steps=/) s = substr($i, 7) }
     END { if (t + 0 < need / 2 || s + 0 == 0) {
             printf "trace ends at t=%s s with steps=%s; expected t >= %s s\n", t, s, need / 2 > "/dev/stderr"
             exit 1 } }' "$out/bridge.log"
