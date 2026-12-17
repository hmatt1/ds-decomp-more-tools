#!/usr/bin/env python3
"""Compile many source variants of one function at once and score each against the original machine code.

    python multivariant.py SOURCE SPEC [--config multivariant.toml] [options]
    python multivariant.py SOURCE SPEC --dry-run 2

SOURCE is the unit that holds the draft function. SPEC is a Python file that says how to change it (DIMS). Every
combination of choices is one variant: a renamed copy of the draft, written after the draft in a temporary copy of
the unit. One compiler run takes many variants, so thousands take minutes. The README describes both input files.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import random
import re
import runpy
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomllib


class UserError(Exception):
    """Something in the input files or flags is wrong; the message says what to change."""


# ------------------------------------------------------------------------------------------------------------ config

@dataclass
class Target:
    """One block of original machine code and the address it is loaded at."""

    name: str
    path: Path
    base: int
    symbols: Path | None = None
    symbol_pattern: str = ""


@dataclass
class Config:
    root: Path = field(default_factory=Path.cwd)
    """The config file's folder: relative paths in it start here, and the compiler runs here."""
    compile_command: list[str] = field(default_factory=list)
    include_dirs: list[str] = field(default_factory=list)
    include_flag: str = "-I"
    timeout: float = 300.0
    disassemble_command: list[str] = field(default_factory=list)
    row_bytes: int = 4
    size_penalty: int = 1000
    targets: list[Target] = field(default_factory=list)


def _table(data: dict, name: str, known: set[str]) -> dict:
    table = data.get(name, {})
    if not isinstance(table, dict):
        raise UserError(f"config: [{name}] must be a table")
    unknown = sorted(set(table) - known)
    if unknown:
        raise UserError(f"config: unknown key {unknown[0]!r} in [{name}] (known: {', '.join(sorted(known))})")
    return table


def _strings(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise UserError(f'config: {where} must be a list of strings, e.g. ["gcc", "-O2"]')
    return value


def number(value: Any, where: str) -> int:
    """An address or size: an int, or a string such as "0x02000000"."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return int(str(value), 0)
    except ValueError:
        raise UserError(f"{where} must be a number such as 0x02000000, not {value!r}") from None


def load_config(path: Path) -> Config:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise UserError(f"cannot read the config {path}: {error.strerror}. See the README for an example.") from error
    except tomllib.TOMLDecodeError as error:
        raise UserError(f"{path} is not valid TOML: {error}") from error
    unknown = sorted(set(data) - {"compiler", "disassembler", "score", "target"})
    if unknown:
        raise UserError(f"config: unknown table {unknown[0]!r} (known: compiler, disassembler, score, target)")
    root = path.resolve().parent
    compiler = _table(data, "compiler", {"command", "include_dirs", "include_flag", "timeout"})
    disassembler = _table(data, "disassembler", {"command"})
    score = _table(data, "score", {"row_bytes", "size_penalty"})
    config = Config(
        root=root,
        compile_command=_strings(compiler.get("command", []), "compiler.command"),
        include_dirs=_strings(compiler.get("include_dirs", []), "compiler.include_dirs"),
        include_flag=str(compiler.get("include_flag", "-I")),
        timeout=number(compiler.get("timeout", 300), "config: compiler.timeout"),
        disassemble_command=_strings(disassembler.get("command", []), "disassembler.command"),
        row_bytes=number(score.get("row_bytes", 4), "config: score.row_bytes"),
        size_penalty=number(score.get("size_penalty", 1000), "config: score.size_penalty"),
    )
    if config.row_bytes < 1:
        raise UserError("config: score.row_bytes must be at least 1")
    entries = data.get("target", [])
    for i, entry in enumerate([entries] if isinstance(entries, dict) else entries, 1):
        unknown = sorted(set(entry) - {"name", "path", "base", "symbols", "symbol_pattern"})
        if unknown:
            raise UserError(f"config: unknown key {unknown[0]!r} in [[target]] number {i}")
        for key in ("path", "base"):
            if key not in entry:
                raise UserError(f"config: [[target]] number {i} has no {key!r}")
        if bool(entry.get("symbols")) != bool(entry.get("symbol_pattern")):
            raise UserError(f"config: [[target]] number {i} needs both 'symbols' and 'symbol_pattern', or neither")
        config.targets.append(Target(
            entry.get("name", f"target{i}"), root / entry["path"], number(entry["base"], "config: target base"),
            root / entry["symbols"] if entry.get("symbols") else None, entry.get("symbol_pattern", "")))
    return config


# -------------------------------------------------------------------------------------------------------------- spec

Transform = Callable[[str], str]


@dataclass
class Spec:
    dims: dict[str, dict[Any, Transform | str]]
    start: str
    base: list[tuple[str, str]]
    rom_address: int | None
    rom_size: int | None
    cut: Callable[[str], tuple[int, int]] | None
    declaration: str | None
    header: tuple[str, str] | None
    keep: Callable[[dict], bool] | None


def load_spec(path: Path, start: str | None = None, rom_address: str | None = None, rom_size: str | None = None,
              need_address: bool = True) -> Spec:
    """Run the spec file and check what it exports. The arguments replace START, ROMADDR and ROMSIZE."""
    if not path.is_file():
        raise UserError(f"no spec file {path}")
    try:
        names = runpy.run_path(str(path))
    except Exception as error:
        raise UserError(f"{path} failed to run: {type(error).__name__}: {error}") from error

    def wrong(text: str) -> UserError:
        return UserError(f"{path}: {text}")

    if "DIMS" not in names:
        raise wrong('it does not define DIMS, the dict {"dimension": {"choice": transform}}')
    dims, cut = names["DIMS"], names.get("cut")
    if not isinstance(dims, dict) or not dims:
        raise wrong("DIMS must be a dict with at least one dimension")
    if cut is not None and not callable(cut):
        raise wrong("cut must be a function: cut(draft) -> (start, end)")
    for name, choices in dims.items():
        if not isinstance(choices, dict) or not choices:
            raise wrong(f"DIMS[{name!r}] must be a dict with at least one choice")
        for key, choice in choices.items():
            if isinstance(choice, str) and cut is None:
                raise wrong(f"DIMS[{name!r}][{key!r}] is text to put where cut() says, but the spec has no cut")
            if not callable(choice) and not isinstance(choice, str):
                raise wrong(f"DIMS[{name!r}][{key!r}] must be a function (draft text) -> text, not "
                            f"{type(choice).__name__}")
    start = start or names.get("START")
    if not isinstance(start, str) or not start.strip():
        raise wrong("it does not define START, the draft's first line as it is in the source (or give --start)")
    address = rom_address or names.get("ROMADDR")
    if address is None and need_address:
        raise wrong("it does not define ROMADDR, the original function's address (or give --rom-addr)")
    size = rom_size or names.get("ROMSIZE")
    base = names.get("BASE", [])
    if not isinstance(base, list | tuple) or not all(
            isinstance(p, list | tuple) and len(p) == 2 and all(isinstance(s, str) for s in p) for p in base):
        raise wrong("BASE must be a list of (old text, new text) pairs")
    header = names.get("HDECL")
    if header is not None and not (isinstance(header, list | tuple) and len(header) == 2):
        raise wrong("HDECL must be a pair: (header path, the declaration's line in it)")
    if names.get("FILTER") is not None and not callable(names["FILTER"]):
        raise wrong("FILTER must be a function: FILTER({dimension: choice}) -> bool")
    return Spec(dims, start, [tuple(p) for p in base], None if address is None else number(address, "ROMADDR"),
                None if size is None else number(size, "ROMSIZE"), cut, names.get("DECL"),
                None if header is None else (str(header[0]), header[1]), names.get("FILTER"))


def function_end(text: str, start: int) -> int:
    """The offset after the `}` that closes the first `{` from start on. Comments and strings do not count."""
    tokens = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])+\'|[{}]', re.S)
    depth = 0
    for match in tokens.finditer(text, start):
        if match.group() == "{":
            depth += 1
        elif match.group() == "}":
            depth -= 1
            if depth == 0:
                return match.end()
    raise UserError("the braces of the function at START do not close")


@dataclass
class Variant:
    index: int
    choices: dict[str, Any]
    text: str


class Unit:
    """The source file, the draft in it, and the variants made from the draft."""

    def __init__(self, source: Path, spec: Spec) -> None:
        self.source, self.spec = source, spec
        try:
            text = source.read_text(encoding="utf-8")
        except OSError as error:
            raise UserError(f"cannot read {source}: {error.strerror}") from error
        for old, new in spec.base:
            if old not in text:
                raise UserError(f"BASE: {old[:60]!r} is not in {source}")
            text = text.replace(old, new)
        times = text.count(spec.start)
        if not times:
            raise UserError(f"START is not in {source}: {spec.start[:70]!r}")
        if times > 1:
            print(f"note: START is in {source.name} {times} times; using the first", file=sys.stderr)
        self.start = text.index(spec.start)
        self.end = function_end(text, self.start)
        self.text, self.draft = text, text[self.start:self.end]
        name = re.search(r"([A-Za-z_]\w*)\s*\(", spec.start)
        if not name:
            raise UserError(f"START has no function name followed by '(': {spec.start!r}")
        self.name = name.group(1)
        if spec.declaration and spec.declaration.strip("\n") + "\n" not in text:
            raise UserError(f"DECL is not a line of {source}: {spec.declaration.strip()!r}")

    def rename(self, text: str, index: int) -> str:
        return re.sub(rf"\b{re.escape(self.name)}(\s*\()", rf"{self.name}_mv{index}\1", text, count=1)

    def apply(self, choices: dict[str, Any]) -> str:
        """The draft with one combination of choices."""
        text = self.draft
        for dim, key in choices.items():
            choice = self.spec.dims[dim][key]
            if isinstance(choice, str):
                start, end = self.spec.cut(text)
                text = text[:start] + choice + text[end:]
            else:
                text = choice(text)
                if not isinstance(text, str):
                    raise TypeError(f"the transform returned {type(text).__name__}, not text")
        return text

    def whole(self, draft: str) -> str:
        """The unit with the draft replaced."""
        return self.text[:self.start] + draft + self.text[self.end:]

    def combined(self, variants: list[Variant]) -> str:
        """The unit with the variants written after the draft."""
        copies = "\n".join(self.rename(v.text, v.index) for v in variants)
        text = self.text[:self.end] + "\n" + copies + self.text[self.end:]
        return self.declare(text, self.spec.declaration, variants) if self.spec.declaration else text

    def declare(self, text: str, line: str, variants: list[Variant]) -> str:
        line = line.strip("\n") + "\n"
        return text.replace(line, line + "".join(self.rename(line, v.index) for v in variants), 1)


def combinations(spec: Spec, sample: int, seed: int) -> list[dict[str, Any]]:
    """Every combination that FILTER keeps, or a random sample of them."""
    names = list(spec.dims)
    every = (dict(zip(names, keys, strict=True)) for keys in itertools.product(*(spec.dims[n] for n in names)))
    kept = (c for c in every if spec.keep is None or spec.keep(c))
    if not sample:
        return list(kept)
    picked, rng = [], random.Random(seed)
    for i, choices in enumerate(kept):  # reservoir sampling: the whole product need not fit in memory
        if i < sample:
            picked.append(choices)
        elif (k := rng.randrange(i + 1)) < sample:
            picked[k] = choices
    return picked


# ------------------------------------------------------------------------------------------------- object and target

@dataclass
class Function:
    name: str
    code: bytes
    relocated: frozenset[int]
    """Offsets of bytes that the linker fills in; they are not compared."""


def read_functions(path: Path) -> list[Function]:
    """The functions of a 32- or 64-bit ELF relocatable object, in either byte order."""
    data = path.read_bytes()
    if data[:4] != b"\x7fELF":
        raise UserError(f"{path.name} is not an ELF object, the only format multivariant reads")
    wide, order = data[4] == 2, "<" if data[5] == 1 else ">"
    machine, = struct.unpack_from(order + "H", data, 18)
    word = order + ("Q" if wide else "I")
    table_at, = struct.unpack_from(word, data, 0x28 if wide else 0x20)
    entry_size, count = struct.unpack_from(order + "HH", data, 0x3A if wide else 0x2E)
    # fields: name, type, flags, address, offset, size, link, info, alignment, entry size
    layout = order + ("IIQQQQIIQQ" if wide else "10I")
    sections = [struct.unpack_from(layout, data, table_at + i * entry_size) for i in range(count)]
    symbols = next((s for s in sections if s[1] == 2), None)
    if symbols is None:
        return []
    relocated: dict[int, set[int]] = {}
    for section in sections:
        if section[1] in (4, 9):  # RELA, REL
            step = (2 if section[1] == 9 else 3) * struct.calcsize(word)
            for at in range(section[4], section[4] + section[5], step):
                relocated.setdefault(section[7], set()).add(struct.unpack_from(word, data, at)[0])
    found = []
    names_at = sections[symbols[6]][4]
    for at in range(symbols[4], symbols[4] + symbols[5], 24 if wide else 16):
        if wide:
            name, info, _, section, value, size = struct.unpack_from(order + "IBBHQQ", data, at)
        else:
            name, value, size, info, _, section = struct.unpack_from(order + "IIIBBH", data, at)
        if info & 15 != 2 or not size or not 0 < section < count:  # only functions defined here
            continue
        if machine == 40:
            value &= ~1  # ARM: the low bit marks Thumb code
        label = data[names_at + name:data.index(b"\0", names_at + name)].decode("latin-1")
        body = sections[section][4] + value
        fixed = frozenset(where - value + k for where in relocated.get(section, ()) if value <= where < value + size
                          for k in range(4))
        found.append(Function(label, data[body:body + size], fixed))
    return found


def function_size(target: Target, address: int) -> int | None:
    """The function's size from the target's symbol file, when the config names one."""
    if not target.symbols:
        return None
    try:
        text = target.symbols.read_text(encoding="utf-8", errors="replace")
        pattern = re.compile(target.symbol_pattern, re.M)
    except OSError as error:
        raise UserError(f"cannot read the symbols {target.symbols}: {error.strerror}") from error
    except re.error as error:
        raise UserError(f"config: symbol_pattern is not a valid regular expression: {error}") from error
    if not {"addr", "size"} <= set(pattern.groupindex):
        raise UserError("config: symbol_pattern needs the groups (?P<addr>...) and (?P<size>...), both hexadecimal")
    return next((int(m["size"], 16) for m in pattern.finditer(text) if int(m["addr"], 16) == address), None)


def load_original(config: Config, address: int, size: int | None, name: str | None) -> bytes:
    """The original function's bytes."""
    if not config.targets:
        raise UserError("no original binary: add a [[target]] to the config, or give --rom and --rom-base")
    targets = [t for t in config.targets if name in (None, t.name)]
    if not targets:
        raise UserError(f"no target named {name!r} (known: {', '.join(t.name for t in config.targets)})")
    fits = []
    for target in targets:
        try:
            data = target.path.read_bytes()
        except OSError as error:
            raise UserError(f"cannot read the target {target.path}: {error.strerror}") from error
        if target.base <= address < target.base + len(data):
            fits.append((target, data))
    if not fits:
        raise UserError(f"address {address:#x} is in none of the targets: "
                        + ", ".join(f"{t.name} from {t.base:#x}" for t in targets))
    if len(fits) > 1:
        raise UserError(f"address {address:#x} is in several targets; choose one with --target: "
                        + ", ".join(t.name for t, _ in fits))
    target, data = fits[0]
    size = size or function_size(target, address)
    if not size:
        raise UserError(f"the size of the function at {address:#x} is not known: define ROMSIZE in the spec, give "
                        "--rom-size, or add symbols and symbol_pattern to the target")
    code = data[address - target.base:address - target.base + size]
    if len(code) != size:
        raise UserError(f"target {target.name} ends before the function does ({address:#x}, size {size:#x})")
    return code


def differing_rows(original: bytes, function: Function, row: int) -> list[int]:
    """Offsets of the rows that differ. Bytes that the linker fills in are skipped."""
    code = function.code
    return [at for at in range(0, max(len(original), len(code)), row)
            if any(i not in function.relocated and original[i:i + 1] != code[i:i + 1] for i in range(at, at + row))]


# ----------------------------------------------------------------------------------------------------------- compile

@dataclass
class Result:
    variant: Variant
    function: Function
    rows: int
    size_differs: bool
    score: int

    @property
    def exact(self) -> bool:
        return not self.rows and not self.size_differs

    def __str__(self) -> str:
        return "EXACT" if self.exact else f"{self.rows}{' + size' if self.size_differs else ''}"


class Runner:
    """Compiles chunks of variants in a temporary folder and scores the functions that come out."""

    def __init__(self, config: Config, unit: Unit, original: bytes, folder: Path) -> None:
        self.config, self.unit, self.original, self.folder = config, unit, original, folder
        self.failed: list[tuple[Variant, str]] = []
        if not config.compile_command:
            raise UserError("no compiler: set compiler.command in the config, or give --compiler")
        for word in ("{src}", "{out}"):
            if word not in " ".join(config.compile_command).replace("{outdir}", "{out}"):
                raise UserError(f"the compiler command must contain {word}")
        self.compiler = self.program(config.compile_command[0])

    def program(self, name: str) -> str:
        """A path relative to the config, or a program on the PATH."""
        local = self.config.root / name
        found = str(local) if local.is_file() else shutil.which(name)
        if not found:
            raise UserError(f"program not found: {name} (looked in {self.config.root} and on the PATH)")
        return found

    def command(self, source: Path, output: Path) -> list[str]:
        includes = []
        for folder in [source.parent, self.unit.source.resolve().parent, *self.config.include_dirs]:
            includes += [self.config.include_flag, str(folder)]
        values = {"{src}": source, "{out}": output, "{outdir}": output.parent, "{root}": self.config.root}
        words = [self.compiler]
        for word in self.config.compile_command[1:]:
            if word == "{includes}":
                words += includes
                continue
            for key, value in values.items():
                word = word.replace(key, str(value))
            words.append(word)
        return words

    def compile(self, variants: list[Variant], name: str) -> tuple[list[Function], str]:
        """The object's functions, or none and the compiler's message."""
        folder = self.folder / name
        folder.mkdir(parents=True)
        source, output = folder / self.unit.source.name, folder / (self.unit.source.stem + ".o")
        source.write_text(self.unit.combined(variants), encoding="utf-8")
        if self.unit.spec.header:
            path, line = self.unit.spec.header
            header = self.config.root / path
            if not header.is_file():
                raise UserError(f"HDECL: no header {header}")
            text = header.read_text(encoding="utf-8")
            if line.strip("\n") + "\n" not in text:
                raise UserError(f"HDECL: {line.strip()!r} is not a line of {header}")
            (folder / header.name).write_text(self.unit.declare(text, line, variants), encoding="utf-8")
        try:
            run = subprocess.run(self.command(source, output), cwd=self.config.root, capture_output=True, text=True,
                                 errors="replace", timeout=self.config.timeout)
        except subprocess.TimeoutExpired:
            return [], f"the compiler took longer than {self.config.timeout:g} s"
        message = (run.stdout + run.stderr).strip()
        if run.returncode or not output.is_file():
            return [], message or f"the compiler wrote no object (exit code {run.returncode})"
        return read_functions(output), message

    def run(self, variants: list[Variant], name: str) -> list[Result]:
        """Compile a chunk. One that fails is split in halves until the variants to blame are alone."""
        functions, message = self.compile(variants, name)
        if not functions:
            if len(variants) == 1:
                self.failed.append((variants[0], message))
                return []
            half = len(variants) // 2
            return self.run(variants[:half], name + "a") + self.run(variants[half:], name + "b")
        waiting = {v.index: v for v in variants}
        pattern = re.compile(re.escape(self.unit.name) + r"_mv(\d+)")
        results = []
        for function in functions:
            match = pattern.search(function.name)
            variant = waiting.pop(int(match.group(1)), None) if match else None
            if variant:
                results.append(self.score(variant, function))
        self.failed += [(v, "compiled, but the object has no function for it (static, or merged with another?)")
                        for v in waiting.values()]
        return results

    def score(self, variant: Variant, function: Function) -> Result:
        rows = len(differing_rows(self.original, function, self.config.row_bytes))
        size_differs = len(function.code) != len(self.original)
        return Result(variant, function, rows, size_differs, rows + size_differs * self.config.size_penalty)

    def disassemble(self, code: bytes, address: int, name: str) -> dict[int, str]:
        """Offset -> instruction, from objdump's lines: address, tab, bytes, tab, instruction."""
        path = self.folder / name
        path.write_bytes(code)
        command = [w.replace("{bin}", str(path)).replace("{addr}", hex(address))
                   for w in self.config.disassemble_command]
        run = subprocess.run([self.program(command[0]), *command[1:]], cwd=self.config.root, capture_output=True,
                             text=True, errors="replace", timeout=self.config.timeout)
        if run.returncode:
            raise UserError(f"the disassembler failed: {run.stderr.strip()}")
        rows = {}
        for line in run.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) > 2 and re.fullmatch(r"\s*[0-9a-fA-F]+:", parts[0]):
                rows[int(parts[0].strip(" :"), 16) - address] = " ".join(" ".join(parts[2:]).split())
        return rows


# ------------------------------------------------------------------------------------------------------------ output

def label(choices: dict[str, Any]) -> str:
    return ", ".join(f"{dim}={key if isinstance(key, str) else repr(key)}" for dim, key in choices.items())


def print_diff(runner: Runner, result: Result, address: int) -> None:
    """The original and the variant side by side."""
    original = runner.disassemble(runner.original, address, "original.bin")
    ours = runner.disassemble(result.function.code, address, "variant.bin")
    row = runner.config.row_bytes
    wrong = set(differing_rows(runner.original, result.function, row))
    width = max([len(text) for text in original.values()] + [8])
    print(f"\nOriginal and best variant side by side ({result}; !! marks a difference)")
    print(f"     {'offset':>6}  {'original':{width}}  variant")
    for at in sorted(set(ours) | set(original)):
        mark = "!!" if at - at % row in wrong else "  "
        print(f"  {mark} {at:6x}  {original.get(at, ''):{width}}  {ours.get(at, '')}".rstrip())


def json_key(key: Any) -> Any:
    if isinstance(key, tuple | list):
        return [json_key(k) for k in key]
    return key if isinstance(key, str | int | float | bool) or key is None else repr(key)


def json_choices(choices: dict[str, Any]) -> dict[str, Any]:
    return {str(dim): json_key(key) for dim, key in choices.items()}


def as_json(result: Result) -> dict:
    return {"variant": result.variant.index, "exact": result.exact, "rows": result.rows, "score": result.score,
            "size": len(result.function.code), "choices": json_choices(result.variant.choices)}


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="multivariant.py", formatter_class=argparse.RawDescriptionHelpFormatter,
                                description=__doc__)
    p.add_argument("source", type=Path, help="the unit that holds the draft function")
    p.add_argument("spec", type=Path, help="the Python file that exports DIMS, START and ROMADDR")
    p.add_argument("--config", type=Path, metavar="TOML",
                   help="project config (default: multivariant.toml in the current folder, if there is one)")
    g = p.add_argument_group("run")
    g.add_argument("--chunk", type=int, default=150, metavar="N", help="variants per compiler run (default: 150)")
    g.add_argument("--jobs", type=int, default=os.cpu_count() or 1, metavar="N",
                   help="compiler runs at the same time (default: all cores)")
    g.add_argument("--sample", type=int, default=0, metavar="N", help="only N random combinations (default: all)")
    g.add_argument("--seed", type=int, default=1, metavar="S", help="seed of --sample (default: 1)")
    g.add_argument("--dry-run", type=int, nargs="?", const=1, metavar="N",
                   help="print the first N whole transformed sources (default: 1) and stop; needs no compiler")
    g = p.add_argument_group("output")
    g.add_argument("--show", type=int, default=20, metavar="N", help="best results to print (default: 20)")
    g.add_argument("--diff", action="store_true", help="disassemble the best variant next to the original")
    g.add_argument("--json-out", type=Path, metavar="FILE", help="write all results; its `exact` lists the matches")
    g.add_argument("--save-best", type=Path, metavar="FILE", help="write the unit with the best variant as the draft")
    g.add_argument("--require-match", action="store_true", help="exit with 1 when no variant is exact")
    g = p.add_argument_group("instead of the spec's or the config's values")
    g.add_argument("--start", metavar="TEXT", help="START, the draft's first line")
    g.add_argument("--rom-addr", metavar="ADDR", help="ROMADDR, the original function's address")
    g.add_argument("--rom-size", metavar="SIZE", help="ROMSIZE, its size in bytes")
    g.add_argument("--rom", type=Path, metavar="FILE", help="the original binary")
    g.add_argument("--rom-base", metavar="ADDR", help="the address --rom is loaded at (default: 0)")
    g.add_argument("--target", metavar="NAME", help="which [[target]] to use when their addresses overlap")
    g.add_argument("--compiler", metavar="COMMAND", help="compiler command with {src}, {out} and {includes}")
    args = p.parse_args(argv)
    for name, least in (("chunk", 1), ("jobs", 1), ("sample", 0), ("show", 0), ("dry_run", 1)):
        value = getattr(args, name)
        if value is not None and value < least:
            p.error(f"--{name.replace('_', '-')} must be at least {least}")
    return args


def make_config(args: argparse.Namespace) -> Config:
    default = Path("multivariant.toml")
    config = load_config(args.config or default) if args.config or default.is_file() else Config()
    if args.compiler:
        words = shlex.split(args.compiler, posix=os.name != "nt")  # Windows paths keep their backslashes
        config.compile_command = [w.strip('"') for w in words]
    if args.rom:
        config.targets = [Target(args.rom.stem, args.rom.resolve(), number(args.rom_base or 0, "--rom-base"))]
        args.target = None
    return config


def make_variants(unit: Unit, args: argparse.Namespace) -> tuple[list[Variant], int, list[str]]:
    """The variants, the number of combinations, and why some could not be made."""
    chosen = combinations(unit.spec, args.sample, args.seed)
    limit = args.dry_run or len(chosen)
    variants, problems = [], []
    for index, choices in enumerate(chosen):
        if len(variants) == limit:
            break
        try:
            variants.append(Variant(index, choices, unit.apply(choices)))
        except Exception as error:  # a transform that does not apply leaves its variant out
            problems.append(f"{label(choices)}: {type(error).__name__}: {error}")
    if not variants:
        raise UserError("no variant could be made" + (f"; the first problem: {problems[0]}" if problems else
                                                      ": FILTER keeps no combination"))
    return variants, len(chosen), problems


def dry_run(unit: Unit, variants: list[Variant], total: int) -> None:
    for i, variant in enumerate(variants, 1):
        print(f"===== variant {i} of {total}: {label(variant.choices)} =====")
        print(unit.whole(variant.text).rstrip() + "\n")
    print(f"Dry run: printed {len(variants)} of {total} variants, compiled nothing.")


def print_results(results: list[Result], show: int) -> None:
    if not results or not show:
        return
    print(f"\n  {'differing rows':>14}  {'size':>6}  choices")
    for r in results[:show]:
        print(f"  {str(r):>14}  {len(r.function.code):>6}  {label(r.variant.choices)}")
    if len(results) > show:
        print(f"  {'...':>14}  {len(results) - show} more (--show N, or --json-out FILE for all)")


def score_draft(runner: Runner, unit: Unit, index: int) -> Result:
    """The unchanged draft. When it does not compile, the config or BASE is wrong, not a variant."""
    draft = Variant(index, {}, unit.draft)
    functions, message = runner.compile([draft], "draft")
    if not functions:
        raise UserError(f"the unchanged draft does not compile:\n{message}")
    function = next((f for f in functions if f"{unit.name}_mv{index}" in f.name), None)
    if not function:
        raise UserError("the draft compiles, but the object does not hold it (is the function static?)")
    return runner.score(draft, function)


def run(args: argparse.Namespace) -> int:
    spec = load_spec(args.spec, args.start, args.rom_addr, args.rom_size, need_address=args.dry_run is None)
    unit = Unit(args.source, spec)
    variants, total, problems = make_variants(unit, args)
    if args.dry_run:
        dry_run(unit, variants, total)
        return 0
    config = make_config(args)
    if args.diff and not config.disassemble_command:
        raise UserError("--diff needs disassembler.command in the config")
    original = load_original(config, spec.rom_address, spec.rom_size, args.target)
    chunks = [variants[i:i + args.chunk] for i in range(0, len(variants), args.chunk)]
    print(f"Function  {unit.name} in {args.source}")
    print(f"Original  {spec.rom_address:#x}, {len(original)} bytes")
    print(f"Sweep     {len(variants)} variants, {len(chunks)} compiler run(s), up to {args.jobs} at a time")
    for name, choices in spec.dims.items():
        print(f"          {name}: {len(choices)} choice(s)")
    with tempfile.TemporaryDirectory(prefix="multivariant-") as temporary:
        runner = Runner(config, unit, original, Path(temporary).resolve())
        draft = score_draft(runner, unit, total)
        print(f"Draft     {draft} (differing rows before any change)", flush=True)
        began = time.perf_counter()
        with ThreadPoolExecutor(args.jobs) as pool:
            parts = pool.map(lambda job: runner.run(job[1], f"chunk{job[0]}"), enumerate(chunks))
            results = sorted((r for part in parts for r in part), key=lambda r: (r.score, r.variant.index))
        exact = [r for r in results if r.exact]
        print(f"\nScored {len(results)} variants in {time.perf_counter() - began:.1f} s. Exact matches: {len(exact)}.")
        if runner.failed:
            print(f"{len(runner.failed)} did not compile. The first message:\n{runner.failed[0][1]}")
        if problems:
            print(f"{len(problems)} could not be made. The first: {problems[0]}")
        print_results(results, args.show)
        if args.diff and results:
            print_diff(runner, results[0], spec.rom_address)
    if args.json_out:
        args.json_out.write_text(json.dumps({
            "function": unit.name, "rom_address": spec.rom_address, "rom_size": len(original),
            "draft": {"rows": draft.rows, "score": draft.score, "exact": draft.exact},
            "combinations": total, "scored": len(results),
            "exact": [as_json(r) for r in exact], "results": [as_json(r) for r in results],
            "failed": [{"choices": json_choices(v.choices), "message": m} for v, m in runner.failed],
            "not_made": problems}, indent=1) + "\n", encoding="utf-8")
        print(f"\nWrote {args.json_out}")
    if args.save_best and results:
        args.save_best.write_text(unit.whole(results[0].variant.text), encoding="utf-8")
        print(f"\nWrote {args.save_best}")
    return 1 if args.require_match and not exact else 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return run(args)
    except UserError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
