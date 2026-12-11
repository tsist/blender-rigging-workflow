# SPDX-License-Identifier: GPL-3.0-or-later
"""Cross-platform build helper to compile bp_kernel.c into a native shared library.

By default this script looks for ``zig`` via ``--zig``, the ``ZIG_EXE``
environment variable, ``PATH``, or an optional workspace-local ``runtime/tools/zig``
directory, and emits ``bp_kernel_win64.dll`` (Windows), ``bp_kernel_linux64.so``
(Linux), or ``bp_kernel_macos.dylib`` (macOS). If no native binary is built,
``native_bridge.py`` transparently falls back to the vectorized NumPy solver.
"""
from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE / "bp_kernel.c"


def default_output_and_target() -> tuple[Path, str | None]:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == "windows":
        return HERE / "bp_kernel_win64.dll", "x86_64-windows-gnu"
    if sys_name == "darwin":
        arch = "aarch64" if ("arm" in machine or "aarch64" in machine) else "x86_64"
        return HERE / "bp_kernel_macos.dylib", f"{arch}-macos"
    arch = "aarch64" if ("arm" in machine or "aarch64" in machine) else "x86_64"
    return HERE / "bp_kernel_linux64.so", f"{arch}-linux-gnu"


def find_zig(explicit: str | None = None) -> Path | None:
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p
    env_zig = os.environ.get("ZIG_EXE")
    if env_zig:
        p = Path(env_zig)
        if p.is_file():
            return p
    w = shutil.which("zig")
    if w:
        return Path(w)
    # Check optional relative workspace tools directory without hardcoding machine paths
    for parent in HERE.parents:
        cand_root = parent / "runtime" / "tools" / "zig"
        if cand_root.is_dir():
            exe_name = "zig.exe" if platform.system().lower() == "windows" else "zig"
            for exe in cand_root.rglob(exe_name):
                if exe.is_file():
                    return exe
    return None


def main(argv: list[str] | None = None) -> int:
    out_default, target_default = default_output_and_target()
    parser = argparse.ArgumentParser(description="Compile bp_kernel.c using zig cc")
    parser.add_argument("--zig", help="Path to zig executable (or set ZIG_EXE / PATH)")
    parser.add_argument("--output", type=Path, default=out_default, help="Output shared library path")
    parser.add_argument("--target", default=target_default, help="Zig target triple")
    parser.add_argument("--mcpu", default="x86_64_v3", help="Target CPU tuning (x86_64 only)")
    args = parser.parse_args(argv)

    zig = find_zig(args.zig)
    if zig is None:
        print("zig executable not found; pass --zig, set ZIG_EXE, or install zig on PATH.", file=sys.stderr)
        return 1

    cmd = [str(zig), "cc", "-shared", "-O3", "-fno-math-errno"]
    if args.target:
        cmd.extend(["-target", args.target])
        if args.target.startswith("x86_64") and args.mcpu:
            cmd.append(f"-mcpu={args.mcpu}")
    if platform.system().lower() != "windows":
        cmd.append("-fPIC")
    cmd.extend([str(SRC), "-o", str(args.output)])

    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, check=False)
    if res.returncode != 0:
        return res.returncode

    for pat in ("*.lib", "*.pdb", "*.exp"):
        for extra in args.output.parent.glob(pat):
            extra.unlink()
    print("Built:", args.output, f"({args.output.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
