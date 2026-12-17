"""Which smallest renumbering gives the target registers? Moves one block of values, then (--pairs) two at once.

    python examples/regalloc/mn.py [--pairs] [--jobs N]

An example of a search script of your own on top of regalloc_sim. The data is one real case: the second colouring
round of a 2420-byte ARM function compiled by mwccarm 1.2 SP3 (round2.txt). target.json has the registers that the
original code uses in one block, where a vector is multiplied by a scalar and rounded.
"""
import argparse
import itertools
import multiprocessing
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))  # only needed because the example runs from inside the repository

from regalloc_sim import RegisterAllocator, load_problem, load_target  # noqa: E402
from regalloc_sim.search import move_blocks  # noqa: E402
from regalloc_sim.verify import verify  # noqa: E402

# The values of the block, by the instruction that makes them. A 64-bit value is a pair, low half first.
BLOCKS = {
    "y load and add": [299, 300], "y product": [297, 298], "y sum": [319, 320], "y rounded": [317],
    "z load": [305], "z product": [303, 304], "z sum": [323, 324], "z rounded": [321],
    "x load": [314], "x product": [312, 313], "x sum": [310, 311], "x rounded": [308],
    "second y load": [334], "second y product": [329, 330], "second y sum": [327, 328], "second y rounded": [325],
    "zero": [341], "constant 0x800": [710],
    "y and z products": [297, 298, 303, 304], "all of x": [308, 310, 311, 312, 313, 314],
}
# Where to put them: before everything, between any two values of the block, or after it.
POSITIONS = [100, 200, 290, *[n + 0.5 for n in range(296, 343)], 500, 709.5, 900]

_allocator = None


def load():
    return RegisterAllocator(*_inputs())


def _inputs():
    problem = load_problem(HERE / "round2.txt")
    return problem.nodes, problem.config, load_target(HERE / "target.json")


def start_worker():
    global _allocator
    _allocator = load()


def best_place(names):
    """The best positions for these blocks: (score, names, positions)."""
    blocks = [BLOCKS[n] for n in names]
    places = itertools.product(POSITIONS, repeat=len(names))
    return min((_allocator.score(move_blocks([*zip(blocks, p, strict=True)])).total, names, p) for p in places)


def report(title, results, show=8):
    print(f"\n{title}")
    for total, names, places in sorted(results)[:show]:
        moves = ", ".join(f"{n} to {p:g}" for n, p in zip(names, places, strict=True))
        print(f"  {total:3} registers wrong: {moves}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pairs", action="store_true", help="also move every two blocks (several minutes)")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    args = parser.parse_args()

    result = verify(load_problem(HERE / "round2.txt"))
    if not result.ok:
        sys.exit("the simulator does not reproduce the dump")
    print(f"Self-test passed: {result.nodes} nodes, 0 mismatches.")
    print(f"Without any move: {load().score().total} registers wrong.")
    with multiprocessing.Pool(args.jobs, start_worker) as pool:
        report("One block moved", pool.map(best_place, [(n,) for n in BLOCKS]))
        if args.pairs:
            report("Two blocks moved", pool.map(best_place, list(itertools.combinations(BLOCKS, 2)), chunksize=1))
    print("\nA block moved to several places with the same result is listed with the first of them.")


if __name__ == "__main__":
    main()
