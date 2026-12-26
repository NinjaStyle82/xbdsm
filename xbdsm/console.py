"""FTP access to the console (Aurora's FtpDll server), with its quirks handled:

- Files are opened by plain name after CWD; long absolute paths in RETR fail ("Error: 3").
- NLST returns nothing; LIST is parsed instead.
- XCRC <name> returns the CRC32 computed on the console, so verifying needs no download.
- FTP only answers while the console sits in Aurora (not in a game or the AnyLink Manager).
"""
import ftplib
import io
import os
import re
import socket
import time
import zlib
from dataclasses import dataclass
from typing import Callable, Iterator, Optional

from .config import Config, load

BLOCK = 256 * 1024


class ConsoleUnavailable(RuntimeError):
    pass


@dataclass
class Entry:
    name: str
    is_dir: bool
    size: int
    when: str


def unsigned32(n: int) -> int:
    """Aurora's FTP reports sizes as signed 32-bit: files over 2 GB come back negative.
    FATX files can't reach 4 GB, so the low 32 bits are the whole size."""
    return n & 0xFFFFFFFF if n < 0 else n


def split(path: str):
    path = path.replace("\\", "/").rstrip("/")
    d, _, n = path.rpartition("/")
    return (d or "/"), n


def crc32_file(path: str) -> int:
    c = 0
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(4 << 20), b""):
            c = zlib.crc32(b, c)
    return c & 0xFFFFFFFF


class Console:
    def __init__(self, cfg: Optional[Config] = None, timeout: float = 60):
        self.cfg = cfg or load()
        self.timeout = timeout
        self._ftp: Optional[ftplib.FTP] = None

    def _guard(self, path: str):
        """every write goes through the safety allowlist (saves, profiles, system: refused)"""
        from .safety import check_write
        check_write(self.cfg, path)

    # ---- connection ----
    def _connect(self) -> ftplib.FTP:
        try:
            f = ftplib.FTP()
            f.connect(self.cfg.host, 21, timeout=self.timeout)
            f.login(self.cfg.user, self.cfg.password)
            f.voidcmd("TYPE I")
            return f
        except (OSError, EOFError, ftplib.Error) as e:
            raise ConsoleUnavailable(
                f"console FTP at {self.cfg.host} not answering ({e}). "
                "FTP only works while the console is in Aurora (not in a game or the Manager)."
            ) from e

    @property
    def ftp(self) -> ftplib.FTP:
        if self._ftp is None:
            self._ftp = self._connect()
        return self._ftp

    def close(self):
        if self._ftp is not None:
            try:
                self._ftp.quit()
            except Exception:
                try:
                    self._ftp.close()
                except Exception:
                    pass
            self._ftp = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _retry(self, fn, tries=3):
        last = None
        for i in range(tries):
            try:
                return fn(self.ftp)
            except ftplib.error_perm:
                raise
            except (OSError, EOFError, ftplib.Error) as e:
                last = e
                self.close()
                time.sleep(2 * (i + 1))
        raise ConsoleUnavailable(f"lost the console ({last}); is it still in Aurora?")

    def ping(self) -> str:
        return self._retry(lambda f: f.getwelcome())

    # ---- Aurora's SITE commands ----
    def site(self, args: str) -> str:
        return self._retry(lambda f: f.sendcmd("SITE " + args), tries=1)

    def _fire(self, args: str):
        """a command after which the server goes away (reboot, restart, launch)"""
        try:
            self.ftp.sendcmd("SITE " + args)
        except (OSError, EOFError, ftplib.Error):
            pass
        finally:
            self.close()

    def reboot(self):
        self._fire("REBOOT")

    def restart_aurora(self):
        self._fire("RESTART")

    def launch(self, path: str):
        """FTP style, e.g. /Hdd1/Games/X/default.xex or a GOD header (FTP is gone while a game runs)"""
        self._fire("LAUNCH " + path)

    def md5(self, path: str) -> str:
        r = self.site("MD5HASH " + path)
        m = re.search(r"\b([0-9A-Fa-f]{32})\b", r)
        if not m:
            raise ftplib.error_reply("no MD5 in reply: " + r)
        if set(m.group(1)) == {"0"}:
            raise ftplib.error_perm(f"550 {path}: not found (Aurora wants /Hdd1/... paths)")
        return m.group(1).lower()

    def wait_ready(self, timeout: float = 300, gone_first: bool = True, log=None) -> float:
        """after a reboot: wait for FTP to drop (if it hasn't), then to answer again.
        Returns seconds waited. Aurora's FTP comes up a little after its UI."""
        t0 = time.time()
        self.close()

        def up():
            try:
                s = socket.create_connection((self.cfg.host, 21), timeout=3)
                ok = s.recv(64).startswith(b"220")
                s.close()
                return ok
            except OSError:
                return False
        if gone_first:
            while up():
                if time.time() - t0 > 60:
                    raise ConsoleUnavailable("the console never went down; did the reboot happen?")
                time.sleep(1)
            if log:
                log(f"console went down after {time.time() - t0:.0f}s")
        while not up():
            if time.time() - t0 > timeout:
                raise ConsoleUnavailable(f"console not back in Aurora after {timeout:.0f}s "
                                         "(hung at boot? use the recovery USB stick)")
            time.sleep(2)
        time.sleep(3)          # let the server settle before logging in
        self.ping()
        return time.time() - t0

    # ---- listing ----
    def listdir(self, path: str) -> list:
        def op(f):
            f.cwd(path)
            lines = []
            f.retrlines("LIST", lines.append)
            out = []
            for l in lines:
                parts = l.split(None, 8)
                if len(parts) < 9 or parts[-1] in (".", ".."):
                    continue
                out.append(Entry(parts[-1], l.startswith("d"), unsigned32(int(parts[4])),
                                 " ".join(parts[5:8])))
            return out
        return self._retry(op)

    def exists(self, path: str) -> bool:
        d, n = split(path)
        try:
            return any(e.name.lower() == n.lower() for e in self.listdir(d))
        except ftplib.error_perm:
            return False

    def is_dir(self, path: str) -> bool:
        d, n = split(path)
        try:
            return any(e.name.lower() == n.lower() and e.is_dir for e in self.listdir(d))
        except ftplib.error_perm:
            return False

    def walk(self, path: str, rel: str = "") -> Iterator[tuple]:
        """yields (relative path, size) for every file under path"""
        for e in self.listdir(path):
            if e.is_dir:
                yield from self.walk(path.rstrip("/") + "/" + e.name, rel + e.name + "/")
            else:
                yield rel + e.name, e.size

    # ---- single files ----
    def size(self, path: str) -> Optional[int]:
        d, n = split(path)

        def op(f):
            f.cwd(d)
            try:
                sz = f.size(n)
                return None if sz is None else unsigned32(sz)
            except ftplib.error_perm:
                return None
        return self._retry(op)

    def crc(self, path: str) -> int:
        """CRC32 computed by the console itself"""
        d, n = split(path)

        def op(f):
            f.cwd(d)
            resp = f.sendcmd("XCRC " + n)
            body = resp.split("\n", 1)[1] if "\n" in resp else resp
            m = re.findall(r"\b([0-9A-Fa-f]{8})\b", body)
            if not m:
                raise ftplib.error_reply("no CRC in reply: " + resp)
            return int(m[-1], 16)
        return self._retry(op)

    def retr(self, path: str, callback: Callable[[bytes], None], rest: Optional[int] = None):
        d, n = split(path)

        def op(f):
            f.cwd(d)
            f.retrbinary("RETR " + n, callback, BLOCK, rest=rest)
        return self._retry(op, tries=1)

    def read_head(self, path: str, size: int) -> bytes:
        """the first `size` bytes of a file, without transferring the rest: the data connection
        is closed early and the control connection is dropped afterwards, so the next command
        starts clean (some servers answer an early close late or not at all)"""
        d, n = split(path)

        def op(f):
            f.cwd(d)
            f.voidcmd("TYPE I")
            conn = f.transfercmd("RETR " + n)
            buf = bytearray()
            try:
                while len(buf) < size:
                    chunk = conn.recv(min(BLOCK, size - len(buf)))
                    if not chunk:
                        break
                    buf.extend(chunk)
            finally:
                conn.close()
            return bytes(buf)
        try:
            return self._retry(op, tries=1)
        finally:
            self.close()

    def read(self, path: str) -> bytes:
        b = bytearray()
        self.retr(path, b.extend)
        return bytes(b)

    def download(self, path: str, local: str, progress: Optional[Callable[[int], None]] = None):
        os.makedirs(os.path.dirname(os.path.abspath(local)) or ".", exist_ok=True)
        tmp = local + ".part"
        got = [0]
        with open(tmp, "wb") as fh:
            def cb(c):
                fh.write(c)
                got[0] += len(c)
                if progress:
                    progress(got[0])
            self.retr(path, cb)
        os.replace(tmp, local)

    def mkdirs(self, path: str):
        def op(f):
            cur = ""
            for part in path.replace("\\", "/").strip("/").split("/"):
                cur += "/" + part
                try:
                    f.cwd(cur)
                except ftplib.error_perm:
                    self._guard(cur)      # only folders that get created are checked
                    f.mkd(cur)
        return self._retry(op)

    def upload(self, src, path: str, verify: bool = True, resume: bool = False,
               progress: Optional[Callable[[int], None]] = None) -> int:
        """src: local file path or bytes. Returns the CRC32 (verified against the console)."""
        if isinstance(src, (bytes, bytearray)):
            data_crc = zlib.crc32(src) & 0xFFFFFFFF
            total = len(src)
            opener = lambda: io.BytesIO(src)
        else:
            data_crc = crc32_file(src)
            total = os.path.getsize(src)
            opener = lambda: open(src, "rb")
        self._guard(path)
        d, n = split(path)
        self.mkdirs(d)
        have = (self.size(path) or 0) if resume else 0
        if have > total:
            have = 0
        if have < total or total == 0:
            sent = [have]

            def op(f):
                f.cwd(d)
                with opener() as fh:
                    fh.seek(have)

                    def cb(c):
                        sent[0] += len(c)
                        if progress:
                            progress(sent[0])
                    f.storbinary("STOR " + n, fh, BLOCK, callback=cb, rest=have or None)
            self._retry(op, tries=1)
        if verify:
            sz = self.size(path)
            if sz != total:
                raise RuntimeError(f"{path}: console has {sz} bytes, expected {total}")
            rc = self.crc(path)
            if rc != data_crc:
                raise RuntimeError(f"{path}: CRC32 on console {rc:08X} != local {data_crc:08X}")
        return data_crc

    def delete(self, path: str):
        self._guard(path)
        d, n = split(path)

        def op(f):
            f.cwd(d)
            f.delete(n)
        return self._retry(op)

    def rename(self, src: str, dst: str):
        """dst: a new name in the same folder"""
        if "/" in dst or "\\" in dst:
            raise ValueError("rename only within a folder")
        self._guard(src)
        d, n = split(src)
        self._guard(d + "/" + dst)

        def op(f):
            f.cwd(d)
            f.rename(n, dst)
        return self._retry(op)

    def rmtree(self, path: str) -> int:
        """delete a folder and everything in it; returns files deleted. Every path inside is
        checked against the allowlist first, so a refused file stops it before anything goes."""
        self._guard_tree(path)
        return self._rmtree(path)

    def _guard_tree(self, path: str):
        self._guard(path)
        for e in self.listdir(path):
            p = path.rstrip("/") + "/" + e.name
            if e.is_dir:
                self._guard_tree(p)
            else:
                self._guard(p)

    def _rmtree(self, path: str) -> int:
        count = 0
        for e in self.listdir(path):
            p = path.rstrip("/") + "/" + e.name
            if e.is_dir:
                count += self._rmtree(p)
            else:
                self.delete(p)
                count += 1
        parent, n = split(path)

        def op(f):
            f.cwd(parent)
            f.rmd(n)
        self._retry(op)
        return count


UNITS = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}


def parse_storage(text: str) -> dict:
    """Aurora's SITE STORAGEINFO -> {drive: (used_bytes, total_bytes)}"""
    out = {}
    for m in re.finditer(r"^\s*(\w+):\s*([\d.]+)\s*(\w+)\s*/\s*([\d.]+)\s*(\w+)", text, re.M):
        used = float(m.group(2)) * UNITS.get(m.group(3), 1)
        total = float(m.group(4)) * UNITS.get(m.group(5), 1)
        out[m.group(1)] = (used, total)
    return out


def storage_warnings(text: str, drives=("Hdd1", "OnBoardMU"), min_free_pct=10.0,
                     min_free_gb=10.0) -> list:
    """low-space warnings for the drives games and saves live on"""
    out = []
    for d, (used, total) in parse_storage(text).items():
        if d not in drives or not total:
            continue
        free = total - used
        pct = free / total * 100
        if pct < min_free_pct or (d == "Hdd1" and free < min_free_gb * 1e9):
            out.append(f"{d}: only {free / 1e9:.1f} GB free ({pct:.0f}%)")
    return out

