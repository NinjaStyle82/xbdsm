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
                out.append(Entry(parts[-1], l.startswith("d"), int(parts[4]), " ".join(parts[5:8])))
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
                return f.size(n)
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
        """delete a folder and everything in it; returns files deleted. Callers guard this."""
        self._guard(path)
        count = 0
        for e in self.listdir(path):
            p = path.rstrip("/") + "/" + e.name
            if e.is_dir:
                count += self.rmtree(p)
            else:
                self.delete(p)
                count += 1
        parent, n = split(path)

        def op(f):
            f.cwd(parent)
            f.rmd(n)
        self._retry(op)
        return count
