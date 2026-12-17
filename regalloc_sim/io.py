"""Reading the simulator's input: a JSON file, or the text dump of a compiler's allocator (see the README)."""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .allocator import AllocatorConfig, Node


class DumpError(ValueError):
    """The input file is not what it should be; the message says where."""


@dataclass
class Problem:
    """One allocation round: the graph and, when the file has them, the compiler's own results."""

    nodes: dict[int, Node]
    config: AllocatorConfig = field(default_factory=AllocatorConfig)
    order: list[int] | None = None
    """The order in which the compiler's select coloured the nodes."""
    colors: dict[int, int] = field(default_factory=dict)
    """The register the compiler gave each node."""
    target: dict[int, int] = field(default_factory=dict)
    """The registers wanted."""


def load_problem(path: str | Path, config: AllocatorConfig | None = None) -> Problem:
    """Read a JSON or text dump. `config` replaces the file's own."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise DumpError(f"{path}: cannot read: {error.strerror}") from error
    try:
        problem = _parse_json(text) if text.lstrip().startswith("{") else _parse_text(text)
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise DumpError(f"{path}: {error}") from error
    if config:
        problem.config = config
    return problem


def load_target(path: str | Path) -> dict[int, int]:
    """Read a target colouring: {"300": 1, "305": 2}, virtual register to physical register."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return _int_map(data.get("target", data))
    except OSError as error:
        raise DumpError(f"{path}: cannot read: {error.strerror}") from error
    except (ValueError, TypeError, AttributeError) as error:
        raise DumpError(f"{path}: not a target colouring: {error}") from error


def _int_map(data: Mapping) -> dict[int, int]:
    return {int(str(k).lstrip("v")): int(str(v).lstrip("r")) for k, v in data.items()}


def _parse_json(text: str) -> Problem:
    data = json.loads(text)
    if ("nodes" in data) == ("live_ranges" in data):
        raise ValueError('needs either "nodes" (an interference graph) or "live_ranges"')
    raw: dict[int, dict] = {}
    if "nodes" in data:
        for entry in data["nodes"]:
            if "id" not in entry:
                raise ValueError(f'a node without "id": {entry}')
            number = int(entry["id"])
            if number in raw:
                raise ValueError(f"node {number} is there twice")
            raw[number] = {**entry, "neighbors": [int(n) for n in entry.get("neighbors", [])]}
    else:
        raw = _from_live_ranges(data["live_ranges"], data.get("costs", {}))
    return Problem(nodes=_build(raw), config=AllocatorConfig.from_dict(data.get("config", {})),
                   order=[int(v) for v in data["order"]] if "order" in data else None,
                   colors=_int_map(data.get("colors", {})), target=_int_map(data.get("target", {})))


def _from_live_ranges(ranges: Mapping, costs: Mapping) -> dict[int, dict]:
    """Two values interfere when their ranges [start, end) overlap."""
    spans = {int(str(v).lstrip("v")): [tuple(s) for s in spans] for v, spans in ranges.items()}
    for v, parts in spans.items():
        if any(len(p) != 2 or p[0] >= p[1] for p in parts):
            raise ValueError(f"live_ranges: v{v} needs a list of [start, end] pairs with start < end")
    cost = {int(str(v).lstrip("v")): c for v, c in costs.items()}
    numbers = sorted(spans)
    return {v: {"cost": cost.get(v, 1), "neighbors": [
        w for w in numbers if w != v and any(a < d and c < b for a, b in spans[v] for c, d in spans[w])
    ]} for v in numbers}


def _parse_text(text: str) -> Problem:
    """Lines `config key=value ...`, `node <id> key=value ...`, `order <id> ...`, `target <id>=<reg> ...`."""
    raw: dict[int, dict] = {}
    config: dict = {}
    order: list[int] | None = None
    colors: dict[int, int] = {}
    target: dict[int, int] = {}
    for number, line in enumerate(text.splitlines(), 1):
        words = line.split("#", 1)[0].split()
        if not words:
            continue
        try:
            if words[0] == "node":
                node = int(words[1])
                if node in raw:
                    raise ValueError(f"node {node} is there twice")
                values = dict(w.split("=", 1) for w in words[2:])
                unknown = sorted(set(values) - {"neighbors", "cost", "spill", "coalesced", "name", "reg"})
                if unknown:
                    raise ValueError(f"unknown field {unknown[0]!r}")
                if "reg" in values:
                    colors[node] = int(values.pop("reg"))
                raw[node] = {**values, "cost": float(values.get("cost", 0)),
                             "coalesced": values.get("coalesced", "0") == "1",
                             "neighbors": [int(n) for n in values.get("neighbors", "").split(",") if n]}
            elif words[0] == "order":
                order = (order or []) + [int(w) for w in words[1:]]
            elif words[0] == "target":
                target.update(_int_map(dict(w.split("=", 1) for w in words[1:])))
            elif words[0] == "config":
                for word in words[1:]:
                    key, value = word.split("=", 1)
                    if key in ("caller_saved", "callee_saved"):
                        config[key] = [int(r) for r in value.split(",") if r]
                    else:
                        config[key] = int(value) if value.isdigit() else value
            else:
                raise ValueError(f"unknown line type {words[0]!r} (known: config, node, order, target)")
        except (ValueError, IndexError) as error:
            raise ValueError(f"line {number}: {error}") from error
    if not raw:
        raise ValueError("no `node` lines; is this an allocator dump?")
    return Problem(_build(raw), AllocatorConfig.from_dict(config), order, colors, target)


def _build(raw: Mapping[int, Mapping]) -> dict[int, Node]:
    """Make the graph symmetric, so a file may name each edge once."""
    neighbors: dict[int, set[int]] = {v: set() for v in raw}
    for v, entry in raw.items():
        for other in entry["neighbors"]:
            if other not in neighbors:
                raise ValueError(f"node {v} has the neighbour {other}, which is not in the file")
            if other != v:
                neighbors[v].add(other)
                neighbors[other].add(v)
    nodes = {}
    for v, entry in raw.items():
        spill = entry.get("spill", "normal")
        if spill not in ("normal", "avoid", "never"):
            raise ValueError(f"node {v}: spill must be normal, avoid or never, not {spill!r}")
        nodes[v] = Node(frozenset(neighbors[v]), float(entry.get("cost", 0)), spill,
                        bool(entry.get("coalesced", False)), str(entry.get("name", "")))
    return nodes
