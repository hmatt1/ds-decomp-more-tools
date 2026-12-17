"""What to try on mix_samples in draft.c. 3 x 4 x 3 x 3 = 108 variants."""

ROMADDR = 0x02000000
START = "void mix_samples(short *out, const short *in, int count, int volume) {"

# Applied to the whole unit first. Here it repairs a macro, so that the draft compiles.
BASE = [("#define SAMPLE_MIN OLD_SAMPLE_MIN", "#define SAMPLE_MIN (-0x8000)")]


def cut(draft):
    """The part of the draft that a choice given as text replaces."""
    end = "    /* body: end */\n"
    return draft.index("    /* body: begin */\n"), draft.index(end) + len(end)


def put(marker, text):
    """A transform that fills in a marker left by an earlier dimension."""
    return lambda draft: draft.replace(marker, text)


# Dimensions are applied in this order. "loop" replaces the body and leaves markers for the others to fill.
DIMS = {
    "loop": {
        "for": "    int i;\n    for (i = 0; i < count; i++) {\n@BODY@    }\n",
        "while": "    int i = 0;\n    while (i != count) {\n@BODY@        i++;\n    }\n",
        "countdown": "    int i;\n    for (i = count - 1; i >= 0; i--) {\n@BODY@    }\n",
    },
    "sum": {
        "scaled first": put("@BODY@", "        int scaled = (in[i] * volume) >> 8;\n"
                                      "        @TYPE@ sum = out[i] + scaled;\n@CLAMP@"),
        "one line": put("@BODY@", "        @TYPE@ sum = out[i] + ((in[i] * volume) >> 8);\n@CLAMP@"),
        "added on": put("@BODY@", "        @TYPE@ sum = out[i];\n        sum += (in[i] * volume) >> 8;\n@CLAMP@"),
        "divided": put("@BODY@", "        @TYPE@ sum = out[i] + (in[i] * volume) / 256;\n@CLAMP@"),
    },
    "type": {
        "int": put("@TYPE@", "int"),
        "unsigned": put("@TYPE@", "unsigned"),
        "long long": put("@TYPE@", "long long"),
    },
    "clamp": {
        "if / else if": put("@CLAMP@", "        if (sum > SAMPLE_MAX) {\n            sum = SAMPLE_MAX;\n"
                                       "        } else if (sum < SAMPLE_MIN) {\n            sum = SAMPLE_MIN;\n"
                                       "        }\n        out[i] = sum;\n"),
        "low first": put("@CLAMP@", "        if (sum < SAMPLE_MIN) {\n            sum = SAMPLE_MIN;\n"
                                    "        } else if (sum > SAMPLE_MAX) {\n            sum = SAMPLE_MAX;\n"
                                    "        }\n        out[i] = sum;\n"),
        "?:": put("@CLAMP@", "        out[i] = sum > SAMPLE_MAX ? SAMPLE_MAX : sum < SAMPLE_MIN ? SAMPLE_MIN : sum;\n"),
    },
}
