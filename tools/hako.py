#!/usr/bin/env python3
"""Build the Hakoniwa QEMU demos and verify plant determinism."""

import argparse
import json
import os
import platform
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
RX_RT_REV = "41e6f7dec29c7b04dba1f0f6cf16ad2c1458db72"  # Makefile's rx-rt pin
RX74_REV = "6b242ae7518a7c9176ce69e24658341b0627f8e2"  # Makefile's rx74-hal pin
# build.rx_board: the guest of each board, and its make target, built
# product and installed name.
BOARDS = {
    "gdbsim": ("rx-linetrace", "linetrace", "rx-linetrace.rom"),
    "ek-rx74m": ("rx74-linetrace", "linetrace-rx74", "rx74-linetrace.elf"),
}
CORE_SOURCES = (
    ("nlohmann_json_root", "json", "single_include/nlohmann/json.hpp"),
    ("cxxopts_root", "cxxopts", "include/cxxopts.hpp"),
)
# Each product is listed as (build path, install path, needs execute permission).
PRODUCTS = (
    ("qemu-build/qemu-system-rx", "bin/qemu-system-rx", True),
    ("plant", "bin/plant", True),
    ("rx-baremetal.elf", "share/hakoniwa-qemu/rx-baremetal.elf", False),
)
LINETRACE_PRODUCTS = (
    ("linetrace-bridge", "bin/linetrace-bridge", True),
    ("linetrace/linetrace_world.xml", "share/hakoniwa-qemu/linetrace/linetrace_world.xml", False),
)
LINETRACE_ASSETS = (
    "course.py", "pdu/bridge.json", "pdu/rx.json", "pdu/rx-pdutypes.json",
)


@dataclass(frozen=True)
class Settings:
    config: Path
    core: Path
    qemu: Path
    rx_gcc: str
    rx_rust: Path | None
    rx_toolchain: Path | None
    rx_cpu: str
    rx_board: str
    rx74m_sfrx: Path | None
    core_sources: tuple[Path | None, ...]
    build: Path
    prefix: Path

    @property
    def source_roots(self):
        return tuple(path for path in (self.core, self.qemu, self.rx_rust) if path is not None)

    @property
    def guest(self):
        return BOARDS[self.rx_board][0]

    @property
    def products(self):
        if not self.rx_toolchain:
            return PRODUCTS
        image = BOARDS[self.rx_board][2]
        return PRODUCTS + LINETRACE_PRODUCTS + ((image, f"share/hakoniwa-qemu/{image}", False),)


def load_settings(args):
    config = args.config.resolve()
    manifest = json.loads(config.read_text(encoding="utf-8"))

    def entry(section, key, *, default=None, required=True):
        table = manifest.get(section, {})
        if not isinstance(table, dict):
            raise ValueError(f"{config}: {section} must be an object")
        value = table.get(key, default)
        if value is None and not required:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{config}: set {section}.{key} to a nonempty string")
        return value

    def path_entry(section, key, *, required=True):
        value = entry(section, key, required=required)
        return (ROOT / Path(value).expanduser()).resolve() if value is not None else None

    if not isinstance(manifest, dict):
        raise ValueError(f"{config}: the manifest must be an object")
    rx_gcc = entry("toolchains", "rx_gcc")
    # Only a bare manifest value names a command on PATH.
    if "/" in rx_gcc:
        rx_gcc = str((ROOT / Path(rx_gcc).expanduser()).resolve())
    build = args.build_dir.resolve()
    prefix = args.install_dir or os.environ.get("HAKONIWA_RECIPE_INSTALL") or build / "install"
    rx_toolchain = path_entry("toolchains", "rx_rust", required=False)
    rx_rust = path_entry("paths", "rx_rust_root", required=False)
    if rx_toolchain and not rx_rust:
        raise ValueError(f"{config}: set paths.rx_rust_root when toolchains.rx_rust is set")
    rx_board = entry("build", "rx_board", default="gdbsim")
    if rx_board not in BOARDS:
        raise ValueError(f"{config}: build.rx_board must be gdbsim or ek-rx74m")
    # The EK-RX74M's core is RXv3e; build.rx_cpu picks the gdbsim guest's.
    rx_cpu = entry("build", "rx_cpu", default="rxv3e" if rx_board == "ek-rx74m" else "rxv1")
    if rx_cpu not in ("rxv1", "rxv2", "rxv3", "rxv3e"):
        raise ValueError(f"{config}: build.rx_cpu must be rxv1, rxv2, rxv3 or rxv3e")
    if rx_board == "ek-rx74m" and rx_cpu != "rxv3e":
        raise ValueError(f"{config}: build.rx_cpu must be rxv3e (or unset) for ek-rx74m")
    rx74m_sfrx = path_entry("paths", "rx74m_sfrx", required=False)
    core_sources = tuple(path_entry("paths", key, required=False) for key, _, _ in CORE_SOURCES)
    return Settings(
        config,
        path_entry("paths", "hakoniwa_core_pro_root"),
        path_entry("paths", "qemu_root"),
        rx_gcc,
        rx_rust,
        rx_toolchain,
        rx_cpu,
        rx_board,
        rx74m_sfrx,
        core_sources,
        build,
        Path(prefix).resolve(),
    )


def has_file(path, executable=False):
    return path.is_file() and (not executable or os.access(path, os.X_OK))


def git_read(root, *args):
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", root, *args],
        env=os.environ | {"GIT_NO_LAZY_FETCH": "1"},
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def package_hint(debian, brew):
    if platform.system() == "Linux":
        return f" (Ubuntu package: {debian})"
    if platform.system() == "Darwin":
        return f" (Homebrew: {brew})" if brew else " (Xcode Command Line Tools)"
    return ""


def linetrace_prerequisites(settings, issues, revisions):
    root = settings.rx_rust
    key = "rx_rust_root"
    if not (root / ".git").exists():
        issues.append(f"paths.{key}: rx-rust checkout not found: {root}")
    elif shutil.which("git"):
        rev, crate = ((RX74_REV, "rx74-hal") if settings.rx_board == "ek-rx74m"
                      else (RX_RT_REV, "rx-rt"))
        try:
            head = git_read(root, "rev-parse", "HEAD")
            git_read(root, "cat-file", "-e", f"{rev}:crates/{crate}/Cargo.toml")
        except subprocess.CalledProcessError:
            issues.append(f"paths.{key}: {root} does not contain {crate} at {rev}")
        else:
            revisions[key] = {"root": str(root), "revision": head, "rx_rt_revision": RX_RT_REV}
            if settings.rx_board == "ek-rx74m":
                revisions[key]["rx74_revision"] = RX74_REV
    # rx74-pac generates its registers from e2 studio's RX74M.sfrx (not
    # redistributable): paths.rx74m_sfrx, or e2 studio's support files,
    # which its build script finds by itself.
    if settings.rx74m_sfrx and not settings.rx74m_sfrx.is_file():
        issues.append(f"paths.rx74m_sfrx: not found: {settings.rx74m_sfrx}")

    bin_dir = settings.rx_toolchain / "bin"
    missing = [str(bin_dir / name) for name in ("rustc", "cargo", "rx-elf-objcopy")
               if not has_file(bin_dir / name, executable=True)]
    if missing:
        issues.append(f"toolchains.rx_rust: missing executables: {', '.join(missing)}")
    else:
        command = [bin_dir / "rustc", "--target", "rx-none-elf", "--print", "target-libdir"]
        try:
            target = subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError) as error:
            issues.append(f"toolchains.rx_rust: {command[0]} cannot resolve rx-none-elf: "
                          f"{getattr(error, 'stderr', None) or error}")
        else:
            if not target or not any(Path(target).glob("libcore-*.rlib")):
                issues.append(f"toolchains.rx_rust: rx-none-elf core library is missing from {target}")


def build_prerequisites(settings):
    issues = []
    notices = []
    for tool, debian, brew in (
        ("cmake", "cmake", "cmake"), ("ninja", "ninja-build", "ninja"),
        ("pkg-config", "pkg-config", "pkgconf"), ("make", "build-essential", None),
        ("git", "git", "git"), ("cc", "build-essential", None), ("c++", "build-essential", None),
    ):
        if not shutil.which(tool):
            issues.append(f"missing host tool: {tool}" + package_hint(debian, brew))
    if shutil.which("pkg-config"):
        packages = [("glib-2.0", "libglib2.0-dev", "glib"), ("pixman-1", "libpixman-1-dev", "pixman")]
        if platform.system() == "Linux":
            packages.append(("zlib", "zlib1g-dev", None))
        for package, debian, brew in packages:
            if subprocess.run(["pkg-config", "--exists", package]).returncode:
                issues.append(f"pkg-config cannot find {package}" + package_hint(debian, brew))

    for (key, _, header), root in zip(CORE_SOURCES, settings.core_sources):
        if root is None:
            notices.append(f"paths.{key}: not set (Core configure will use FetchContent)")
        elif not all((root / file).is_file() for file in ("CMakeLists.txt", header)):
            issues.append(f"paths.{key}: unpacked source not found at {root}")

    sources = (
        ("hakoniwa_core_pro_root", settings.core, (
            "CMakeLists.txt", CORE_DEFAULTS, "hakoniwa-core-cpp/src/CMakeLists.txt",
        )),
        ("qemu_root", settings.qemu, (
            "configure", "meson.build", "configs/targets/rx-softmmu.mak",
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

    if "qemu_root" in revisions:
        subprojects = settings.qemu / "subprojects"
        if not (subprojects / "keycodemapdb/meson.build").is_file():
            notices.append("QEMU keycodemapdb: configure will fetch the pinned subproject")
        if not (subprojects / "dtc/meson.build").is_file():
            notices.append("QEMU libfdt: configure will fetch pinned dtc if system libfdt is unavailable")

    if not shutil.which(settings.rx_gcc):
        issues.append(f"toolchains.rx_gcc: RX GCC is missing or not executable: {settings.rx_gcc}")
    if settings.rx_toolchain:
        if not shutil.which("tar"):
            issues.append("missing host tool: tar" + package_hint("tar", None))
        linetrace_prerequisites(settings, issues, revisions)
    return issues, revisions, notices


def product_issues(settings, operation):
    selected = settings.products if operation == "install" else PRODUCTS
    products = [(settings.build / built, executable) for built, _, executable in selected]
    library_suffix = ".dylib" if platform.system() == "Darwin" else ".so"
    products += [(settings.prefix / f"lib/lib{name}{library_suffix}", False)
                 for name in ("assets", "conductor")]
    products += [(settings.prefix / "bin/hako-cmd", True),
                 (settings.prefix / "etc/cpp_core_config.json", False)]
    return [f"missing built product: {path} (run build first)"
            for path, executable in products if not has_file(path, executable)]


def validate_output_dir(directory, sources):
    if ROOT.is_relative_to(directory) or any(
        directory.is_relative_to(source) or source.is_relative_to(directory) for source in sources
    ):
        raise ValueError(f"output directory overlaps a source checkout: {directory}")


def output_path(settings, base, relative):
    path = base / relative
    resolved = path.resolve()
    if not resolved.is_relative_to(base):
        raise ValueError(f"output path leaves {base}: {path}")
    for source in settings.source_roots:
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
    env.update(TMPDIR=str(tmp), PYTHONDONTWRITEBYTECODE="1", GIT_NO_LAZY_FETCH="1")
    env.pop("DESTDIR", None)
    env.pop("CMAKE_INSTALL_MODE", None)
    foundation = env.get("HAKONIWA_FOUNDATION_INSTALL")
    if foundation:
        env["CMAKE_PREFIX_PATH"] = os.pathsep.join(
            filter(None, (foundation, env.get("CMAKE_PREFIX_PATH")))
        )
    return env


def linetrace_make_args(settings):
    return ["make", f"BUILD={settings.build}", f"HAKO_PREFIX={settings.prefix}",
            f"RX_RUST={settings.rx_rust}", f"RX_RT_REV={RX_RT_REV}",
            f"RX74_REV={RX74_REV}",
            f"RX_TOOLCHAIN={settings.rx_toolchain}", f"RX_CPU={settings.rx_cpu}",
            "RX_CARGO_FLAGS=--frozen"]


def stage_linetrace(settings, env):
    # Cargo resolves the guest's relative rx-rt path from this writable copy.
    source = output_path(settings, settings.build, "linetrace-source")
    if source.exists():
        shutil.rmtree(source)
    for directory in ("build", "guests", "demos/linetrace"):
        (source / directory).mkdir(parents=True)
    shutil.copy2(ROOT / "Makefile", source)
    shutil.copy2(ROOT / "demos/linetrace/bridge.c", source / "demos/linetrace")
    shutil.copytree(ROOT / "guests" / settings.guest, source / "guests" / settings.guest,
                    ignore=shutil.ignore_patterns("target"))
    # The EK-RX74M guest takes rx-rt with rx74-hal and its PAC crates.
    if settings.rx_board == "ek-rx74m":
        name, rev, check = "rx74-crates", RX74_REV, "rx74-hal/Cargo.toml"
    else:
        name, rev, check = "rx-rt", RX_RT_REV, "Cargo.toml"
    runtime = output_path(settings, settings.build, name)
    stamp = output_path(settings, settings.build, f"{name}/.rev-{rev}")
    (source / "build" / name).symlink_to(runtime, target_is_directory=True)
    run([*linetrace_make_args(settings), stamp], env, cwd=source)
    if not (runtime / check).is_file():
        raise ValueError(f"{name} at {rev} was not staged in {runtime}")


def resolved_configuration(settings, revisions):
    return {
        "config": str(settings.config), "build_dir": str(settings.build),
        "install_dir": str(settings.prefix), "paths": revisions,
        "rx_gcc": shutil.which(settings.rx_gcc), "qemu_target": "rx-softmmu",
        "core_sources": {name: str(root) if root is not None else None
                         for (_, name, _), root in zip(CORE_SOURCES, settings.core_sources)},
        "linetrace": {"toolchain": str(settings.rx_toolchain), "cpu": settings.rx_cpu,
                      "board": settings.rx_board,
                      "rx74m_sfrx": str(settings.rx74m_sfrx) if settings.rx74m_sfrx else None}
        if settings.rx_toolchain else None,
    }


def configure(settings, revisions, env):
    print("Configure may download pinned QEMU subprojects and Core's FetchContent sources.",
          flush=True)
    provenance = output_path(settings, settings.build, "resolved.json")
    provenance.unlink(missing_ok=True)
    core_build = output_path(settings, settings.build, "hakoniwa-build")
    mmap = output_path(settings, settings.build, "mmap")
    defaults = settings.core / CORE_DEFAULTS
    limits = [f"-D{line.strip()}" for line in defaults.read_text(encoding="utf-8").splitlines()
              if line.strip() and not line.lstrip().startswith("#")]
    core_deps = [f"-DFETCHCONTENT_SOURCE_DIR_{name.upper()}={root}" if root is not None
                 else f"-UFETCHCONTENT_SOURCE_DIR_{name.upper()}"
                 for (_, name, _), root in zip(CORE_SOURCES, settings.core_sources)]
    run([
        "cmake", "-S", settings.core, "-B", core_build,
        f"-DCMAKE_INSTALL_PREFIX={settings.prefix}", "-DCMAKE_INSTALL_LIBDIR=lib",
        f"-DHAKO_CORE_MMAP_PATH={mmap}",
        f"-DHAKO_CORE_CONFIG_INSTALL_DIR={settings.prefix / 'etc'}",
        f"-DHAKO_BUILD_DEFAULTS_FILE={defaults}", *limits, *core_deps,
        "-UFETCHCONTENT_FULLY_DISCONNECTED",
        "-DHAKO_CORE_PRO_BUILD_PYTHON_BINDINGS=OFF", "-DHAKO_ENABLE_GTEST=OFF",
        "-DHAKO_CORE_PRO_BUILD_EXAMPLES=OFF",
    ], env)
    configure_qemu(settings, env)
    if settings.rx_toolchain:
        stage_linetrace(settings, env)
    provenance.write_text(json.dumps(resolved_configuration(settings, revisions), indent=2) + "\n",
                          encoding="utf-8")
    print(f"Configured {provenance}", flush=True)


def configure_qemu(settings, env):
    # Meson writes wrap state into the QEMU source tree even for out-of-tree builds.
    source = output_path(settings, settings.build, "qemu-source")
    if source.exists():
        shutil.rmtree(source)
    # Skip git-ignored top-level directories such as an in-tree build/ (GBs);
    # nested ignored paths, such as fetched subprojects, are kept.
    ignored = {path.rstrip("/") for path in git_read(
        settings.qemu, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory",
    ).splitlines() if path.endswith("/") and "/" not in path.rstrip("/")}

    def skip(directory, names):
        top = Path(directory) == settings.qemu
        return [name for name in names if name == ".git" or (top and name in ignored)]

    shutil.copytree(settings.qemu, source, ignore=skip)
    qemu_build = output_path(settings, settings.build, "qemu-build")
    qemu_build.mkdir(exist_ok=True)
    fdt = "internal" if (source / "subprojects/dtc/meson.build").is_file() else "enabled"
    run([
        source / "configure", "--target-list=rx-softmmu", "--disable-docs", f"--enable-fdt={fdt}",
        f"--python={sys.executable}", f"--extra-cflags=-I{settings.prefix / 'include/hakoniwa'}",
        f"--extra-ldflags=-L{settings.prefix / 'lib'} -Wl,-rpath,{settings.prefix / 'lib'}",
    ], env, cwd=qemu_build)


def cargo_environment(settings, env):
    env = env | {"CARGO_HOME": str(output_path(settings, settings.build, "cargo-home")),
                 "RUSTC": str(settings.rx_toolchain / "bin/rustc")}
    if settings.rx74m_sfrx:
        env["RX74M_SFRX"] = str(settings.rx74m_sfrx)
    return env


def cargo_fetch_command(settings):
    guest = settings.build / "linetrace-source/guests" / settings.guest
    return (f"cd {shlex.quote(str(guest))} && "
            f"CARGO_HOME={shlex.quote(str(settings.build / 'cargo-home'))} "
            f"RUSTC={shlex.quote(str(settings.rx_toolchain / 'bin/rustc'))} "
            f"{shlex.quote(str(settings.rx_toolchain / 'bin/cargo'))} "
            "fetch --locked --target rx-none-elf")


def cargo_cache_issue(settings, env):
    """Whether the staged guest's locked dependencies are in cargo-home."""
    guest = output_path(settings, settings.build, f"linetrace-source/guests/{settings.guest}")
    if not guest.is_dir():
        return "line-trace guest is not staged (run configure first)"
    result = subprocess.run(
        [settings.rx_toolchain / "bin/cargo", "metadata", "--frozen", "--format-version", "1",
         "--filter-platform", "rx-none-elf"],
        cwd=guest, env=cargo_environment(settings, env), capture_output=True, text=True,
    )
    if result.returncode:
        return ("the guest's locked dependencies are not in cargo-home; fetch them with:\n  "
                + cargo_fetch_command(settings))
    return None


def build_linetrace(settings, env):
    source = output_path(settings, settings.build, "linetrace-source")
    output_path(settings, settings.build, "rust-rx74" if settings.rx_board == "ek-rx74m" else "rust")
    run([*linetrace_make_args(settings), BOARDS[settings.rx_board][1]],
        cargo_environment(settings, env), cwd=source)
    world = output_path(settings, settings.build, "linetrace/linetrace_world.xml")
    world.parent.mkdir(parents=True, exist_ok=True)
    xml = subprocess.check_output([sys.executable, ROOT / "demos/linetrace/course.py"],
                                  env=env)
    world.write_bytes(xml)


def build(settings, revisions, env):
    provenance = output_path(settings, settings.build, "resolved.json")
    if not provenance.is_file() or (
        json.loads(provenance.read_text(encoding="utf-8")) != resolved_configuration(settings, revisions)
    ):
        raise ValueError("run configure with the same manifest and directories before build")
    if settings.rx_toolchain:
        # Restage so that edits to the guest, bridge.c or the Makefile since
        # configure are built, and check the Cargo cache before the long builds.
        stage_linetrace(settings, env)
        issue = cargo_cache_issue(settings, env)
        if issue:
            raise ValueError(issue)
    jobs = env.get("JOBS") or str(os.cpu_count() or 1)
    core_build = output_path(settings, settings.build, "hakoniwa-build")
    for directory in ("bin", "lib", "etc", "include/hakoniwa", "share/hakoniwa"):
        output_path(settings, settings.prefix, directory)
    run(["cmake", "--build", core_build, "--parallel", jobs], env)
    run(["cmake", "--install", core_build], env)
    output_path(settings, settings.build, "mmap").mkdir(exist_ok=True)

    source = output_path(settings, settings.build, "qemu-source")
    qemu_build = output_path(settings, settings.build, "qemu-build")
    # Probe for the newly installed Core and reuse the wraps from configure.
    fdt = "internal" if (source / "subprojects/dtc/meson.build").is_file() else "system"
    run([
        qemu_build / "pyvenv/bin/meson", "setup", "--reconfigure", "--clearcache",
        "--wrap-mode=nodownload", f"-Dfdt={fdt}", qemu_build, source,
    ], env, cwd=qemu_build)
    if "hakoniwa.c" not in (qemu_build / "build.ninja").read_text(encoding="utf-8"):
        raise ValueError(f"QEMU reconfigure did not find Hakoniwa in {settings.prefix}")
    for artifact, _, _ in settings.products:
        output_path(settings, settings.build, artifact)
    run(["ninja", "-j", jobs], env, cwd=qemu_build)
    run(["make", f"BUILD={settings.build}", f"HAKO_PREFIX={settings.prefix}",
         f"RX_GCC={shlex.quote(shutil.which(settings.rx_gcc))}"], env)
    if settings.rx_toolchain:
        build_linetrace(settings, env)


def install(settings):
    files = [(settings.build / built, installed) for built, installed, _ in settings.products]
    if settings.rx_toolchain:
        files.extend((ROOT / "demos/linetrace" / path, f"share/hakoniwa-qemu/linetrace/{path}")
                     for path in LINETRACE_ASSETS)
    for source, installed in files:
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

    if sys.argv[1:2] == ["toolchain"]:
        sys.dont_write_bytecode = True
        from hako_toolchain import main as toolchain_main
        return toolchain_main(sys.argv[2:])

    parser = argparse.ArgumentParser(description=__doc__, epilog="RX toolchain setup: %(prog)s toolchain --help")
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
            validate_output_dir(directory, settings.source_roots)

        operation = args.doctor_for or args.command
        if (args.command == "doctor" or operation in ("build", "install", "configure")) and not settings.rx_toolchain:
            print("Line trace: not configured (set toolchains.rx_rust and paths.rx_rust_root)",
                  flush=True)
        if operation in ("install", "smoke", "test"):
            issues = product_issues(settings, operation)
            if operation != "install":
                for tool, debian, brew in (("bash", "bash", "bash"), ("python3", "python3", "python"),
                                          ("pgrep", "procps", None), ("seq", "coreutils", "coreutils")):
                    if not shutil.which(tool):
                        issues.append(f"missing host tool: {tool}" + package_hint(debian, brew))
        else:
            issues, revisions, notices = build_prerequisites(settings)
            if args.command == "doctor" and settings.rx_toolchain and not issues:
                if (settings.build / "linetrace-source").is_dir():
                    issue = cargo_cache_issue(settings, os.environ.copy())
                    if issue:
                        issues.append(issue)
                else:
                    notices.append("line trace: after configure, fetch the guest's Cargo "
                                   "dependencies into cargo-home (see README)")
            if args.command == "doctor":
                for notice in notices:
                    print(notice, flush=True)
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
            if args.command == "build":
                build(settings, revisions, env)
            else:
                configure(settings, revisions, env)
        return 0
    except subprocess.CalledProcessError as error:
        print(f"{args.command}: command failed (exit {error.returncode})", file=sys.stderr)
        return error.returncode if error.returncode >= 0 else 128 - error.returncode
    except (OSError, ValueError) as error:
        print(f"{args.command}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
