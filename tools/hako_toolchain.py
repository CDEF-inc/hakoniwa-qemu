"""Explicit RX toolchain downloads and source builds for hako.py."""

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from hako import ROOT, git_read, has_file, run, validate_output_dir


RELEASE = "https://github.com/CDEF-inc/rx-rust/releases/download/toolchain-2026-11-18"
LINUX_TOOLCHAIN = "rx-toolchain-x86_64-linux"
LINUX_SHA256 = "b2b00e94df6ea3e04b193a21d0a1c9160e8eea573cda654b185580df295a5823"
VERSIONS_SHA256 = "3f68a5b87dcf0d9a60f5b85f81da555dae6ff1733111108baaa5f4e8da611a92"
BINUTILS = "binutils-2.43"
BINUTILS_SHA256 = "b53606f443ac8f01d1d5fc9c39497f2af322d99e14cea5c0b4b124d630379365"
GCC = "gcc-14.2.0"
GCC_SHA256 = "a7b39bc69cbf9e25826c5a60ab26477001f7c08d85cec04bc0e29cabed6f3cc9"
RX_RUST_REV = "41e6f7dec29c7b04dba1f0f6cf16ad2c1458db72"
RUST_REV = "c8a52603902725289aef4abaf7352b5b9b56a82e"
RUST_SUBMODULES = ("src/llvm-project", "library/backtrace", "src/tools/cargo")
MAC_HOST = "aarch64-apple-darwin"


def work_path(work, relative):
    path = work / relative
    if not path.resolve().is_relative_to(work):
        raise ValueError(f"output path leaves {work}: {path}")
    return path


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(url, digest, dest):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(f"invalid pinned SHA-256 for {url}")
    if dest.is_file() and sha256(dest) == digest:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {url}", flush=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as staging:
        partial = Path(staging) / dest.name
        with urllib.request.urlopen(url, timeout=60) as response, partial.open("wb") as output:
            shutil.copyfileobj(response, output)
        if sha256(partial) != digest:
            raise ValueError(f"SHA-256 mismatch for {url}")
        partial.replace(dest)
    return dest


def unpack(archive, dest, patches=(), env=None):
    if dest.exists():
        raise ValueError(f"output already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as staging:
        with tarfile.open(archive, "r:xz") as stream:
            stream.extractall(staging, filter="data")
        source = Path(staging) / dest.name
        if not source.is_dir() or source.is_symlink():
            raise ValueError(f"{archive}: missing expected directory {dest.name}")
        for patch in patches:
            run(["patch", "-p1", "-i", patch], env, cwd=source)
        source.rename(dest)


def fetch_linux(work):
    name = f"{LINUX_TOOLCHAIN}.tar.xz"
    dest = work_path(work, LINUX_TOOLCHAIN)
    if dest.exists():
        raise ValueError(f"output already exists: {dest}")
    archive = download(f"{RELEASE}/{name}", LINUX_SHA256, work_path(work, f"downloads/{name}"))
    download(f"{RELEASE}/VERSIONS", VERSIONS_SHA256, work_path(work, "downloads/VERSIONS"))
    unpack(archive, dest)
    print(f"Set toolchains.rx_rust to {dest}")


def require_clean_revision(source, revision):
    if not (source / ".git").exists() or git_read(source, "rev-parse", "HEAD") != revision:
        raise ValueError(f"prepare the checkout at {source} at {revision}")
    if git_read(source, "status", "--porcelain", "--ignore-submodules=all"):
        raise ValueError(f"source has local changes: {source}")


def validate_sources(root, mac):
    require_clean_revision(root, RX_RUST_REV)
    if mac:
        rust = root / "rust"
        require_clean_revision(rust, RUST_REV)
        for relative in RUST_SUBMODULES:
            require_clean_revision(rust / relative, git_read(rust, "rev-parse", f"HEAD:{relative}"))


def build_gnu(work, source, env, make, mac):
    binutils = work_path(work, f"rx-gnu/src/{BINUTILS}")
    gcc = work_path(work, f"rx-gnu/src/{GCC}")
    patches = sorted(source.glob("scripts/patches/binutils-2.43-*.patch"))
    if not patches:
        raise ValueError(f"missing Binutils 2.43 RX patches in {source}")
    if not binutils.is_dir():
        name = f"{BINUTILS}.tar.xz"
        archive = download(f"https://ftp.gnu.org/gnu/binutils/{name}", BINUTILS_SHA256,
                           work_path(work, f"downloads/{name}"))
        unpack(archive, binutils, patches, env)
    if not gcc.is_dir():
        name = f"{GCC}.tar.xz"
        archive = download(f"https://ftp.gnu.org/gnu/gcc/{GCC}/{name}", GCC_SHA256,
                           work_path(work, f"downloads/{name}"))
        unpack(archive, gcc)

    prefix = work_path(work, "rx-gnu/install")
    binutils_build = work_path(work, "rx-gnu/binutils")
    gcc_build = work_path(work, "rx-gnu/gcc")
    for directory in (prefix, binutils_build, gcc_build):
        directory.mkdir(parents=True, exist_ok=True)
    common = ["--target=rx-elf", f"--prefix={prefix}", "--with-system-zlib", "--disable-nls",
              "--disable-werror"]
    jobs = env.get("JOBS") or str(os.cpu_count() or 1)
    run([binutils / "configure", *common, "--disable-gdb", "--disable-sim"], env, cwd=binutils_build)
    run([make, "-j", jobs, "MAKEINFO=true", "all-gas", "all-ld", "all-binutils"], env,
        cwd=binutils_build)
    run([make, "MAKEINFO=true", "install-gas", "install-ld", "install-binutils"], env,
        cwd=binutils_build)

    gcc_env = env | {"PATH": f"{prefix / 'bin'}{os.pathsep}{env['PATH']}"}
    options = []
    if mac:
        gcc_env.update(CC="clang", CXX="clang++")
        for name, formula in (("gmp", "gmp"), ("mpfr", "mpfr"), ("mpc", "libmpc")):
            location = subprocess.check_output(["brew", "--prefix", formula], env=env, text=True).strip()
            options.append(f"--with-{name}={location}")
    run([gcc / "configure", *common, "--enable-languages=c", "--without-headers", "--with-newlib",
         "--disable-libssp", "--disable-shared", "--disable-threads", "--disable-multilib",
         "--disable-bootstrap", *options], gcc_env, cwd=gcc_build)
    run([make, "-j", jobs, "MAKEINFO=true", "all-gcc"], gcc_env, cwd=gcc_build)
    run([make, "MAKEINFO=true", "install-gcc"], gcc_env, cwd=gcc_build)
    compiler = work_path(work, "rx-gnu/install/bin/rx-elf-gcc")
    run([compiler, "--version"], gcc_env)
    print(f"Set toolchains.rx_gcc to {compiler}")


def fetch_bootstrap(source, build):
    # This stage0 manifest and its checksums are pinned by RUST_REV.
    values = dict(line.split("=", 1) for line in (source / "src/stage0").read_text().splitlines()
                  if "=" in line and not line.startswith("#"))
    date, version, server = (values.get(key, "") for key in
                             ("compiler_date", "compiler_version", "dist_server"))
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not re.fullmatch(r"[\w.-]+", version):
        raise ValueError("missing pinned compiler date or version in Rust src/stage0")
    for package in ("rustc", "rust-std", "cargo"):
        name = f"{package}-{version}-{MAC_HOST}.tar.xz"
        path = f"dist/{date}/{name}"
        download(f"{server}/{path}", values.get(path, ""), work_path(build, f"cache/{date}/{name}"))


def build_rust(work, source, env):
    toolchain = work_path(work, "rx-rust-toolchain")
    llvm = work_path(work, "rx-rust-toolchain/llvm")
    build = work_path(work, "rx-rust-toolchain/rust-build")
    rust = work_path(work, "rx-rust-toolchain/rust-source")
    toolchain.mkdir(exist_ok=True)
    if not rust.is_dir():
        # Bootstrap can generate files beside x.py. Keep these out of the checkout.
        with tempfile.TemporaryDirectory(dir=toolchain) as staging:
            copy = Path(staging) / rust.name
            shutil.copytree(source / "rust", copy, symlinks=True, ignore=shutil.ignore_patterns(".git"))
            copy.rename(rust)

    fetch_bootstrap(rust, build)
    run(["cmake", "-S", rust / "src/llvm-project/llvm", "-B", llvm, "-G", "Ninja",
         "-DCMAKE_BUILD_TYPE=Release", "-DLLVM_TARGETS_TO_BUILD=AArch64",
         "-DLLVM_EXPERIMENTAL_TARGETS_TO_BUILD=RX", "-DLLVM_ENABLE_PROJECTS=lld",
         "-DLLVM_INCLUDE_TESTS=OFF", "-DLLVM_INCLUDE_BENCHMARKS=OFF", "-DLLVM_INCLUDE_EXAMPLES=OFF",
         "-DLLVM_ENABLE_TERMINFO=OFF", "-DLLVM_ENABLE_ZSTD=OFF", "-DLLVM_ENABLE_LIBXML2=OFF"], env)
    run(["ninja", "-C", llvm, "-j", env.get("RX_LLVM_JOBS") or "5", "llvm-config", "llvm-libraries",
         "lld", "llvm-objcopy"], env)

    bootstrap = (source / "scripts/bootstrap.toml.in").read_text(encoding="utf-8")
    bootstrap = bootstrap.replace("x86_64-unknown-linux-gnu", MAC_HOST)
    bootstrap = bootstrap.replace('"@ROOT@/build/llvm/bin/llvm-config"',
                                  json.dumps(str(llvm / "bin/llvm-config")))
    config = work_path(work, "rx-rust-toolchain/bootstrap.toml")
    config.write_text(bootstrap, encoding="utf-8")
    rust_env = env | {"CARGO_HOME": str(work_path(work, "cargo-home"))}
    run([sys.executable, "x.py", "build", "--config", config, "--build-dir", build,
         "--stage", "1", "library"], rust_env, cwd=rust)

    stage1 = build / MAC_HOST / "stage1"
    bin_dir = work_path(work, "rx-rust-toolchain/bin")
    linker = stage1 / f"lib/rustlib/{MAC_HOST}/bin/rust-lld"
    linker.parent.mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(exist_ok=True)
    for link, target in ((linker, llvm / "bin/lld"), (bin_dir / "rx-elf-objcopy", llvm / "bin/llvm-objcopy"),
                         (bin_dir / "cargo", build / MAC_HOST / "stage0/bin/cargo")):
        if not has_file(target, executable=True):
            raise ValueError(f"missing toolchain product: {target}")
        link.unlink(missing_ok=True)
        link.symlink_to(target)
    compiler = bin_dir / "rustc"
    compiler.unlink(missing_ok=True)
    compiler.write_text(
        f'#!/bin/sh\nexec {shlex.quote(str(stage1 / "bin/rustc"))} '
        f'--sysroot {shlex.quote(str(stage1))} "$@"\n', encoding="utf-8",
    )
    compiler.chmod(0o755)
    target_libdir = subprocess.check_output(
        [compiler, "--target", "rx-none-elf", "--print", "target-libdir"], env=rust_env, text=True,
    ).strip()
    if not target_libdir or not any(Path(target_libdir).glob("libcore-*.rlib")):
        raise ValueError(f"rx-none-elf core library is missing from {target_libdir}")
    print(f"Set toolchains.rx_rust to {toolchain}")
    print(f"This macOS Rust toolchain is tied to its build path: {toolchain}")


def main(argv):
    parser = argparse.ArgumentParser(prog="hako.py toolchain", description=__doc__)
    parser.add_argument("action", choices=("fetch", "build"))
    parser.add_argument("--build-dir", required=True, type=Path, help="toolchain workspace and output directory")
    parser.add_argument("--rx-rust-root", type=Path, default=ROOT.parent / "rx-rust",
                        help="caller-prepared rx-rust checkout for toolchain build")
    args = parser.parse_args(argv)
    work = args.build_dir.expanduser().resolve()
    source = args.rx_rust_root.expanduser().resolve()
    host = (platform.system(), platform.machine())
    mac = host == ("Darwin", "arm64")
    linux = host == ("Linux", "x86_64")

    try:
        validate_output_dir(work, (source, ROOT.parent / "hakoniwa-core-pro", ROOT.parent / "cdef-qemu"))
        if args.action == "fetch":
            if not linux:
                raise ValueError("the pinned prebuilt toolchain is for x86-64 Linux")
            print(f"Network: GitHub release toolchain-2026-11-18 (archive and VERSIONS).\n"
                  f"Output: verified downloads and extracted RX Rust toolchain under {work}", flush=True)
            fetch_linux(work)
        else:
            if not (mac or linux):
                raise ValueError("source builds require native Apple-silicon macOS or x86-64 Linux")
            make = "gmake" if mac else "make"
            tools = ["git", "patch", make, "cc", "c++"]
            if mac:
                tools.extend(("brew", "clang", "clang++", "cmake", "ninja"))
            missing = [tool for tool in tools if not shutil.which(tool)]
            if missing:
                raise ValueError(f"missing host tools: {', '.join(missing)}")
            validate_sources(source, mac)
            network = "GNU release archives"
            if mac:
                network += ", Rust stage0 downloads and Cargo dependencies"
            outputs = "GNU RX GCC and RX LLVM + Rust" if mac else "GNU RX GCC"
            print(f"Network: {network}.\nOutput: {outputs}, downloads and build files under {work}",
                  flush=True)
            tmp = work_path(work, "tmp")
            tmp.mkdir(parents=True, exist_ok=True)
            env = os.environ | {"TMPDIR": str(tmp), "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"}
            for variable in ("DESTDIR", "CMAKE_INSTALL_MODE", "DYLD_LIBRARY_PATH", "LD_LIBRARY_PATH"):
                env.pop(variable, None)
            build_gnu(work, source, env, make, mac)
            if mac:
                build_rust(work, source, env)
        return 0
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f"toolchain {args.action}: {getattr(error, 'stderr', None) or error}", file=sys.stderr)
        return 1
