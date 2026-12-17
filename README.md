# ds-decomp-more-tools

[![Examples](https://github.com/hmatt1/ds-decomp-more-tools/actions/workflows/examples.yml/badge.svg)](https://github.com/hmatt1/ds-decomp-more-tools/actions/workflows/examples.yml)

Two tools for matching decompilation, for when a function is right except for its registers or a few instructions.

| Tool | What it does |
|---|---|
| [`multivariant.py`](multivariant.py) | Compiles every combination of the source changes you list, many per compiler run, and counts each one's differences from the original binary. |
| [`regalloc_sim`](regalloc_sim) | Simulates a Chaitin-style register allocator on a graph dumped from the compiler. It finds the order of values that gives the original's registers, without compiling. |

**See them run:** open the latest run on the [Actions page](https://github.com/hmatt1/ds-decomp-more-tools/actions/workflows/examples.yml).
Its summary shows both tools' output on the examples below.

They work together. The simulator tells you whether the numbering of the values alone can give the right registers, and
in which order the compiler has to see them. Then multivariant looks for source that gives that order.

## Requirements

- Python 3.11 or later. There is nothing to install: both tools use only the standard library.
- For multivariant: your compiler (it must write ELF objects) and the original binary. `--dry-run` needs neither.
- For the GCC demo: `arm-none-eabi-gcc` (Debian and Ubuntu: `apt install gcc-arm-none-eabi`).

No game data and no commercial compiler is included.

## Quick start

```bash
git clone https://github.com/hmatt1/ds-decomp-more-tools
cd ds-decomp-more-tools

# regalloc_sim: check the simulator against a real compiler dump, then search
python -m regalloc_sim --verify examples/regalloc/round2.txt
python -m regalloc_sim --search examples/regalloc/round2.txt --target examples/regalloc/target.json

# multivariant: print a variant, then find the matching source among 108
python multivariant.py examples/gcc_demo/draft.c examples/gcc_demo/spec.py --dry-run
python examples/gcc_demo/make_target.py
python multivariant.py examples/gcc_demo/draft.c examples/gcc_demo/spec.py --config examples/gcc_demo/multivariant.toml --diff
```

---

## multivariant

```
python multivariant.py SOURCE SPEC [--config multivariant.toml] [options]
```

It needs three inputs: the source file with your draft, a **spec** that says what to vary, and a **config** that says how
to compile and what to compare with.

### The spec

A Python file. The smallest one that works:

```python
START = "int clamp(int value) {"   # the draft's first line, exactly as in the source
ROMADDR = 0x02001234               # the original function's address
DIMS = {
    "type": {
        "int": lambda text: text,
        "short": lambda text: text.replace("int result", "short result"),
    },
    "compare": {
        ">": lambda text: text,
        ">=": lambda text: text.replace("value > 255", "value >= 256"),
    },
}
```

This makes 2 x 2 = 4 variants.

| Name | Needed | Meaning |
|---|---|---|
| `DIMS` | yes | `{dimension: {choice: transform}}`. Every combination of one choice per dimension is a variant. A transform is a function that takes the draft's text and returns the new text. They are applied in the order of `DIMS`. One that raises an exception leaves its variant out. |
| `START` | yes, or `--start` | The draft's first line. The draft runs to its matching `}`. |
| `ROMADDR` | yes, or `--rom-addr` | The original function's address. Not needed for `--dry-run`. |
| `ROMSIZE` | no | Its size in bytes, when the config has no symbol file. Also `--rom-size`. |
| `BASE` | no | `[(old, new), ...]`: replacements made once in the whole source before anything else, such as turning on the draft's `#ifdef`. |
| `cut` | no | `cut(draft) -> (start, end)`: the offsets of a region in the draft. With it, a choice may be plain text, which replaces that region. |
| `DECL` | no | For a class member declared in the source file: its declaration's line. Each variant gets a copy of it. |
| `HDECL` | no | The same for a member declared in a header: `(header path, line)`. The path is relative to the config. |
| `FILTER` | no | `FILTER({dimension: choice}) -> bool`: which combinations to keep. |

**Building a block from parts.** When the dimensions change the same few lines, let the first one replace the region and
leave markers, and let the others fill them in:

```python
def cut(draft):
    return draft.index("    // begin"), draft.index("    // end")

DIMS = {
    "order": {"xy": "    @X@\n    @Y@\n", "yx": "    @Y@\n    @X@\n"},   # text: replaces the region
    "x": {"int": lambda t: t.replace("@X@", "int x = p->x;"),
          "short": lambda t: t.replace("@X@", "short x = p->x;")},
    "y": {"int": lambda t: t.replace("@Y@", "int y = p->y;")},
}
```

[`examples/gcc_demo/spec.py`](examples/gcc_demo/spec.py) is a full example, and
[`examples/mwcc_j_block/j2.py`](examples/mwcc_j_block/j2.py) a larger one with 81,000 combinations.

### The config

`multivariant.toml`, from the current folder or from `--config`. Relative paths start at the config's folder, and the
compiler runs there.

```toml
[compiler]
command = ["arm-none-eabi-gcc", "-c", "-O2", "{includes}", "{src}", "-o", "{out}"]
include_dirs = ["include"]
include_flag = "-I"        # "-i" for mwcc
timeout = 300              # seconds for each compiler run

[disassembler]             # only for --diff; it must print like objdump
command = ["arm-none-eabi-objdump", "-D", "-b", "binary", "-m", "arm", "--adjust-vma={addr}", "{bin}"]

[score]
row_bytes = 4              # bytes compared as one row; 2 for Thumb
size_penalty = 1000        # added to the sorting score when the size differs

[[target]]                 # one for each binary: main module, overlays, ...
name = "main"
path = "extract/arm9.bin"
base = "0x02000000"        # the address of its first byte
symbols = "symbols.txt"    # optional: where the functions' sizes are
symbol_pattern = '^\S+ addr:0x(?P<addr>[0-9a-f]+) size:0x(?P<size>[0-9a-f]+)'
```

| In `command` | Becomes |
|---|---|
| `{src}`, `{out}` | the temporary source and the object to write (both needed; `{outdir}` can stand in for `{out}`) |
| `{includes}` | `include_flag` and folder for the variant's folder, the source's own folder and each of `include_dirs` |
| `{root}` | the config's folder |

- **`symbol_pattern`** is a regular expression with the groups `addr` and `size`, both hexadecimal.
- **Several targets at one address**, such as overlays: choose one with `--target NAME`.
- **No config:** `--compiler`, `--rom`, `--rom-base` and `--rom-size` are enough for a quick try.
- [`examples/mwcc_j_block/multivariant.toml`](examples/mwcc_j_block/multivariant.toml) is a config for a DS game and mwccarm.

### Options

| Option | Meaning |
|---|---|
| `--dry-run [N]` | print the first N whole transformed sources, compile nothing |
| `--sample N`, `--seed S` | a random sample of N combinations |
| `--chunk N`, `--jobs N` | variants per compiler run, and compiler runs at the same time |
| `--show N` | how many results to print |
| `--diff` | the best variant's instructions next to the original's |
| `--json-out FILE` | all results as JSON |
| `--save-best FILE` | the source with the best variant as the draft |
| `--require-match` | exit code 1 when nothing matches exactly |

Exit codes: 0 for a finished run, 1 for no match with `--require-match`, 2 for a mistake in the input.

In the JSON, `exact` lists the matches and `results` has every variant, best first:

```json
{"variant": 0, "exact": true, "rows": 0, "score": 0, "size": 88, "choices": {"loop": "for", "type": "int"}}
```

### Good to know

- Bytes that the linker fills in (relocations) are not compared, so check a match in your real build.
- A chunk that does not compile is split in halves until only the variants to blame are left out.
- The function must be in the object's symbol table, so it cannot be `static`. With GCC use `-fno-ipa-icf`: it would
  otherwise merge variants that compile to the same code.

---

## regalloc_sim

```
python -m regalloc_sim --verify DUMP     the self-test: does the simulator reproduce the compiler?
python -m regalloc_sim --search DUMP     the self-test, then a search for the target registers
python -m regalloc_sim --show DUMP       print the registers; needs no compiler result
```

### How it works

The allocators of many older compilers give each value a number and then colour a graph. In it, two values are neighbours when
they are alive at the same time.

1. **Simplify** goes through the values by number, again and again, and removes each one with fewer than K neighbours
   left. When none can go, it removes the one that is cheapest to spill.
2. **Select** takes them back in reverse. Each value gets the lowest register that no coloured neighbour has.

So for the same code, the *numbers* decide the registers, and the numbers come from the order in which the source makes the
values. The simulator answers: which order would give the original's registers?

### The input file

A dump holds the graph and, for the self-test, the compiler's own result. There are two forms.

**Text**, one line per item, easy to print from a debugger:

```text
# comment
config caller_saved=0,1,2,3,12,14 callee_saved=4,5,6,7,8,9,10 first_virtual=16
node 16 cost=4 reg=1 neighbors=17,18
node 17 cost=2 reg=0 spill=never
node 18 cost=3 reg=0
order 18 17 16
target 16=0 17=1
```

| Line | Meaning |
|---|---|
| `node N` | one value. Numbers below `first_virtual` are physical registers. |
| `neighbors=` | the values alive at the same time. Naming each pair once is enough. |
| `cost=` | spill cost; the lowest cost / neighbours is spilled first |
| `spill=` | `normal`, `avoid` (only when nothing normal is left) or `never` (last of all) |
| `coalesced=1` | merged into another value; skipped |
| `reg=` | the register the compiler gave it. Leave it out for a spilled value. |
| `name=` | a name for `--show` |
| `order` | all values in the order in which the compiler's select coloured them (several lines are joined) |
| `target` | the registers wanted; can be in a file of its own instead |

**JSON**, with the same fields:

```json
{
  "config": {"caller_saved": [0, 1], "callee_saved": [4], "first_virtual": 16},
  "nodes": [{"id": 16, "cost": 4, "neighbors": [17]}, {"id": 17, "cost": 2, "spill": "never"}],
  "order": [17, 16],
  "colors": {"16": 1, "17": 0},
  "target": {"16": 0, "17": 1}
}
```

Instead of `nodes` it may have **live ranges**, from which the graph is made. A range is `[start, end)` in instruction
numbers, and a value may have several:

```json
{"live_ranges": {"16": [[0, 10]], "17": [[1, 4], [7, 9]]}, "costs": {"16": 5, "17": 2}}
```

**The target** (`--target`) says which registers the original has: `{"target": {"300": 1, "305": 2}}`. To write it, put
your draft's instructions next to the original's. The dump says which value is in each register of the draft, so the
register in the same place of the original is that value's target.

### Getting a dump from your compiler

Stop the compiler in a debugger right after select and print the graph. For **mwccarm 1.2 SP3** this is done, on Windows:

```bash
python examples/regalloc/dump_mwccarm.py --function myFunction --out dumps -- path/to/mwccarm.exe <your flags> -c unit.cpp -o unit.o
```

It writes one file per colouring round. Take the last one: the earlier rounds ended in spills. For another version or
compiler, find these places and change `ADDRESSES` in the script:

- where the interference graph is built, and the array of nodes it fills
- where simplify returns the stack of removed values
- where select returns, with each value's register stored in its node

The decompiled GameCube compiler, [rayanht/mwcc](https://github.com/rayanht/mwcc), is a good map: look at
`src/backend/Coloring.c` and `InterferenceGraph.c`.

Then run `--verify`. **Do not trust a search before it reports 0 mismatches.** `--search` refuses to start until then.

### Other compilers and architectures

Set these in the dump's `config`, in a JSON file given with `--config`, or as options. The defaults are mwccarm 1.2 SP3's.

| Setting | Option | Meaning |
|---|---|---|
| `caller_saved` | `--caller-saved 0,1,2` | registers free from the start |
| `callee_saved` | `--callee-saved 4,5,6` | registers taken into use one by one, in this order |
| `registers` | `--registers 13` | K; by default the number of registers in both lists |
| `first_virtual` | `--first-virtual 16` | the lowest number that is not a physical register |
| `scan` | `--scan descending` | the order in which simplify visits the values |
| `spill_tie` | `--spill-tie lowest` | which number is spilled when the costs are equal |
| `color_choice` | `--color-choice listed` | take the first free register as listed, not the lowest |

### Your own search

The engine has no search in it, and any script can use it:

```python
from regalloc_sim import RegisterAllocator, load_problem, load_target

problem = load_problem("examples/regalloc/round2.txt")
allocator = RegisterAllocator(problem.nodes, problem.config, load_target("examples/regalloc/target.json"))

print(allocator.score())                          # Score(target_wrong=16, others_changed=0)
print(allocator.score({312: 100, 313: 100.1}))    # with two values numbered before all the others
```

`score(pos_map)` takes new positions on the scale of the old numbers: 296.5 is between 296 and 297. `target_wrong` counts
wanted registers that are wrong, and `others_changed` counts other values that lost their register. `(0, 0)` is a match.
[`examples/regalloc/mn.py`](examples/regalloc/mn.py) is a small search like this.

---

## Examples

| Folder | What it shows |
|---|---|
| [`examples/gcc_demo`](examples/gcc_demo) | A full multivariant run with a free compiler. The "original" is built from `reference.c`. |
| [`examples/mwcc_j_block`](examples/mwcc_j_block) | A larger spec and a config for mwccarm. Dry run only: the compiler and the game are not here. |
| [`examples/regalloc`](examples/regalloc) | Two real allocator dumps (772 and 850 values), a target, a search script and the dump script. |

The last two come from one function of a Nintendo DS game. It matched except for the registers of one block, and 22,000
rewrites of that block had changed almost nothing. The simulator showed that renumbering the block was enough, and which
load had to come first. A sweep of forms that keep that load separate then went from 23 differing rows to 4, and the next
one to 0.

## Development

```bash
python -m unittest
ruff check .
```

## License

[MIT](LICENSE)
