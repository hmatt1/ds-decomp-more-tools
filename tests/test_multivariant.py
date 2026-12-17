import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import multivariant as mv

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
GOOD = 'START = "int f(int a) {"\nROMADDR = 0x100\nDIMS = {"d": {"same": lambda t: t}}\n'


class Temporary(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def write(self, name, text):
        path = self.folder / name
        path.write_text(text, encoding="utf-8")
        return path


class Specs(Temporary):
    def test_what_is_missing_is_named(self):
        for text, message in (
                ("", "does not define DIMS"),
                ("DIMS = {}", "at least one dimension"),
                ('DIMS = {"d": {"x": 3}}', "must be a function"),
                ('DIMS = {"d": {"x": "text"}}', "no cut"),
                ('DIMS = {"d": {"x": str}}', "does not define START"),
                ('DIMS = {"d": {"x": str}}\nSTART = "f("', "does not define ROMADDR"),
                (GOOD + 'BASE = ["x"]', "BASE must be"),
                (GOOD + 'ROMADDR = "here"', "ROMADDR must be a number"),
                ("1 / 0", "ZeroDivisionError")):
            with self.assertRaisesRegex(mv.UserError, message):
                mv.load_spec(self.write("spec.py", text))

    def test_flags_replace_the_markers(self):
        path = self.write("spec.py", 'DIMS = {"d": {"x": str}}')
        spec = mv.load_spec(path, "int g() {", "0x20", "8")
        self.assertEqual((spec.start, spec.rom_address, spec.rom_size), ("int g() {", 0x20, 8))


class Units(Temporary):
    def unit(self, source, spec=GOOD):
        return mv.Unit(self.write("a.c", source), mv.load_spec(self.write("spec.py", spec)))

    def test_braces_in_strings_and_comments(self):
        draft = 'int f(int a) { // }\n    char c = \'}\'; /* } */ return g("}", c);\n}'
        self.assertEqual(self.unit(draft + "\nint h;\n").draft, draft)

    def test_copies_and_declarations(self):
        unit = self.unit("int f(int a);\nint f(int a) {\n}\n", GOOD + 'DECL = "int f(int a);"')
        text = unit.combined([mv.Variant(3, {}, unit.draft)])
        self.assertEqual(text, "int f(int a);\nint f_mv3(int a);\nint f(int a) {\n}\nint f_mv3(int a) {\n}\n")

    def test_text_goes_where_cut_says(self):
        unit = self.unit("int f(int a) {BODY}", GOOD + 'cut = lambda t: (t.index("BODY"), t.index("}"))\n'
                         'DIMS = {"d": {"one": " return 1; "}}')
        self.assertEqual(unit.apply({"d": "one"}), "int f(int a) { return 1; }")

    def test_filter_and_sample(self):
        spec = mv.load_spec(self.write("spec.py", GOOD + 'DIMS = {"a": dict.fromkeys(range(50), str), '
                                       '"b": dict.fromkeys(range(4), str)}\nFILTER = lambda c: c["b"] != 2'))
        self.assertEqual(len(mv.combinations(spec, 0, 1)), 150)
        sample = mv.combinations(spec, 20, 1)
        self.assertEqual((len(sample), sample), (20, mv.combinations(spec, 20, 1)))


class Scoring(Temporary):
    def test_relocated_bytes_do_not_count(self):
        function = mv.Function("f", b"\1\2\3\4\5\6\7\x08", frozenset(range(4, 8)))
        self.assertEqual(mv.differing_rows(b"\1\2\3\4\0\0\0\0", function, 4), [])
        self.assertEqual(mv.differing_rows(b"\1\2\0\4\0\0\0\0\0\0\0\0", function, 4), [0, 8])

    def test_the_original(self):
        self.write("rom.bin", "0123456789")
        self.write("symbols.txt", "f 102 4\n")
        config = mv.load_config(self.write("multivariant.toml", (
            '[[target]]\npath = "rom.bin"\nbase = "0x100"\nsymbols = "symbols.txt"\n'
            "symbol_pattern = '^f (?P<addr>\\w+) (?P<size>\\w+)'\n")))
        self.assertEqual(mv.load_original(config, 0x102, None, None), b"2345")
        self.assertEqual(mv.load_original(config, 0x101, 2, None), b"12")
        for address, size, message in ((0x103, None, "size"), (0x300, 4, "none of the targets"), (0x109, 4, "ends")):
            with self.assertRaisesRegex(mv.UserError, message):
                mv.load_original(config, address, size, None)

    def test_an_unknown_config_key(self):
        with self.assertRaisesRegex(mv.UserError, "unknown key 'comand'"):
            mv.load_config(self.write("multivariant.toml", "[compiler]\ncomand = []\n"))


class DryRun(unittest.TestCase):
    def test_the_examples_need_no_compiler(self):
        for source, spec in (("gcc_demo/draft.c", "gcc_demo/spec.py"),
                             ("mwcc_j_block/vec_scale.cpp", "mwcc_j_block/j2.py")):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = mv.main([str(EXAMPLES / source), str(EXAMPLES / spec), "--dry-run", "20", "--sample", "200"])
            self.assertEqual(code, 0)
            self.assertIn("printed 20 of", out.getvalue())
            self.assertNotIn("@", out.getvalue())  # no marker is left


if __name__ == "__main__":
    unittest.main()
