"""Dump mwccarm's register-allocation graphs as regalloc_sim input files. Windows only, 64-bit Python.

    python examples/regalloc/dump_mwccarm.py --function NAME --out DIR -- path/to/mwccarm.exe <its arguments>

Everything after `--` is the compiler command that builds the unit. Each colouring round of each function whose name
contains NAME becomes DIR/NAME_roundN.txt; the last round is the one whose registers are in the object. Round N is the
graph after the spills of round N-1.

The compiler runs under the Windows debug API with three breakpoints; nothing in the exe is changed. ADDRESSES is for
mwccarm 1.2 SP3 only. Another version needs its own: find the function that builds the interference graph, the place
where simplify returns the stack, and the place where select returns.
"""
from __future__ import annotations

import argparse
import ctypes as C
import re
import struct
import subprocess
import sys
from ctypes import wintypes as W
from pathlib import Path

ADDRESSES = {
    "build_graph": 0x4EBC50,       # entry; the function object is the first argument
    "simplify_returned": 0x4F0B2E,  # eax: first node of the stack
    "select_returned": 0x4F0B34,
    "node_array": 0x5ED4E4,        # pointer to the nodes
    "node_count": 0x5ED894,
}
NODE_SIZE = 0x36
SPILLED, COALESCED, NEVER_SPILL, AVOID_SPILL = 0x1, 0x4, 0x80, 0x400


class StartupInfo(C.Structure):
    _fields_ = [("cb", W.DWORD), ("names", C.c_void_p * 3), ("sizes", W.DWORD * 8), ("show", W.WORD * 2),
                ("reserved", C.c_void_p), ("handles", W.HANDLE * 3)]


class ProcessInfo(C.Structure):
    _fields_ = [("process", W.HANDLE), ("thread", W.HANDLE), ("pid", W.DWORD), ("tid", W.DWORD)]


class Context(C.Structure):
    _fields_ = [("flags", W.DWORD), ("debug", W.DWORD * 6), ("fpu", C.c_byte * 112), ("segments", W.DWORD * 4),
                *[(r, W.DWORD) for r in ("edi", "esi", "ebx", "edx", "ecx", "eax", "ebp", "eip", "cs", "eflags",
                                         "esp", "ss")], ("extended", C.c_byte * 512)]


class DebugEvent(C.Structure):
    _fields_ = [("code", W.DWORD), ("pid", W.DWORD), ("tid", W.DWORD), ("pad", W.DWORD), ("data", C.c_ubyte * 176)]


def kernel32():
    k = C.WinDLL("kernel32", use_last_error=True)
    for name in ("ReadProcessMemory", "WriteProcessMemory"):
        getattr(k, name).argtypes = [W.HANDLE, C.c_void_p, C.c_void_p, C.c_size_t, C.c_void_p]
    for name in ("Wow64GetThreadContext", "Wow64SetThreadContext"):
        getattr(k, name).argtypes = [W.HANDLE, C.c_void_p]
    k.FlushInstructionCache.argtypes = [W.HANDLE, C.c_void_p, C.c_size_t]
    k.CloseHandle.argtypes = [W.HANDLE]
    k.TerminateProcess.argtypes = [W.HANDLE, W.UINT]
    return k


class Debugger:
    """Run a 32-bit program; call breakpoints[address](debugger, context) each time it gets there."""

    def __init__(self, command, breakpoints):
        self.k = kernel32()
        self.breakpoints = breakpoints
        self.original = {}
        startup, info = StartupInfo(), ProcessInfo()
        startup.cb = C.sizeof(StartupInfo)
        debug_this_process, no_window = 0x2, 0x08000000
        line = C.create_unicode_buffer(subprocess.list2cmdline(command))
        if not self.k.CreateProcessW(None, line, None, None, False, debug_this_process | no_window, None, None,
                                     C.byref(startup), C.byref(info)):
            raise C.WinError(C.get_last_error())
        self.process, self.thread = info.process, info.thread

    def read(self, address, size):
        buffer = C.create_string_buffer(size)
        if not self.k.ReadProcessMemory(self.process, address, buffer, size, None):
            raise C.WinError(C.get_last_error())
        return buffer.raw

    def u32(self, address):
        return struct.unpack("<I", self.read(address, 4))[0]

    def _write(self, address, data):
        self.k.WriteProcessMemory(self.process, address, data, len(data), None)
        self.k.FlushInstructionCache(self.process, address, len(data))

    def _context(self):
        context = Context()
        context.flags = 0x1003F
        self.k.Wow64GetThreadContext(self.thread, C.byref(context))
        return context

    def _set_context(self, context):
        self.k.Wow64SetThreadContext(self.thread, C.byref(context))

    def run(self):
        event, armed, stepping = DebugEvent(), False, None
        while True:
            if not self.k.WaitForDebugEvent(C.byref(event), 60000):
                self.k.TerminateProcess(self.process, 1)
                raise RuntimeError("the compiler did nothing for 60 seconds")
            status = 0x10002
            if event.code == 5:  # exit
                self.k.ContinueDebugEvent(event.pid, event.tid, status)
                self.k.CloseHandle(self.process)
                self.k.CloseHandle(self.thread)
                return struct.unpack("<I", bytes(event.data[:4]))[0]
            if event.code in (3, 6):  # process created, DLL loaded: both hand over a file handle
                handle = struct.unpack("<Q", bytes(event.data[:8]))[0]
                if handle:
                    self.k.CloseHandle(handle)
            if event.code == 3 and not armed:
                for address in self.breakpoints:
                    self.original[address] = self.read(address, 1)
                    self._write(address, b"\xcc")
                armed = True
            if event.code == 1:
                code = struct.unpack("<I", bytes(event.data[:4]))[0]
                address = struct.unpack("<Q", bytes(event.data[16:24]))[0]
                if code in (0x80000003, 0x4000001F) and address in self.original:
                    context = self._context()
                    context.eip = address
                    self._set_context(context)
                    self.breakpoints[address](self, context)
                    self._write(address, self.original[address])  # run the real instruction, then stop again
                    context.eflags |= 0x100
                    self._set_context(context)
                    stepping = address
                elif code in (0x80000004, 0x4000001E) and stepping:
                    self._write(stepping, b"\xcc")
                    stepping = None
                elif code not in (0x80000003, 0x4000001F):
                    status = 0x80010001
            self.k.ContinueDebugEvent(event.pid, event.tid, status)


def object_name(debugger, address):
    """The name of a variable or function object of the compiler."""
    if not address:
        return ""
    try:
        text = debugger.read(debugger.u32(address + 8) + 10, 64)
    except OSError:
        return ""
    return text.split(b"\0", 1)[0].decode("latin-1")


def read_round(debugger, head, names):
    """The dump's text: one `node` line for each register, then select's order."""
    count, base = debugger.u32(ADDRESSES["node_count"]), debugger.u32(ADDRESSES["node_array"])
    raw = debugger.read(base, count * NODE_SIZE)
    lines, number_at, next_of = [], {}, {}
    for i in range(count):
        entry = raw[i * NODE_SIZE:(i + 1) * NODE_SIZE]
        following, obj, _, cost = struct.unpack("<4I", entry[:16])
        number, register, flags = struct.unpack("<hhH", entry[0x28:0x2E])
        edge, = struct.unpack("<I", entry[0x32:0x36])
        number_at[base + i * NODE_SIZE] = number
        next_of[number] = following
        neighbors = []
        while edge:  # one record for each edge, on the lists of both its ends
            _, next_low, next_high, low, high = struct.unpack("<IIIhh", debugger.read(edge, 16))
            neighbors.append(high if number < high else low)
            edge = next_low if number < high else next_high
        fields = [f"node {number}", f"cost={cost}"]
        if flags & NEVER_SPILL:
            fields.append("spill=never")
        elif flags & AVOID_SPILL:
            fields.append("spill=avoid")
        if flags & COALESCED:
            fields.append("coalesced=1")
        elif not flags & SPILLED:
            fields.append(f"reg={register}")
        name = re.sub(r"[\s#]", "_", object_name(debugger, obj)) if names else ""
        if name:
            fields.append(f"name={name}")
        above = sorted(n for n in neighbors if n > number)  # each edge once
        if above:
            fields.append("neighbors=" + ",".join(map(str, above)))
        lines.append(" ".join(fields))
    order = []
    while head:
        order.append(number_at[head])
        head = next_of[order[-1]]
    lines += ["order " + " ".join(map(str, order[i:i + 20])) for i in range(0, len(order), 20)]
    return "\n".join(lines) + "\n", count, len(order)


def main():
    parser = argparse.ArgumentParser(description="Dump mwccarm 1.2 SP3's register-allocation graphs.",
                                     usage="%(prog)s --function NAME --out DIR [--names] -- mwccarm.exe <arguments>")
    parser.add_argument("--function", required=True, help="the function's name, or a part of it")
    parser.add_argument("--out", required=True, type=Path, help="folder for the dumps")
    parser.add_argument("--names", action="store_true", help="write the variables' names too")
    parser.add_argument("command", nargs="+", help="the compiler and its arguments, after --")
    args = parser.parse_args()
    if sys.platform != "win32" or C.sizeof(C.c_void_p) != 8:
        parser.error("needs 64-bit Python on Windows (mwccarm runs under the Windows debug API)")
    args.out.mkdir(parents=True, exist_ok=True)
    state, rounds = {}, {}

    def graph_built(debugger, context):
        state["function"] = object_name(debugger, debugger.u32(context.esp + 4))

    def simplified(_, context):
        state["head"] = context.eax

    def selected(debugger, _):
        name = state.get("function", "")
        if args.function not in name:
            return
        rounds[name] = rounds.get(name, 0) + 1
        text, nodes, colored = read_round(debugger, state["head"], args.names)
        path = args.out / f"{re.sub(r'[^A-Za-z0-9_]', '_', name)}_round{rounds[name]}.txt"
        path.write_text(f"# mwccarm 1.2 SP3, colouring round {rounds[name]}\n"
                        "config caller_saved=0,1,2,3,12,14 callee_saved=4,5,6,7,8,9,10 first_virtual=16\n" + text,
                        encoding="utf-8", newline="\n")
        print(f"{path}: {nodes} nodes, {colored} coloured")

    command = [str(Path(args.command[0]).resolve()), *args.command[1:]]
    code = Debugger(command, {ADDRESSES["build_graph"]: graph_built, ADDRESSES["simplify_returned"]: simplified,
                              ADDRESSES["select_returned"]: selected}).run()
    if code:
        sys.exit(f"the compiler failed with exit code {code}")
    if not rounds:
        sys.exit(f"no function with {args.function!r} in its name was compiled")


if __name__ == "__main__":
    main()
