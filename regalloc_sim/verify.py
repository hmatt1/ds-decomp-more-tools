"""Does the simulator reproduce the compiler? Nothing it says about other numberings counts unless it does."""
from __future__ import annotations

from dataclasses import dataclass

from .allocator import RegisterAllocator
from .io import Problem


@dataclass
class VerifyResult:
    nodes: int
    spilled: int
    order_checked: int
    order_wrong: list[tuple[int, int | None, int | None]]
    """(position, the compiler's node, the simulator's)"""
    colors_checked: int
    colors_wrong: list[tuple[int, int | None, int | None]]
    """(node, the compiler's register, the simulator's)"""

    @property
    def ok(self) -> bool:
        return bool(self.order_checked or self.colors_checked) and not self.order_wrong and not self.colors_wrong


def verify(problem: Problem) -> VerifyResult:
    """Compare simplify's order and select's registers with the ones in the dump.

    A node without a register in the dump (one that the compiler spilled) is not compared."""
    allocator = RegisterAllocator(problem.nodes, problem.config)
    stack, spilled = allocator.simplify()
    colors = allocator.select(stack)
    order = problem.order or []
    order_wrong = []
    if order:
        for i in range(max(len(order), len(stack))):
            real = order[i] if i < len(order) else None
            ours = stack[i] if i < len(stack) else None
            if real != ours:
                order_wrong.append((i, real, ours))
    known = {v: r for v, r in problem.colors.items()
             if v >= problem.config.first_virtual and not problem.nodes[v].coalesced}
    wrong = [(v, r, colors.get(v)) for v, r in sorted(known.items()) if colors.get(v) != r]
    return VerifyResult(len(stack), len(spilled), len(order), order_wrong, len(known), wrong)


def describe(result: VerifyResult) -> str:
    def line(label: str, checked: int, wrong: list, unit: str) -> str:
        if not checked:
            return f"  [skip] {label}: not in the dump"
        return f"  [{'FAIL' if wrong else ' ok '}] {label}: {len(wrong)} mismatches in {checked} {unit}"

    out = [f"Simulated {result.nodes} virtual registers, {result.spilled} spill candidate(s).",
           line("simplify order", result.order_checked, result.order_wrong, "nodes"),
           line("select colours", result.colors_checked, result.colors_wrong, "registers")]
    out += [f"         at position {i}: compiler v{real}, simulator v{ours}"
            for i, real, ours in result.order_wrong[:5]]
    out += [f"         v{v}: compiler r{real}, simulator {'no register' if ours is None else f'r{ours}'}"
            for v, real, ours in result.colors_wrong[:5]]
    if not result.order_checked and not result.colors_checked:
        out.append("FAILED: the dump has neither `order` nor registers, so there is nothing to compare.")
    else:
        out.append("PASSED: the simulator agrees with the compiler." if result.ok else
                   "FAILED: the simulator does not follow this compiler. Check the registers, K and the tie rule.")
    return "\n".join(out)
