"""A GDB remote-protocol server for the console, over xbdm (read-only run control).

    xbdsm remote gdb            # listens on 127.0.0.1:2159
    gdb-multiarch -ex "target remote 127.0.0.1:2159"

What works: threads (with start addresses as module+offset), each thread's registers as xbdm
reports them, reading and writing memory, disassembly (x/i), `monitor` commands
(modules, threads, log). GDB is told everything is stopped, but the console keeps running:
registers are a snapshot taken when GDB asks.

What doesn't, on purpose: breakpoints, stepping, halting. On a softmodded (retail) kernel
xbdm's breakpoints stop a thread where xbdm can't see or resume it, and a halt without a
registered debugger can't be undone (both froze the console in testing). `continue` just
waits until you press Ctrl+C.

Registers: a thread waiting in the kernel has only its saved registers (r1, r14-r31, cr,
lr, iar); xbdm fills the rest with all-ones, which is sent to GDB as "unavailable".
"""
import os
import socket
from typing import Dict, List, Optional, Tuple

from .diag import where
from .xbdm import Xbdm, XbdmError, parse_kv

PORT = 2159
CHUNK = 0x800

# GDB register numbering: the order of the target description below
GPR = [f"r{i}" for i in range(32)]
FPR = [f"f{i}" for i in range(32)]
REGS: List[Tuple[str, int, str]] = (
    [(n, 64, "int") for n in GPR] + [(n, 64, "ieee_double") for n in FPR] +
    [("pc", 64, "code_ptr"), ("msr", 64, "int"), ("cr", 32, "int"), ("lr", 64, "code_ptr"),
     ("ctr", 64, "int"), ("xer", 32, "int"), ("fpscr", 32, "int")])
XBDM_NAME = {**{f"r{i}": f"Gpr{i}" for i in range(32)}, **{f"f{i}": f"Fp{i}" for i in range(32)},
             "pc": "Iar", "msr": "Msr", "cr": "Cr", "lr": "Lr", "ctr": "Ctr", "xer": "Xer",
             "fpscr": "Fpscr"}
SAVED = {"r1", "pc", "lr", "cr"} | {f"r{i}" for i in range(14, 32)}   # kept by a waiting thread


def target_xml() -> str:
    core = "".join(f'<reg name="{n}" bitsize="{b}" type="{t}" regnum="{i}"/>'
                   for i, (n, b, t) in enumerate(REGS) if not n.startswith("f"))
    fpu = "".join(f'<reg name="{n}" bitsize="{b}" type="{t}" regnum="{i}"/>'
                  for i, (n, b, t) in enumerate(REGS) if n.startswith("f"))
    return ('<?xml version="1.0"?><!DOCTYPE target SYSTEM "gdb-target.dtd">'
            '<target version="1.0"><architecture>powerpc:common64</architecture>'
            f'<feature name="org.gnu.gdb.power.core">{core}</feature>'
            f'<feature name="org.gnu.gdb.power.fpu">{fpu}</feature></target>')


def r2_profile() -> str:
    """a radare2 register profile matching the 'g' packet (radare2 doesn't take a PowerPC
    target description from the server): r2 -d gdb://HOST:PORT, then `drp FILE`"""
    lines = ["=PC pc", "=SP r1", "=BP r31", "=LR lr", "=SN r0", "=R0 r3"] + \
            [f"=A{i} r{i + 3}" for i in range(8)]
    off = 0
    for name, bits, _t in REGS:
        kind = "fpu" if name.startswith("f") else "gpr"
        lines.append(f"{kind}\t{name}\t.{bits}\t{off}\t0")
        off += bits // 8
    return "\n".join(lines) + "\n"


# ---- packet framing ----
def tid_of(s: bytes) -> int:
    """GDB sends thread ids as signed hex: 0xF9000008 comes back as -4fffff8"""
    return int(s, 16) & 0xFFFFFFFF


def checksum(data: bytes) -> bytes:
    return b"%02x" % (sum(data) & 0xFF)


def frame(payload: bytes) -> bytes:
    esc = bytearray()
    for c in payload:
        if c in b"#$}*":
            esc += bytes([0x7D, c ^ 0x20])
        else:
            esc.append(c)
    return b"$" + bytes(esc) + b"#" + checksum(bytes(esc))


class Reader:
    """splits the byte stream into packets; \\x03 (Ctrl+C) comes back as b'\\x03'"""

    def __init__(self, sock: socket.socket):
        self.sock, self.buf = sock, b""

    def next(self) -> Optional[bytes]:
        while True:
            while self.buf[:1] in (b"+", b"-"):
                self.buf = self.buf[1:]
            if self.buf[:1] == b"\x03":
                self.buf = self.buf[1:]
                return b"\x03"
            start = self.buf.find(b"$")
            end = self.buf.find(b"#", start + 1) if start >= 0 else -1
            if start >= 0 and end >= 0 and len(self.buf) >= end + 3:
                body = self.buf[start + 1:end]
                self.buf = self.buf[end + 3:]
                self.sock.sendall(b"+")
                out, i = bytearray(), 0
                while i < len(body):
                    if body[i] == 0x7D and i + 1 < len(body):
                        out.append(body[i + 1] ^ 0x20)
                        i += 2
                    else:
                        out.append(body[i])
                        i += 1
                return bytes(out)
            chunk = self.sock.recv(65536)
            if not chunk:
                return None
            self.buf += chunk


# ---- the console side ----
class Target:
    """what GDB sees, read from xbdm on demand"""

    def __init__(self, x: Xbdm):
        self.x = x
        self.current: Optional[int] = None
        self.mods: List[Dict[str, str]] = []

    def threads(self) -> List[int]:
        return self.x.threads()

    def modules(self) -> List[Dict[str, str]]:
        self.mods = self.x.modules()
        return self.mods

    def thread_name(self, tid: int) -> str:
        try:
            info = parse_kv(self.x.cmd(f"threadinfo thread=0x{tid:08X}"))
        except XbdmError:
            return ""
        start = info.get("start")
        kind = "title" if tid >> 24 == 0xF9 else "system"
        try:
            s = where(int(start, 0), self.mods or self.modules()) if start else "?"
        except ValueError:
            s = start
        return f"{kind} thread, start {s}"

    def registers(self, tid: int) -> Dict[str, Optional[int]]:
        try:
            text = self.x.cmd(f"getcontext thread=0x{tid:08X} control int fp")
        except XbdmError:
            text = ""
        raw = {}
        for k, v in parse_kv(text.replace("\n", " ")).items():
            v = v.rstrip(",")
            try:
                raw[k.lower()] = int(v[2:], 16) if v.startswith("0q") else int(v, 0)
            except ValueError:
                pass
        out: Dict[str, Optional[int]] = {}
        for name, bits, _t in REGS:
            v = raw.get(XBDM_NAME[name].lower())
            if v is None and name.startswith("f"):
                v = raw.get(f"fpr{name[1:]}")
            ones = (1 << bits) - 1
            if v is not None and name not in SAVED and (v & ones) == ones or \
                    (v is not None and name in ("msr", "xer") and v == 0xFFFFFFFF):
                v = None                                # xbdm's "not saved"
            out[name] = None if v is None else v & ones
        if not self.in_module(out.get("pc")):
            # a running thread has no consistent saved context: report nothing, not garbage
            return {n: None for n, _b, _t in REGS}
        return out

    def in_module(self, addr: Optional[int]) -> bool:
        if not addr:
            return False
        for m in self.mods or self.modules():
            try:
                b, n = int(m["base"], 0), int(m["size"], 0)
            except (KeyError, ValueError):
                continue
            if b <= addr < b + n:
                return True
        return False

    def read(self, addr: int, n: int) -> bytes:
        """readable bytes from addr; stops at the first unreadable one"""
        out = bytearray()
        while n > 0:
            k = min(n, CHUNK)
            text = "".join(self.x.lines(f"getmem addr=0x{addr:08X} length=0x{k:X}"))
            for i in range(0, len(text), 2):
                pair = text[i:i + 2]
                if pair == "??":
                    return bytes(out)
                out.append(int(pair, 16))
            addr, n = addr + k, n - k
        return bytes(out)

    def write(self, addr: int, data: bytes):
        self.x.write_memory(addr, data)


def encode_regs(regs: Dict[str, Optional[int]], names=None) -> bytes:
    out = b""
    for name, bits, _t in REGS:
        if names is not None and name not in names:
            continue
        v = regs.get(name)
        out += b"xx" * (bits // 8) if v is None else (b"%0*x" % (bits // 4, v))
    return out


# ---- the session ----
class Server:
    def __init__(self, target: Target, log=print):
        self.t, self.log = target, log
        self.thread_list: List[int] = []

    def _tid(self, s: bytes) -> Optional[int]:
        if s in (b"", b"0", b"-1"):
            return None
        return tid_of(s)

    def _cur(self) -> int:
        """the selected thread; by default the first title thread with a usable context"""
        if self.t.current is None:
            ts = self.thread_list or self.t.threads()
            title = [t for t in ts if t >> 24 == 0xF9] or ts
            self.t.current = title[0]
            for t in title[:16]:
                if self.t.registers(t).get("pc") is not None:
                    self.t.current = t
                    break
        return self.t.current

    def handle(self, p: bytes) -> Optional[bytes]:
        t = self.t
        if p.startswith(b"qSupported"):
            return b"PacketSize=4000;qXfer:features:read+;vContSupported-;QStartNoAckMode-"
        if p.startswith(b"qXfer:features:read:target.xml:"):
            off, ln = (int(v, 16) for v in p.split(b":")[-1].split(b","))
            xml = target_xml().encode()
            part = xml[off:off + ln]
            return (b"l" if off + ln >= len(xml) else b"m") + part
        if p == b"?":
            return b"T05thread:%x;" % self._cur()
        if p in (b"qfThreadInfo",):
            self.thread_list = t.threads()
            return b"m" + b",".join(b"%x" % v for v in self.thread_list)
        if p == b"qsThreadInfo":
            return b"l"
        if p == b"qC":
            return b"QC%x" % self._cur()
        if p.startswith(b"qThreadExtraInfo,"):
            return t.thread_name(tid_of(p.split(b",")[1])).encode().hex().encode()
        if p.startswith(b"qAttached"):
            return b"1"
        if p.startswith(b"H"):
            tid = self._tid(p[2:])
            if tid is not None:
                t.current = tid
            return b"OK"
        if p.startswith(b"T"):
            return b"OK" if tid_of(p[1:]) in (self.thread_list or t.threads()) else b"E01"
        if p == b"g":
            return encode_regs(t.registers(self._cur()))
        if p.startswith(b"p"):
            n = int(p[1:], 16)
            if n >= len(REGS):
                return b"E01"
            return encode_regs(t.registers(self._cur()), {REGS[n][0]})
        if p.startswith(b"m"):
            a, n = (int(v, 16) for v in p[1:].split(b","))
            data = t.read(a, n)
            return data.hex().encode() if data else b"E14"
        if p.startswith(b"M"):
            head, data = p[1:].split(b":", 1)
            a, n = (int(v, 16) for v in head.split(b","))
            try:
                t.write(a, bytes.fromhex(data.decode())[:n])
                return b"OK"
            except XbdmError:
                return b"E14"
        if p.startswith(b"qRcmd,"):
            return self.monitor(bytes.fromhex(p[6:].decode()).decode())
        if p in (b"Z0", b"z0") or p[:1] in (b"Z", b"z"):
            return b""                          # breakpoints: not supported (see above)
        if p == b"D" or p.startswith(b"D;"):
            return b"OK"
        if p.startswith(b"qOffsets") or p.startswith(b"qSymbol"):
            return b"OK" if p.startswith(b"qSymbol") else b""
        return b""                              # anything else: unsupported

    def monitor(self, cmd: str) -> bytes:
        cmd = cmd.strip()
        if cmd in ("modules", "mods"):
            text = "\n".join(f"{m.get('base', '?'):>10} {m.get('size', '?'):>10}  {m.get('name', '?')}"
                             for m in self.t.modules()) + "\n"
        elif cmd == "threads":
            text = "\n".join(f"0x{v:08X}  {self.t.thread_name(v)}" for v in self.t.threads()) + "\n"
        elif cmd.startswith("where "):
            text = where(int(cmd.split()[1], 16), self.t.modules()) + "\n"
        else:
            text = ("monitor commands: modules, threads, where ADDR\n"
                    "breakpoints, stepping and halting aren't available on this console "
                    "(see xbdsm/gdbstub.py)\n")
        return text.encode().hex().encode()

    def serve(self, conn: socket.socket):
        r = Reader(conn)
        while True:
            p = r.next()
            if p is None:
                return
            if p == b"\x03":
                continue
            if p.startswith(b"c") or p.startswith(b"s") or p.startswith(b"vCont;"):
                if p.startswith(b"s"):
                    self.log("  step refused (not supported on this console)")
                    conn.sendall(frame(b"E01"))
                    continue
                self.log("  continue: the console keeps running anyway; Ctrl+C in GDB to return")
                while True:
                    q = r.next()
                    if q is None:
                        return
                    if q == b"\x03":
                        conn.sendall(frame(b"T02thread:%x;" % self._cur()))
                        break
                continue
            if p == b"k":
                return
            reply = self.handle(p)
            if os.environ.get("XBDSM_GDB_DEBUG"):
                self.log(f"  <- {p[:80]!r}\n  -> {(reply or b'')[:80]!r}")
            conn.sendall(frame(reply if reply is not None else b""))
            if p == b"D" or p.startswith(b"D;"):
                return


def serve(host: str, bind: str = "127.0.0.1", port: int = PORT, once: bool = False, log=print,
          profile_path: Optional[str] = None):
    lst = socket.socket()
    lst.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    lst.bind((bind, port))
    lst.listen(1)
    addr = f"{bind if bind != '0.0.0.0' else '<this PC>'}:{port}"
    msg = (f"GDB server on {bind}:{port} (read-only: no breakpoints or stepping).\n"
           f"  gdb:     gdb-multiarch -ex 'set endian big' -ex 'target remote {addr}'")
    if profile_path:
        msg += (f"\n  radare2: r2 -a ppc -b 64 -e cfg.bigendian=true -d gdb://{addr}"
                f"\n           then: drp {profile_path}")
    log(msg)
    try:
        while True:
            conn, peer = lst.accept()
            log(f"GDB connected from {peer[0]}")
            try:
                with Xbdm(host) as x:
                    Server(Target(x), log).serve(conn)
            except (OSError, XbdmError) as e:
                log(f"  session ended: {e}")
            finally:
                conn.close()
            log("GDB disconnected")
            if once:
                return
    finally:
        lst.close()
