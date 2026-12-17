"""Ways to write a vector times a scalar for mwccarm: 5 x 5 x 5 x 6 x 6 x 6 x 3 = 81,000 variants.

This is the sweep that broke a register-only mismatch in a real function (the one whose allocator dump is in
examples/regalloc). The finding: mwccarm moves a local that is read once into its use, so naming it or reordering
declarations changes nothing. A local of another type than its value, such as an enum, is not moved. With n.x and n.z
read into enum locals the function went from 23 differing rows to 4, and other statement orders then gave 0.

vec_scale.cpp holds only the block, and the original binary is not here. So see the variants with --dry-run, or copy
this file and change START, ROMADDR, HDECL and cut for a function of your own.
"""

ROMADDR = 0x02000000  # a placeholder
ROMSIZE = 0x80
START = "void Body::addImpulse(const Vec& n, fx32 j) {"
# The class body needs a declaration for each variant. For a class in a header, use HDECL = (path, line) instead.
DECL = "    void addImpulse(const Vec& n, fx32 j);"


def cut(draft):
    end = "    // J: end\n"
    return draft.index("    // J: begin\n"), draft.index(end) + len(end)


VALUE = {"x": "n.x", "y": "n.y + FX32_ONE", "z": "n.z"}


def rounded(product):
    return f"(fx32)(({product} + 0x800) >> FX32_SHIFT)"


def statement(marker, text):
    return lambda draft: draft.replace(f"@{marker}@\n", f"    {text}\n" if text else "")


def both(marker, text, name, use):
    """Fill in the statement's marker and every use of its value."""
    return lambda draft: statement(marker, text)(draft).replace(name, use)


def load(f):
    """How the factor is read: in place, or into a local of some type."""
    local, value = f"l{f}", VALUE[f]
    return {
        "in place": both(f"LOAD {f}", "", f"@{local}@", f"({value})"),
        "fx32": both(f"LOAD {f}", f"fx32 {local} = {value};", f"@{local}@", local),
        "u32": both(f"LOAD {f}", f"u32 {local} = {value};", f"@{local}@", f"(fx32){local}"),
        "enum": both(f"LOAD {f}", f"Enum {local} = (Enum)({value});", f"@{local}@", f"(fx32){local}"),
        "s64": both(f"LOAD {f}", f"s64 {local} = {value};", f"@{local}@", local),
    }


def product(f):
    """What is kept in a local: nothing, the 64-bit product, or the rounded result."""
    local, value = f"p{f}", f"(s64)@l{f}@ * j"
    return {
        "in place": both(f"PRODUCT {f}", "", f"@{local}@", rounded(value)),
        "s64": both(f"PRODUCT {f}", f"s64 {local} = {value};", f"@{local}@", rounded(local)),
        "u64": both(f"PRODUCT {f}", f"u64 {local} = {value};", f"@{local}@", rounded(f"(s64){local}")),
        "fx32": both(f"PRODUCT {f}", f"fx32 {local} = {rounded(value)};", f"@{local}@", local),
        "u32": both(f"PRODUCT {f}", f"u32 {local} = {rounded(value)};", f"@{local}@", f"(fx32){local}"),
        "enum": both(f"PRODUCT {f}", f"Enum {local} = (Enum){rounded(value)};", f"@{local}@", f"(fx32){local}"),
    }


STATEMENTS = ("    enum Enum { ENUM_MAX = 0x7fffffff };\n"
              + "".join(f"@{s}@\n" for s in ("LOAD x", "PRODUCT x", "LOAD z", "LOAD y", "PRODUCT y", "PRODUCT z")))


def fields(order):
    return STATEMENTS + "    Vec J;\n" + "".join(f"    J.{f} = @p{f}@;\n" for f in order)


# "vector" comes first and is plain text: it replaces the region cut() gives and leaves markers. The products fill in
# theirs next, and the loads come last because the products use them.
DIMS = {
    "vector": {"constructor": STATEMENTS + "    Vec J(@px@, @py@, @pz@);\n", "x y z": fields("xyz"),
               "x z y": fields("xzy")},
    "product x": product("x"), "product y": product("y"), "product z": product("z"),
    "load x": load("x"), "load y": load("y"), "load z": load("z"),
}
