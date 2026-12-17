import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from regalloc_sim import AllocatorConfig, DumpError, Node, RegisterAllocator, Score, load_problem, load_target
from regalloc_sim.cli import main
from regalloc_sim.search import random_search
from regalloc_sim.verify import verify

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/regalloc"


def graph(edges, count, first=16):
    neighbors = {v: set() for v in range(first, first + count)}
    for a, b in edges:
        neighbors[a].add(b)
        neighbors[b].add(a)
    return {v: Node(frozenset(n), cost=1) for v, n in neighbors.items()}


def quiet(*arguments):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as errors:
        return main(list(arguments)), errors.getvalue()


class CompilerDumps(unittest.TestCase):
    def test_both_rounds_are_reproduced(self):
        for name, nodes in (("round1.txt", 772), ("round2.txt", 850)):
            result = verify(load_problem(EXAMPLES / name))
            self.assertTrue(result.ok, name)
            self.assertEqual((result.nodes, result.order_checked), (nodes, nodes))

    def test_a_wrong_dump_or_setting_fails(self):
        text = (EXAMPLES / "round2.txt").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "wrong.txt"
            path.write_text(text.replace("node 305 cost=3 reg=6", "node 305 cost=3 reg=2"), encoding="utf-8")
            self.assertEqual(quiet("--verify", str(path))[0], 1)
            self.assertEqual(quiet("--search", str(path))[0], 1)
        self.assertEqual(quiet("--verify", str(EXAMPLES / "round2.txt"), "--registers", "12")[0], 1)
        self.assertEqual(quiet("--verify", str(EXAMPLES / "round1.txt"), "--spill-tie", "lowest")[0], 1)

    def test_search_finds_the_target(self):
        problem = load_problem(EXAMPLES / "round2.txt")
        allocator = RegisterAllocator(problem.nodes, problem.config, load_target(EXAMPLES / "target.json"))
        self.assertEqual(allocator.score(), Score(16, 0))
        best = random_search(allocator, restarts=6)[0]
        self.assertEqual(best.score, Score(0, 0))
        self.assertEqual(allocator.score(best.positions).total, 0)


class Engine(unittest.TestCase):
    def test_the_last_number_is_coloured_first(self):
        allocator = RegisterAllocator(graph([(16, 17)], 2), AllocatorConfig((0, 1), ()), target={16: 0, 17: 1})
        self.assertEqual(allocator.baseline, {17: 0, 16: 1})
        self.assertEqual(allocator.score(), Score(2, 0))
        self.assertEqual(allocator.score({16: 18}), Score(0, 0))

    def test_saved_registers_are_claimed_in_order(self):
        triangle = graph([(16, 17), (17, 18), (16, 18)], 3)
        self.assertEqual(RegisterAllocator(triangle, AllocatorConfig((0,), (7, 4))).baseline, {18: 0, 17: 7, 16: 4})

    def test_spill_ties(self):
        triangle = graph([(16, 17), (17, 18), (16, 18)], 3)
        for tie, victim in (("highest", 18), ("lowest", 16)):
            allocator = RegisterAllocator(triangle, AllocatorConfig((0, 1), (), spill_tie=tie))
            self.assertEqual(allocator.simplify()[1], [victim])
            self.assertIsNone(allocator.baseline[victim])

    def test_bad_settings(self):
        for settings in ({"scan": "sideways"}, {"registers": 0}, {"colour": 1}, {"caller_saved": [1, 1]}):
            with self.assertRaises(ValueError):
                AllocatorConfig.from_dict(settings)


class Files(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dump"
            path.write_text(text, encoding="utf-8")
            return load_problem(path)

    def test_text_and_json_are_the_same(self):
        text = self.load("config caller_saved=0,1 callee_saved=4\n# note\nnode 16 cost=2 reg=1 neighbors=17\n"
                         "node 17 spill=never reg=0\norder 17 16\ntarget 16=0\n")
        data = self.load(json.dumps({
            "config": {"caller_saved": [0, 1], "callee_saved": [4]},
            "nodes": [{"id": 16, "cost": 2, "neighbors": [17]}, {"id": 17, "spill": "never"}],
            "order": [17, 16], "colors": {"16": 1, "17": 0}, "target": {"v16": "r0"}}))
        self.assertEqual(text, data)
        self.assertTrue(verify(text).ok)

    def test_live_ranges(self):
        problem = load_problem(EXAMPLES / "live_ranges.json")
        self.assertEqual({v: sorted(n.neighbors) for v, n in problem.nodes.items()},
                         {16: [17, 18, 19], 17: [16, 18], 18: [16, 17, 19], 19: [16, 18]})

    def test_errors_say_where(self):
        for text, message in (("", "no `node` lines"), ("node 16 neighbors=99", "99"), ("edge 1 2", "line 1"),
                              ("{}", "live_ranges"), ('{"nodes": [], "live_ranges": {}}', "either")):
            with self.assertRaisesRegex(DumpError, message):
                self.load(text)
        self.assertEqual(quiet("--verify", "no such file")[0], 2)


if __name__ == "__main__":
    unittest.main()
