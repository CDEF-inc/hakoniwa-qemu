"""Line-trace course shared by the MuJoCo world and the line-sensor bridge.

An oval of black tape on a white floor, driven counter-clockwise: the
bottom straight runs along y = 0 from x = -L/2 to +L/2, and two half
circles of radius R join it to the top straight at y = 2R. The robot
starts at the origin heading +x.
"""

import math
import sys

L = 1.0        # straight length (m)
R = 0.5        # curve radius (m)
WIDTH = 0.03   # tape width (m)
ARC_SEGMENTS = 48


def world_xml():
    """The TB3 Burger world with the course instead of the obstacles."""
    geoms = []

    def strip(name, cx, cy, length, yaw):
        geoms.append(
            f'    <geom name="{name}" type="box" pos="{cx:.5f} {cy:.5f} 0.0005" '
            f'size="{length / 2:.5f} {WIDTH / 2:.5f} 0.0005" '
            f'euler="0 0 {yaw:.6f}" material="tape" contype="0" conaffinity="0"/>')

    strip("tape_bottom", 0.0, 0.0, L, 0.0)
    strip("tape_top", 0.0, 2 * R, L, 0.0)
    seg = math.pi * R / ARC_SEGMENTS * 1.02  # overlap a little: no gaps
    for side, cx in (("right", L / 2), ("left", -L / 2)):
        for i in range(ARC_SEGMENTS):
            a = (i + 0.5) * math.pi / ARC_SEGMENTS
            # Right curve from the bottom (-pi/2) up; left from the top down.
            ang = -math.pi / 2 + a if side == "right" else math.pi / 2 + a
            x = cx + R * math.cos(ang)
            y = R + R * math.sin(ang)
            strip(f"tape_{side}_{i:02d}", x, y, seg, ang + math.pi / 2)
    tape = "\n".join(geoms)
    return f"""<mujoco model="tb3_linetrace_world">
  <compiler angle="radian"/>
  <option timestep="0.001" gravity="0 0 -9.81" integrator="implicit"/>
  <visual>
    <global offwidth="320" offheight="240"/>
    <map znear="0.05" zfar="10"/>
  </visual>
  <asset>
    <material name="floor" rgba="0.95 0.95 0.93 1" reflectance="0"/>
    <material name="tape" rgba="0.05 0.05 0.05 1" reflectance="0"/>
    <material name="lens_mat" rgba="0.02 0.02 0.02 1"/>
  </asset>
  <worldbody>
    <light pos="0 0.5 3" dir="0 0 -1" diffuse="0.8 0.8 0.8"/>
    <geom name="ground" type="plane" size="5 5 0.05" pos="0 0 0" material="floor" friction="1.0"/>
{tape}
    <body name="base_footprint" pos="0 0 0.0">
      <freejoint/>
      <body name="base_link" pos="0 0 0.01">
        <inertial pos="0 0 0" quat="0.994532 -0.0072214 -0.0815456 -0.0648458" mass="0.825735" diaginertia="0.00221987 0.00211778 0.00200059"/>
        <geom size="0.07 0.07 0.0715" pos="-0.032 0 0.07" type="box" rgba="0.4 0.4 0.4 1"/>
        <body name="line_sensor" pos="0.06 0 0.01">
          <geom type="cylinder" size="0.008 0.004" rgba="1 0.5 0 1" contype="0" conaffinity="0"/>
        </body>
        <body name="wheel_left_link" pos="0 0.08 0.023" quat="0.707388 -0.706825 0 0">
          <inertial pos="0 0 0" quat="-0.000890159 0.706886 0.000889646 0.707326" mass="0.0284989" diaginertia="2.07126e-05 1.11924e-05 1.11756e-05"/>
          <joint name="wheel_left_joint" type="hinge" pos="0 0 0" axis="0 0 1"/>
          <geom size="0.033 0.009" type="cylinder" rgba="0.3 0.3 0.3 1" friction="2.0 0.005 0.0001"/>
        </body>
        <body name="wheel_right_link" pos="0 -0.08 0.023" quat="0.707388 -0.706825 0 0">
          <inertial pos="0 0 0" quat="-0.000890159 0.706886 0.000889646 0.707326" mass="0.0284989" diaginertia="2.07126e-05 1.11924e-05 1.11756e-05"/>
          <joint name="wheel_right_joint" type="hinge" pos="0 0 0" axis="0 0 1"/>
          <geom size="0.033 0.009" type="cylinder" rgba="0.3 0.3 0.3 1" friction="2.0 0.005 0.0001"/>
        </body>
        <body name="caster_back_link" pos="-0.081 0 0" quat="0.707388 -0.706825 0 0">
          <inertial pos="0 0 0" mass="0.005" diaginertia="0.001 0.001 0.001"/>
          <joint name="caster_back_ball_joint" type="ball" damping="0.0005" armature="0.00001"/>
          <geom size="0.01" pos="0 0 0" type="sphere" friction="0.02 0.001 0.001" solref="0.02 1" contype="0" conaffinity="0"/>
        </body>
        <body name="imu_link" pos="-0.032 0 0.068"/>
        <body name="base_scan" pos="-0.032 0 0.172">
          <inertial pos="0 0 0" mass="0.114" diaginertia="0.001 0.001 0.001"/>
          <geom size="0.055 0.01575" pos="0.015 0 -0.0065" type="cylinder" rgba="0.3 0.3 0.3 1"/>
        </body>
      </body>
    </body>
  </worldbody>
  <actuator>
    <velocity name="left_motor" joint="wheel_left_joint" kv="0.75" ctrllimited="true" ctrlrange="-12 12"/>
    <velocity name="right_motor" joint="wheel_right_joint" kv="0.75" ctrllimited="true" ctrlrange="-12 12"/>
  </actuator>
</mujoco>
"""


if __name__ == "__main__":
    sys.stdout.write(world_xml())
