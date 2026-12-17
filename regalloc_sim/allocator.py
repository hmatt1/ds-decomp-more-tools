"""The graph-colouring engine: simplify, spill choice and select. No file access and no search here.

Typical use from a search script:

    problem = load_problem("dump.txt")
    allocator = RegisterAllocator(problem.nodes, problem.config, target={300: 1, 305: 2})
    allocator.score({305: 296.5})      # what if v305 had been numbered between v296 and v297?
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, fields
from typing import NamedTuple


@dataclass(frozen=True)
class AllocatorConfig:
    """What differs between compilers. The defaults are mwccarm 1.2 SP3 (ARM, general registers)."""

    caller_saved: tuple[int, ...] = (0, 1, 2, 3, 12, 14)
    """Registers that are free from the start."""
    callee_saved: tuple[int, ...] = (4, 5, 6, 7, 8, 9, 10)
    """Registers taken into use one at a time, in this order, when no register in use is free."""
    registers: int | None = None
    """K: a node with fewer than K neighbours can be simplified. None: the number of registers listed above."""
    first_virtual: int = 16
    """Nodes below this number are physical registers: coloured with their own number and never removed."""
    scan: str = "ascending"
    """Order in which simplify visits the virtual registers: "ascending" or "descending"."""
    spill_tie: str = "highest"
    """Which number is spilled when two nodes have the same cost / degree: "highest" or "lowest"."""
    color_choice: str = "lowest"
    """Which free register select takes: the "lowest" number, or the first "listed" in the two sets above."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "caller_saved", tuple(self.caller_saved))
        object.__setattr__(self, "callee_saved", tuple(self.callee_saved))
        for name, allowed in (("scan", ("ascending", "descending")), ("spill_tie", ("highest", "lowest")),
                              ("color_choice", ("lowest", "listed"))):
            if getattr(self, name) not in allowed:
                raise ValueError(f"config: {name} must be one of {', '.join(allowed)}, not {getattr(self, name)!r}")
        listed = self.caller_saved + self.callee_saved
        if len(set(listed)) != len(listed):
            raise ValueError("config: a register is listed twice in caller_saved / callee_saved")
        if self.registers is not None and self.registers < 1:
            raise ValueError("config: registers must be at least 1")

    @property
    def k(self) -> int:
        return len(self.caller_saved) + len(self.callee_saved) if self.registers is None else self.registers

    @classmethod
    def from_dict(cls, data: Mapping) -> AllocatorConfig:
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"config: unknown key {unknown[0]!r} (known: {', '.join(sorted(known))})")
        return cls(**data)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Node:
    """One virtual register (or a physical one, below first_virtual) of the interference graph."""

    neighbors: frozenset[int]
    cost: float = 0.0
    spill: str = "normal"
    """"normal" (cost / degree), "avoid" (only when nothing normal is left) or "never" (last of all)."""
    coalesced: bool = False
    """Merged into another node: skipped."""
    name: str = ""


class Score(NamedTuple):
    """Distance from the target colouring; lower is better and (0, 0) is a match."""

    target_wrong: int
    """Targeted virtual registers that do not get their register."""
    others_changed: int
    """Virtual registers without a target whose register is no longer the original one."""

    @property
    def total(self) -> int:
        return self.target_wrong + self.others_changed


class RegisterAllocator:
    """Simplify and select over one interference graph."""

    def __init__(self, nodes: Mapping[int, Node], config: AllocatorConfig | None = None,
                 target: Mapping[int, int] | None = None) -> None:
        self.nodes = dict(nodes)
        self.config = config or AllocatorConfig()
        self.target = dict(target or {})
        self.virtual = sorted(v for v in self.nodes if v >= self.config.first_virtual)
        missing = sorted(set(self.target) - set(self.virtual))
        if missing:
            raise ValueError(f"target: v{missing[0]} is not a virtual register of the graph")
        self._coalesced = {v for v in self.virtual if self.nodes[v].coalesced}
        self.baseline = self.color()
        self.others = [v for v in self.virtual if v not in self.target]

    def numbering(self, pos_map: Mapping[int, float] | None = None) -> list[int]:
        """The virtual registers in numbering order, those in pos_map moved to the position given there.

        A position is on the scale of the original numbers: 296.5 is between v296 and v297."""
        if not pos_map:
            return self.virtual
        return sorted(self.virtual, key=lambda v: pos_map.get(v, v))

    def simplify(self, order: Iterable[int] | None = None) -> tuple[list[int], list[int]]:
        """Remove every node. Returns the nodes in the order select colours them, and the spill candidates."""
        config, nodes, k = self.config, self.nodes, self.config.k
        left = [v for v in (self.virtual if order is None else order) if v not in self._coalesced]
        if config.scan == "descending":
            left.reverse()
        rank = {v: i for i, v in enumerate(left)}
        prefer_late = (config.spill_tie == "highest") == (config.scan == "ascending")
        degree = {v: len(n.neighbors) for v, n in nodes.items()}
        stack: list[int] = []
        spilled: list[int] = []

        def remove(v: int) -> None:
            for other in nodes[v].neighbors:
                degree[other] -= 1
            stack.append(v)

        while left:
            kept = []
            for v in left:
                if degree[v] < k:
                    remove(v)
                else:
                    kept.append(v)
            if len(kept) == len(left):
                victim = min(kept, key=lambda v: (self._spill_class(v), nodes[v].cost / max(degree[v], 1),
                                                  -rank[v] if prefer_late else rank[v]))
                remove(victim)
                spilled.append(victim)
                kept.remove(victim)
            left = kept
        stack.reverse()
        return stack, spilled

    def _spill_class(self, v: int) -> int:
        return ("normal", "avoid", "never").index(self.nodes[v].spill)

    def select(self, stack: Iterable[int]) -> dict[int, int | None]:
        """Colour the nodes in the order given. None: no register was left (the compiler would spill it)."""
        config = self.config
        available = list(config.caller_saved)
        claims = list(config.callee_saved)
        colors: dict[int, int | None] = {v: v for v in range(config.first_virtual)}
        result: dict[int, int | None] = {}
        for v in stack:
            used = {colors.get(other) for other in self.nodes[v].neighbors}
            free = [r for r in available if r not in used]
            if free:
                color = min(free) if config.color_choice == "lowest" else free[0]
            elif claims:
                color = claims.pop(0)
                available.append(color)
            else:
                color = None
            colors[v] = result[v] = color
        return result

    def color(self, pos_map: Mapping[int, float] | None = None) -> dict[int, int | None]:
        """Virtual register -> physical register, for the original numbering or a changed one."""
        return self.select(self.simplify(self.numbering(pos_map))[0])

    def score(self, pos_map: Mapping[int, float] | None = None) -> Score:
        """How far the colouring of this numbering is from the target."""
        colors = self.color(pos_map)
        return Score(sum(colors.get(v) != r for v, r in self.target.items()),
                     sum(colors.get(v) != self.baseline.get(v) for v in self.others))
