"""Live events from the console, like adb logcat: xbdm's notification channel.

`notify reconnectport=N` turns a debug monitor connection into a one-way stream of lines:
  debugstr thread=0x.. lf string=text   debug output (DbgPrint/OutputDebugString); a line
                                        without lf/cr continues in the next one
  exception code=0x.. thread=0x.. address=0x.. [read=|write=0x..]   a crash or fault
  rip / assert / break / data           fatal errors, asserts, breakpoints
  modload name="x" base=0x.. size=..    a module loaded; modunload likewise
  execution started|stopped|rebooting|reboot_title|pending
  create / terminate thread=0x.. [start=0x..]
Retail games usually have their debug output compiled out; plugins, homebrew and debug
builds print. Crashes (exception events) come from any game.
"""
import json
import re
import socket
import time
from typing import Callable, Dict, Iterator, List, Optional

from .diag import where
from .xbdm import PORT, Xbdm, XbdmError, parse_kv

RECONNECT_PORT = 7310
SERIOUS = ("exception", "rip", "assert", "break", "data", "fcexception")


class Event(dict):
    """kind, text (the raw line), fields; for debugstr: string, done (ends its line)"""


def parse(line: str) -> Event:
    kind, _, rest = line.partition(" ")
    ev = Event(kind=kind, text=line, t=time.time())
    if kind in ("debugstr", "rip", "assert"):
        head, sep, s = rest.partition("string=")
        ev.update(parse_kv(head))
        if sep:
            ev["string"] = s
        flags = head.split()
        ev["done"] = "lf" in flags or "cr" in flags or kind != "debugstr"
    elif kind == "execution":
        ev["state"] = rest.strip()
    else:
        ev.update(parse_kv(rest))
    return ev


def keepalive(s: socket.socket, idle: int = 5, interval: int = 2, count: int = 3):
    """notice a console that rebooted: it vanishes without closing the connection, and
    keepalive probes then get a reset (or nothing) back"""
    s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    if hasattr(socket, "SIO_KEEPALIVE_VALS"):                       # Windows
        s.ioctl(socket.SIO_KEEPALIVE_VALS, (1, idle * 1000, interval * 1000))
    else:
        for name, v in (("TCP_KEEPIDLE", idle), ("TCP_KEEPALIVE", idle),
                        ("TCP_KEEPINTVL", interval), ("TCP_KEEPCNT", count)):
            if hasattr(socket, name):
                try:
                    s.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), v)
                except OSError:
                    pass


def _addr(v: Optional[str]) -> Optional[int]:
    try:
        return int(v, 0) if v else None
    except ValueError:
        return None


class Stream:
    """reads the notification channel; reconnects when the console reboots or a title
    restarts the monitor (until `stop_after` seconds pass or forever)"""

    def __init__(self, host: str, port: int = RECONNECT_PORT, timeout: float = 5,
                 xbdm_port: int = PORT, module_list: bool = True):
        self.host, self.port, self.timeout = host, port, timeout
        self.xbdm_port, self.module_list = xbdm_port, module_list
        self.sock: Optional[socket.socket] = None
        self.buf = b""
        self.modules: List[Dict[str, str]] = []

    def _refresh_modules(self):
        if not self.module_list:
            return
        try:
            with Xbdm(self.host, timeout=self.timeout) as x:
                self.modules = x.modules()
                from .diag import game_symbols
                self.symbols = game_symbols(x)      # names for addresses, when the game has a file
        except (XbdmError, OSError):
            pass

    def open(self):
        s = socket.create_connection((self.host, self.xbdm_port), timeout=self.timeout)
        greet = s.recv(256)
        if not greet.startswith(b"201"):
            s.close()
            raise XbdmError(f"unexpected greeting {greet!r}")
        s.sendall(f"notify reconnectport={self.port}\r\n".encode())
        self.buf = b""
        reply = b""
        while b"\r\n" not in reply:
            chunk = s.recv(256)
            if not chunk:
                raise XbdmError("connection closed")
            reply += chunk
        first, _, extra = reply.partition(b"\r\n")
        if not first.startswith(b"205"):
            s.close()
            raise XbdmError(f"notify refused: {first.decode('latin-1')}")
        self.buf = extra
        s.settimeout(1.0)
        keepalive(s)
        self.sock = s
        self._refresh_modules()

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def events(self, seconds: Optional[float] = None, reconnect: bool = True) -> Iterator[Event]:
        end = time.time() + seconds if seconds else None
        pending = ""                       # a debugstr line not finished yet
        while end is None or time.time() < end:
            if self.sock is None:
                try:
                    self.open()
                    yield Event(kind="xbdsm", text="connected", t=time.time())
                except (OSError, XbdmError) as e:
                    if not reconnect:
                        raise
                    yield Event(kind="xbdsm", text=f"waiting for the console ({e})", t=time.time())
                    time.sleep(3)
                    continue
            while b"\r\n" in self.buf:
                raw, self.buf = self.buf.split(b"\r\n", 1)
                ev = parse(raw.decode("latin-1"))
                if ev["kind"] == "debugstr":
                    pending += ev.get("string", "")
                    if not ev["done"]:
                        continue
                    ev["string"], pending = pending, ""
                if ev["kind"] in ("modload", "modunload") or ev.get("state") == "started":
                    self._refresh_modules()
                for k in ("address", "start", "addr"):
                    a = _addr(ev.get(k))
                    if a is not None and self.modules:
                        ev[k + "_where"] = where(a, self.modules, getattr(self, "symbols", None))
                yield ev
            try:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise OSError("closed")
                self.buf += chunk
            except socket.timeout:
                continue
            except OSError:
                if self.buf.strip():
                    self.buf += b"\r\n"          # a last line without its end
                    continue
                self.close()
                yield Event(kind="xbdsm", text="disconnected (reboot?)", t=time.time())
                if not reconnect:
                    return
                continue


def format_event(ev: Event) -> str:
    ts = time.strftime("%H:%M:%S", time.localtime(ev["t"]))
    k = ev["kind"]
    if k == "debugstr":
        return f"{ts} D {ev.get('string', '').rstrip()}"
    if k == "xbdsm":
        return f"{ts} - {ev['text']}"
    if k == "execution":
        return f"{ts} I execution {ev['state']}"
    if k in ("create", "terminate"):
        s = f" start {ev.get('start_where') or ev.get('start')}" if ev.get("start") else ""
        return f"{ts} V thread {ev.get('thread')} {k}d{s}"
    if k in SERIOUS:
        bits = [f"{n}={ev[n]}" for n in ("code", "thread", "read", "write") if n in ev]
        at = ev.get("address_where") or ev.get("addr_where") or ev.get("address") or ev.get("addr") or ""
        extra = f": {ev['string'].rstrip()}" if ev.get("string") else ""
        return f"{ts} E {k} at {at} {' '.join(bits)}{extra}".rstrip()
    if k in ("modload", "modunload"):
        return f"{ts} I {k} {ev.get('name', '?')} {ev.get('base', '')}".rstrip()
    return f"{ts} I {ev['text']}"


LEVEL = {"V": 0, "D": 1, "I": 2, "E": 3, "-": 2}


def level(line: str) -> int:
    return LEVEL.get(line[9:10], 2)


def to_json(ev: Event) -> str:
    return json.dumps(dict(ev))


class Recorder:
    """the event stream in a background thread, written to a file; keeps serious events
    (exceptions, rips, asserts) for a test to check"""

    def __init__(self, host: str, path: str, **kw):
        import threading
        self.stream = Stream(host, **kw)
        self.path, self.serious, self.count = path, [], 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def _run(self):
        with open(self.path, "a", encoding="utf-8") as fh:
            for ev in self.stream.events(seconds=None):
                if self._stop.is_set():
                    break
                fh.write(format_event(ev) + "\n")
                fh.flush()
                self.count += 1
                if ev["kind"] in SERIOUS:
                    self.serious.append(format_event(ev))

    def stop(self) -> List[str]:
        self._stop.set()
        self.stream.close()            # wakes the reader
        self._thread.join(timeout=3)
        return self.serious
