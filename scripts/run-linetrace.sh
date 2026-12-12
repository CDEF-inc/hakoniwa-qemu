#!/bin/bash
# Line-trace demo: the Rust controller in QEMU's RX drives the MuJoCo
# TurtleBot3 of hakoniwa-mujoco-robots around an oval of tape.
#   run-linetrace.sh [SECONDS]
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
guest=$BUILD/rust/rx-none-elf/release/rx-linetrace
step_us=10000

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
head -c 16 /dev/zero > "$out/bios.bin"
cd "$out/pdu"
"$BUILD/linetrace-bridge" bridge.json $step_us > "$out/bridge.log" 2>&1 &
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
"$qemu" -M gdbsim-r5f562n8 -bios "$out/bios.bin" -display none \
    -serial none -monitor none -icount shift=7,sleep=off \
    -device loader,file="$guest",cpu-num=0 \
    -device hakoniwa-asset,asset=RxLineTrace,config=rx.json,robot=RX,addr=0xe00000,delta-us=$step_us,in-channel=0,out-channel=1,in-size=16,out-size=16 \
    > "$out/qemu.log" 2>&1 &
qemu_pid=$!
sleep 4
hako-cmd start > /dev/null 2>&1
echo "running for $seconds s; progress in $out/bridge.log"
sleep "$seconds"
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
