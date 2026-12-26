"""Client for the Xbox debug monitor (xbdm) text protocol on TCP 730.

Replies start with a status code:
  200 ok (one line)   201 connected   202 multi-line follows, ends with "."
  203 binary follows  204 send binary  4xx error
"""
import re
import socket
import struct
from typing import Dict, List, Optional

PORT = 730


class XbdmError(RuntimeError):
    pass


def parse_kv(line: str) -> Dict[str, str]:
    """name="x y" base=0x91000000 size=0x1000 flag -> dict"""
    out = {}
    for m in re.finditer(r'(\w+)(?:=("([^"]*)"|\S+))?', line):
        k, raw, quoted = m.group(1), m.group(2), m.group(3)
        out[k] = quoted if quoted is not None else (raw if raw is not None else "")
    return out


def num(v: str) -> int:
    return int(v, 0)


class Xbdm:
    def __init__(self, host: str, timeout: float = 10):
        self.host = host
        self.timeout = timeout
        self.sock: Optional[socket.socket] = None
        self.buf = b""

    # ---- connection ----
    def connect(self):
        try:
            self.sock = socket.create_connection((self.host, PORT), timeout=self.timeout)
        except OSError as e:
            raise XbdmError(f"no debug monitor at {self.host}:{PORT} ({e}). It loads only during "
                            "sessions: xbdsm session start --reboot") from e
        code, text = self._status()
        if code != 201:
            raise XbdmError(f"unexpected greeting: {code} {text}")
        return text

    def close(self):
        if self.sock:
            try:
                self.sock.sendall(b"bye\r\n")
            except OSError:
                pass
            self.sock.close()
            self.sock = None

    def __enter__(self):
        if self.sock is None:
            self.connect()
        return self

    def __exit__(self, *a):
        self.close()

    # ---- framing ----
    def _fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise XbdmError("connection closed by the console")
        self.buf += chunk

    def _line(self) -> str:
        while b"\r\n" not in self.buf:
            self._fill()
        line, self.buf = self.buf.split(b"\r\n", 1)
        return line.decode("latin-1")

    def _bytes(self, n: int) -> bytes:
        while len(self.buf) < n:
            self._fill()
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _status(self):
        line = self._line()
        m = re.match(r"(\d{3})-?\s?(.*)", line)
        if not m:
            raise XbdmError(f"bad reply: {line!r}")
        return int(m.group(1)), m.group(2)

    def send(self, cmd: str):
        self.sock.sendall(cmd.encode("latin-1") + b"\r\n")
        code, text = self._status()
        if code >= 400:
            raise XbdmError(f"{cmd.split()[0]}: {code} {text}")
        return code, text

    # ---- generic commands ----
    def cmd(self, cmd: str) -> str:
        code, text = self.send(cmd)
        if code == 202:
            return "\n".join(self._multiline())
        return text

    def _multiline(self) -> List[str]:
        out = []
        while True:
            l = self._line()
            if l == ".":
                return out
            out.append(l)

    def lines(self, cmd: str) -> List[str]:
        code, text = self.send(cmd)
        if code != 202:
            return [text] if text else []
        return self._multiline()

    # ---- what xbdsm uses ----
    def name(self) -> str:
        return self.cmd("dbgname")

    def modules(self) -> List[Dict[str, str]]:
        return [parse_kv(l) for l in self.lines("modules")]

    def drives(self) -> List[str]:
        return [parse_kv(l).get("drivename", l) for l in self.lines("drivelist")]

    def dirlist(self, path: str) -> List[Dict[str, str]]:
        return [parse_kv(l) for l in self.lines(f'dirlist name="{path}"')]

    def read_memory(self, addr: int, length: int) -> bytes:
        """unreadable bytes come back as '?'; they're returned as 0 and reported by readable()"""
        out = bytearray()
        for l in self.lines(f"getmem addr=0x{addr:08X} length=0x{length:X}"):
            out += bytes.fromhex(l.replace("??", "00"))
        return bytes(out[:length])

    SETMEM_MAX = 128          # longer setmem commands are refused (446)

    def write_memory(self, addr: int, data: bytes) -> str:
        """changes RAM only; a reboot undoes it. Long writes go in chunks, in order, so a
        word-aligned 4-byte write is still one command (atomic for the console)."""
        out = ""
        for i in range(0, len(data), self.SETMEM_MAX):
            out = self.cmd(f"setmem addr=0x{addr + i:08X} data={data[i:i + self.SETMEM_MAX].hex()}")
        return out

    def magicboot(self, title: Optional[str] = None, directory: Optional[str] = None, cold: bool = False):
        """with no title: quit the running game back to the dashboard (Aurora). On PeerPressure
        this is not a full reboot: plugins stay loaded. Use Aurora's SITE REBOOT for that."""
        c = "magicboot"
        if title:
            c += f' title="{title}"'
            if directory:
                c += f' directory="{directory}"'
        if cold:
            c += " cold"
        try:
            self.send(c)
        except (XbdmError, OSError):
            pass       # the console often drops the connection as it switches

    def to_dashboard(self):
        self.magicboot()

    def running_title(self) -> Optional[Dict[str, str]]:
        """the game module, if a game (not Aurora) is running"""
        for m in self.modules():
            if m.get("name", "").lower() == "default.xex":
                return m
        return None

    def threads(self) -> List[int]:
        out = []
        for l in self.lines("threads"):
            for tok in l.split():
                try:
                    out.append(int(tok, 0) & 0xFFFFFFFF)    # signed decimal on the wire
                except ValueError:
                    pass
        return out

    def thread_context(self, tid: int) -> Dict[str, int]:
        """the thread's registers (Iar = where it is, Lr = who called); empty if refused"""
        try:
            text = self.cmd(f"getcontext thread=0x{tid:08X} control int")
        except XbdmError:
            return {}
        out = {}
        for k, v in parse_kv(text.replace("\n", " ")).items():
            v = v.rstrip(",")
            try:
                out[k] = int(v[2:], 16) if v.startswith("0q") else int(v, 0)   # 0q: 64-bit
            except ValueError:
                pass
        return out

    def thread_info(self, tid: int) -> Dict[str, str]:
        try:
            return parse_kv(self.cmd(f"threadinfo thread=0x{tid:08X}").replace("\n", " "))
        except XbdmError:
            return {}

    def screenshot_raw(self) -> Dict:
        """the framebuffer as the console sends it (tiled); see screenshot.py to decode"""
        code, text = self.send("screenshot")
        if code != 203:
            raise XbdmError(f"screenshot: {code} {text}")
        info = parse_kv(self._line())
        size = num(info.get("framebuffersize", "0"))
        info["data"] = self._bytes(size)
        return info

    def get_file(self, path: str) -> bytes:
        code, text = self.send(f'getfile name="{path}"')
        if code != 203:
            raise XbdmError(f"getfile: {code} {text}")
        n = struct.unpack("<I", self._bytes(4))[0]
        return self._bytes(n)
