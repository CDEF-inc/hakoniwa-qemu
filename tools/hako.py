#!/usr/bin/env python3
"""Build and verify the Hakoniwa QEMU plant demo."""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config/build/default.json"
CORE_DEFAULTS = Path("cmake/hako_build_defaults.conf")
# Each product is listed as (build path, install path, needs execute permission).
PRODUCTS = (
    ("qemu-build/qemu-system-rx", "bin/qemu-system-rx", True),
    ("plant", "bin/plant", True),
    ("rx-baremetal.elf", "share/hakoniwa-qemu/rx-baremetal.elf", False),
)


@dataclass(frozen=True)
class Settings:
    config: Path
    core: Path
    qemu: Path
    rx_gcc: str
    build: Path
    prefix: Path


def load_settings(args):
    config = args.config.resolve()
    manifest = json.loads(config.read_text(encoding="utf-8"))

    def entry(section, key):
        try:
            value = manifest[section][key]
        except (KeyError, TypeError):
            value = None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{config}: set {section}.{key} to a nonempty string")
        return value

    rx_gcc = entry("toolchains", "rx_gcc")
    # Only a bare manifest value names a command on PATH.
    if "/" in rx_gcc:
        rx_gcc = str((ROOT / Path(rx_gcc).expanduser()).resolve())
    build = args.build_dir.resolve()
    prefix = args.install_dir or os.environ.get("HAKONIWA_RECIPE_INSTALL") or build / "install"
    return Settings(
        config,
        (ROOT / Path(entry("paths", "hakoniwa_core_pro_root")).expanduser()).resolve(),
        (ROOT / Path(entry("paths", "qemu_root")).expanduser()).resolve(),
        rx_gcc,
        build,
        Path(prefix).resolve(),
    )


def has_file(path, executable=False):
    return path.is_file() and (not executable or os.access(path, os.X_OK))


def git_read(root, *args):
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", root, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def build_prerequisites(settings):
    issues = []
    for tool in ("cmake", "ninja", "pkg-config", "make", "git", "cc", "c++"):
        if not shutil.which(tool):
            issues.append(f"missing host tool: {tool}")
    if shutil.which("pkg-config"):
        for package in ("glib-2.0", "pixman-1"):
            if subprocess.run(["pkg-config", "--exists", package]).returncode:
                issues.append(f"pkg-config cannot find {package}")

    sources = (
        ("hakoniwa_core_pro_root", settings.core, (
            "CMakeLists.txt", CORE_DEFAULTS, "hakoniwa-core-cpp/src/CMakeLists.txt",
        )),
        ("qemu_root", settings.qemu, (
            "configure", "meson.build", "configs/targets/rx-softmmu.mak",
            "subprojects/keycodemapdb/README",
        )),
    )
    revisions = {}
    for name, root, files in sources:
        if not root.is_dir():
            issues.append(f"paths.{name}: checkout not found: {root}")
            continue
        missing = [str(file) for file in files if not (root / file).is_file()]
        if name == "hakoniwa_core_pro_root":
            missing.extend(str(path) for path in ("hakoniwa-pdu-registry/pdu/types",
                                                 "hakoniwa-pdu-registry/pdu/offset")
                           if not (root / path).is_dir())
        else:
            if not any((root / "hw").rglob("hakoniwa.c")):
                missing.append("hw/**/hakoniwa.c")
            if not missing and not has_file(root / "configure", executable=True):
                issues.append(f"paths.{name}: configure is not executable: {root / 'configure'}")
        if missing or not (root / ".git").exists():
            issues.append(f"paths.{name}: incomplete or wrong checkout at {root} "
                          f"(missing {', '.join(missing or ['.git'])})")
            continue
        if shutil.which("git"):
            try:
                revision = git_read(root, "rev-parse", "HEAD")
                dirty = bool(git_read(root, "status", "--short"))
            except subprocess.CalledProcessError as error:
                issues.append(f"paths.{name}: {error.stderr.strip()}")
            else:
                revisions[name] = {"root": str(root), "revision": revision, "dirty": dirty}
                if dirty:
                    print(f"warning: using checkout with local changes: {root}", file=sys.stderr)

    if not shutil.which(settings.rx_gcc):
        issues.append(f"toolchains.rx_gcc: RX GCC is missing or not executable: {settings.rx_gcc}")
    return issues, revisions


def product_issues(settings):
    products = [(settings.build / built, executable) for built, _, executable in PRODUCTS]
    products += [(settings.prefix / "bin/hako-cmd", True),
                 (settings.prefix / "etc/cpp_core_config.json", False)]
    return [f"missing built product: {path} (run build first)"
            for path, executable in products if not has_file(path, executable)]


def output_path(settings, base, relative):
    path = base / relative
    resolved = path.resolve()
    if not resolved.is_relative_to(base):
        raise ValueError(f"output path leaves {base}: {path}")
    for source in (settings.core, settings.qemu):
        if resolved.is_relative_to(source):
            raise ValueError(f"output path is inside a dependency checkout: {path}")
    return path


def run(command, env, cwd=ROOT, *, check=True):
    command = [str(arg) for arg in command]
    print(f"+ {shlex.join(command)}", flush=True)
    return subprocess.run(command, cwd=cwd, env=env, check=check).returncode


def build_environment(settings):
    env = os.environ.copy()
    tmp = output_path(settings, settings.build, "tmp")
    tmp.mkdir(parents=True, exist_ok=True)
    env.update(TMPDIR=str(tmp), PYTHONDONTWRITEBYTECODE="1")
    env.pop("DESTDIR", None)
    env.pop("CMAKE_INSTALL_MODE", None)
    foundation = env.get("HAKONIWA_FOUNDATION_INSTALL")
    if foundation:
        env["CMAKE_PREFIX_PATH"] = os.pathsep.join(
            filter(None, (foundation, env.get("CMAKE_PREFIX_PATH")))
        )
    return env


def configure(settings, revisions, env):
    core_build = output_path(settings, settings.build, "hakoniwa-build")
    mmap = output_path(settings, settings.build, "mmap")
    defaults = settings.core / CORE_DEFAULTS
    limits = [f"-D{line.strip()}" for line in defaults.read_text(encoding="utf-8").splitlines()
              if line.strip() and not line.lstrip().startswith("#")]
    run([
        "cmake", "-S", settings.core, "-B", core_build,
        f"-DCMAKE_INSTALL_PREFIX={settings.prefix}", "-DCMAKE_INSTALL_LIBDIR=lib",
        f"-DHAKO_CORE_MMAP_PATH={mmap}",
        f"-DHAKO_CORE_CONFIG_INSTALL_DIR={settings.prefix / 'etc'}",
        f"-DHAKO_BUILD_DEFAULTS_FILE={defaults}", *limits,
        "-DHAKO_CORE_PRO_BUILD_PYTHON_BINDINGS=OFF", "-DHAKO_ENABLE_GTEST=OFF",
        "-DHAKO_CORE_PRO_BUILD_EXAMPLES=OFF",
    ], env)
    provenance = output_path(settings, settings.build, "resolved.json")
    provenance.write_text(json.dumps({
        "config": str(settings.config), "build_dir": str(settings.build),
        "install_dir": str(settings.prefix), "paths": revisions,
        "rx_gcc": shutil.which(settings.rx_gcc), "qemu_target": "rx-softmmu",
    }, indent=2) + "\n", encoding="utf-8")
    print(f"Configured {provenance}; QEMU configures once Core is installed.", flush=True)


def build(settings, env):
    jobs = env.get("JOBS") or str(os.cpu_count() or 1)
    core_build = output_path(settings, settings.build, "hakoniwa-build")
    for directory in ("bin", "lib", "etc", "include/hakoniwa", "share/hakoniwa"):
        output_path(settings, settings.prefix, directory)
    run(["cmake", "--build", core_build, "--parallel", jobs], env)
    run(["cmake", "--install", core_build], env)
    output_path(settings, settings.build, "mmap").mkdir(exist_ok=True)

    # Meson writes wrap state into the QEMU source tree even for out-of-tree builds.
    source = output_path(settings, settings.build, "qemu-source")
    if source.exists():
        shutil.rmtree(source)
    shutil.copytree(settings.qemu, source, ignore=shutil.ignore_patterns(".git"))
    qemu_build = output_path(settings, settings.build, "qemu-build")
    qemu_build.mkdir(exist_ok=True)
    run([
        source / "configure", "--target-list=rx-softmmu", "--disable-docs", "--disable-download",
        f"--python={sys.executable}", f"--extra-cflags=-I{settings.prefix / 'include/hakoniwa'}",
        f"--extra-ldflags=-L{settings.prefix / 'lib'} -Wl,-rpath,{settings.prefix / 'lib'}",
    ], env, cwd=qemu_build)
    if "hakoniwa.c" not in (qemu_build / "build.ninja").read_text(encoding="utf-8"):
        raise ValueError(f"QEMU configure did not find Hakoniwa in {settings.prefix}")
    for artifact, _, _ in PRODUCTS:
        output_path(settings, settings.build, artifact)
    run(["ninja", "-j", jobs], env, cwd=qemu_build)
    run(["make", f"BUILD={settings.build}", f"HAKO_PREFIX={settings.prefix}",
         f"RX_GCC={shlex.quote(shutil.which(settings.rx_gcc))}"], env)


def install(settings):
    for built, installed, _ in PRODUCTS:
        source = settings.build / built
        dest = output_path(settings, settings.prefix, installed)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if source.resolve() != dest.resolve():
            shutil.copy2(source, dest)
        print(dest)


def smoke(settings, env):
    output_path(settings, settings.build, "determinism")
    output_path(settings, settings.build, "mmap").mkdir(exist_ok=True)
    env.update(HAKO_BUILD_ABSOLUTE=str(settings.build), HAKO_PREFIX=str(settings.prefix),
               QEMU_BUILD=str(settings.build / "qemu-build"), JOBS=env.get("JOBS") or "1")
    start = time.monotonic()
    try:
        result = run([ROOT / "test/determinism.sh"], env, check=False)
        return result if result >= 0 else 128 - result
    finally:
        print(f"Determinism elapsed: {time.monotonic() - start:.2f} s", flush=True)


def main():
    if sys.version_info < (3, 12):
        print("tools/hako.py requires Python 3.12 or later", file=sys.stderr)
        return 2

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("doctor", "configure", "build", "test", "install", "smoke"))
    parser.add_argument("mode", nargs="?", choices=("determinism",))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--build-dir", type=Path, default=ROOT / "build")
    parser.add_argument("--install-dir", type=Path)
    parser.add_argument("--for", dest="doctor_for", choices=("install", "smoke"),
                        help="doctor: check products needed by the selected operation")
    args = parser.parse_intermixed_args()
    if args.mode and args.command != "smoke":
        parser.error("determinism mode is only valid with smoke")
    if args.doctor_for and args.command != "doctor":
        parser.error("--for is only valid with doctor")

    try:
        settings = load_settings(args)
        for directory in (settings.build, settings.prefix):
            if ROOT.is_relative_to(directory) or any(
                directory.is_relative_to(source) or source.is_relative_to(directory)
                for source in (settings.core, settings.qemu)
            ):
                raise ValueError(f"output directory overlaps a source checkout: {directory}")

        operation = args.doctor_for or args.command
        if operation in ("install", "smoke", "test"):
            issues = product_issues(settings)
            if operation != "install":
                for tool in ("bash", "python3", "pgrep"):
                    if not shutil.which(tool):
                        issues.append(f"missing host tool: {tool}")
        else:
            issues, revisions = build_prerequisites(settings)
        if issues:
            for issue in issues:
                print(f"{args.command}: {issue}", file=sys.stderr)
            return 1

        if args.command == "doctor":
            print(f"Ready for {args.doctor_for or 'build'} ({settings.config})")
        elif args.command == "install":
            install(settings)
        else:
            env = build_environment(settings)
            if args.command in ("test", "smoke"):
                return smoke(settings, env)
            configure(settings, revisions, env)
            if args.command == "build":
                build(settings, env)
        return 0
    except subprocess.CalledProcessError as error:
        print(f"{args.command}: command failed (exit {error.returncode})", file=sys.stderr)
        return error.returncode if error.returncode >= 0 else 128 - error.returncode
    except (OSError, ValueError) as error:
        print(f"{args.command}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
