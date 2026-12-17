"""Search drivers on top of RegisterAllocator.score. Write your own in the same way; nothing here is special."""
from __future__ import annotations

import math
import multiprocessing
import random
from collections.abc import Sequence
from dataclasses import dataclass

from .allocator import RegisterAllocator, Score


@dataclass(frozen=True)
class Found:
    score: Score
    positions: dict[int, float]


_allocator: RegisterAllocator | None = None


def _init(allocator: RegisterAllocator) -> None:
    global _allocator
    _allocator = allocator


def _climb(job: tuple[int, int, float, float]) -> Found:
    """Hill climbing from a random numbering of the targeted registers, one register moved at a time."""
    seed, steps, low, high = job
    allocator = _allocator
    assert allocator is not None
    rng = random.Random(seed)
    values = sorted(allocator.target)
    positions = {v: rng.uniform(low, high) for v in values}
    score = allocator.score(positions)
    for _ in range(steps):
        if score.total == 0:
            break
        v = rng.choice(values)
        trial = {**positions, v: rng.uniform(low, high)}
        trial_score = allocator.score(trial)
        if trial_score.total <= score.total:
            positions, score = trial, trial_score
    return Found(score, positions)


def random_search(allocator: RegisterAllocator, restarts: int = 16, steps: int = 1500, seed: int = 1,
                  jobs: int = 1) -> list[Found]:
    """Renumber the targeted registers at random, around where they are now. Best result first.

    A (0, 0) result shows that the numbering alone can give the target; none proves nothing."""
    if not allocator.target:
        raise ValueError("a search needs a target colouring")
    low, high = min(allocator.target), max(allocator.target)
    margin = max(5.0, math.ceil((high - low) * 0.05))
    work = [(seed * 100003 + i, steps, low - margin, high + margin) for i in range(restarts)]
    if jobs <= 1:
        _init(allocator)
        found = [_climb(job) for job in work]
    else:
        with multiprocessing.Pool(jobs, _init, (allocator,)) as pool:
            found = pool.map(_climb, work, chunksize=1)
    return sorted(found, key=lambda f: (f.score.total, f.score))


def move_blocks(moves: Sequence[tuple[Sequence[int], float]]) -> dict[int, float]:
    """A pos_map that moves each block of registers to a position, keeping the order inside the block."""
    return {v: position + i * 1e-3 for block, position in moves for i, v in enumerate(sorted(block))}
