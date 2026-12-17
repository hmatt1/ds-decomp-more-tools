"""Command line: python -m regalloc_sim --verify DUMP | --search DUMP | --show DUMP"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .allocator import AllocatorConfig, RegisterAllocator
from .io import DumpError, Problem, load_problem, load_target
from .search import random_search
from .verify import describe, verify


def _registers(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(r.strip().lstrip("r")) for r in text.split(",") if r.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a list such as 0,1,2,3,12,14") from None


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m regalloc_sim", description="Simulate a Chaitin-style "
                                "register allocator on an interference graph dumped from a compiler.")
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--verify", metavar="DUMP", help="check the simulator against the compiler's own result")
    action.add_argument("--search", metavar="DUMP", help="verify, then search for a numbering that gives the target")
    action.add_argument("--show", metavar="DUMP", help="print the colouring (needs no compiler result)")
    p.add_argument("--target", metavar="JSON", help='wanted registers, {"300": 1, ...}; default: the dump\'s own')
    p.add_argument("--json-out", metavar="FILE", help="write the result as JSON")
    c = p.add_argument_group("allocator (each replaces the dump's setting)")
    c.add_argument("--config", metavar="JSON", help="a file with any of the settings below, named with underscores")
    c.add_argument("--registers", type=int, metavar="K", help="colours for simplify (default: all registers listed)")
    c.add_argument("--caller-saved", type=_registers, metavar="LIST", help="free from the start, e.g. 0,1,2,3,12,14")
    c.add_argument("--callee-saved", type=_registers, metavar="LIST", help="claimed one by one, in this order")
    c.add_argument("--first-virtual", type=int, metavar="N", help="lowest virtual register number")
    c.add_argument("--scan", choices=("ascending", "descending"), help="order simplify visits the nodes")
    c.add_argument("--spill-tie", choices=("highest", "lowest"), help="node spilled when the costs are equal")
    c.add_argument("--color-choice", choices=("lowest", "listed"), help="which free register select takes")
    s = p.add_argument_group("search")
    s.add_argument("--restarts", type=int, default=16, help="random starts (default %(default)s)")
    s.add_argument("--steps", type=int, default=1500, help="steps per start (default %(default)s)")
    s.add_argument("--seed", type=int, default=1, help="default %(default)s")
    s.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="processes (default: all cores)")
    s.add_argument("--require-match", action="store_true", help="exit with 1 when no exact numbering is found")
    return p


def _load(args: argparse.Namespace) -> Problem:
    problem = load_problem(args.verify or args.search or args.show)
    settings = problem.config.to_dict()
    if args.config:
        try:
            data = json.loads(Path(args.config).read_text(encoding="utf-8"))
        except OSError as error:
            raise DumpError(f"{args.config}: cannot read: {error.strerror}") from error
        if not isinstance(data, dict):
            raise ValueError(f"{args.config}: must hold a JSON object")
        settings.update(data)
    for key in settings:
        value = getattr(args, key, None)
        if value is not None:
            settings[key] = value
    problem.config = AllocatorConfig.from_dict(settings)
    if args.target:
        problem.target = load_target(args.target)
    return problem


def _write(path: str | None, data: dict) -> None:
    if path:
        Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print(f"\nWrote {path}")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args, _load(args))
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


def _run(args: argparse.Namespace, problem: Problem) -> int:
    config = problem.config
    print(f"Allocator: K={config.k}, caller-saved {', '.join(f'r{r}' for r in config.caller_saved)}; "
          f"callee-saved {', '.join(f'r{r}' for r in config.callee_saved)}; spill ties: {config.spill_tie}\n")
    if args.show:
        allocator = RegisterAllocator(problem.nodes, config, problem.target)
        for v, r in sorted(allocator.baseline.items()):
            want = f"   wanted r{problem.target[v]}" if problem.target.get(v, r) != r else ""
            name = f"  {problem.nodes[v].name}" if problem.nodes[v].name else ""
            print(f"  v{v:<5} {'spilled' if r is None else f'r{r}'}{name}{want}")
        _write(args.json_out, {"colors": allocator.baseline})
        return 0

    print("Self-test against the compiler")
    result = verify(problem)
    print(describe(result))
    if args.verify:
        _write(args.json_out, {"ok": result.ok, "nodes": result.nodes, "order_mismatches": len(result.order_wrong),
                               "color_mismatches": len(result.colors_wrong)})
        return 0 if result.ok else 1
    if not result.ok:
        print("\nNo search: its results would mean nothing.")
        return 1

    allocator = RegisterAllocator(problem.nodes, config, problem.target)
    if not allocator.target:
        raise ValueError("a search needs a target colouring: --target FILE, or a target in the dump")
    start = allocator.score()
    print(f"\nTarget: {len(allocator.target)} registers; {start.target_wrong} are wrong with the compiler's numbering.")
    began = time.perf_counter()
    found = random_search(allocator, args.restarts, args.steps, args.seed, max(1, args.jobs))
    exact = [f for f in found if f.score.total == 0]
    print(f"Searched from {args.restarts} random starts in {time.perf_counter() - began:.1f} s: "
          f"{len(exact)} reached the target.")
    best = found[0]
    if exact:
        print("\nOne numbering that gives exactly the target (first to last):")
        order = [f"v{v}" for v in sorted(best.positions, key=best.positions.__getitem__)]
        for i in range(0, len(order), 12):
            print("  " + " ".join(order[i:i + 12]))
        print("\nSo the numbering alone can give these registers:")
        print("look for source that creates the values in such an order.")
    else:
        print(f"\nBest: {best.score.target_wrong} target registers wrong, {best.score.others_changed} others changed.")
    _write(args.json_out, {"exact": len(exact), "results": [
        {"target_wrong": f.score.target_wrong, "others_changed": f.score.others_changed,
         "positions": {str(v): round(p, 3) for v, p in f.positions.items()}} for f in found]})
    return 1 if args.require_match and not exact else 0
