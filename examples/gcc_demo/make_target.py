"""Build the demo's "ROM" from reference.c: build/target.bin and build/symbols.txt.

It is built here, not stored, because another version of GCC may write other instructions."""
import shutil
import subprocess
import sys
from pathlib import Path

import tomllib

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
PREFIX = "arm-none-eabi-"


def tool(name, *arguments):
    run = subprocess.run([PREFIX + name, *map(str, arguments)], cwd=HERE, capture_output=True, text=True)
    if run.returncode:
        sys.exit(f"{PREFIX}{name} failed:\n{run.stderr}")
    return run.stdout


def main():
    if not shutil.which(PREFIX + "gcc"):
        sys.exit("arm-none-eabi-gcc is not on the PATH (Debian, Ubuntu: apt install gcc-arm-none-eabi)")
    BUILD.mkdir(exist_ok=True)
    command = tomllib.loads((HERE / "multivariant.toml").read_text(encoding="utf-8"))["compiler"]["command"]
    flags = [word for word in command[1:] if word.startswith("-") and word != "-o"]  # the same flags as the variants
    tool("gcc", *flags, "reference.c", "-o", BUILD / "reference.o")
    tool("ld", "-Ttext=0x02000000", "-e", "mix_samples", BUILD / "reference.o", "-o", BUILD / "target.elf")
    tool("objcopy", "-O", "binary", "-j", ".text", BUILD / "target.elf", BUILD / "target.bin")
    (BUILD / "symbols.txt").write_text(tool("nm", "-S", BUILD / "target.elf"), encoding="utf-8")
    print(f"Built build/target.bin: {(BUILD / 'target.bin').stat().st_size} bytes of code, with "
          + tool("gcc", "--version").splitlines()[0])


if __name__ == "__main__":
    main()
