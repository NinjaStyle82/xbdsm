"""Xbox / Xbox 360 disc images (XDVDFS): list and extract the game partition of an ISO.

A disc image holds a game partition at a fixed offset (0 for a trimmed "xiso", 0x18300000 XGD1,
0xFD90000 XGD2, 0x2080000 XGD3). Its volume descriptor sits in sector 32 of that partition
(2048-byte sectors) and begins with MICROSOFT*XBOX*MEDIA, followed by the root directory's
sector and size (little endian). A directory is a binary tree of entries: left and right
subtree offsets (u16, in 4-byte units from the directory's start), first sector (u32), size
(u32), attributes (u8, 0x10 directory), name length (u8), name. Entries never cross a sector;
the rest of a sector is padding (0xFF).
"""
import os
import re
import struct
from dataclasses import dataclass
from typing import Callable, Iterator, Optional

SECTOR = 2048
MAGIC = b"MICROSOFT*XBOX*MEDIA"
OFFSETS = (0, 0xFD90000, 0x2080000, 0x18300000)    # xiso, XGD2, XGD3, XGD1
ATTR_DIR = 0x10
NAME_OK = re.compile(r"^[^\\/:*?\"<>|\x00-\x1f]{1,42}$")


@dataclass
class Entry:
    path: str          # with "/" separators, relative to the disc root
    sector: int
    size: int
    is_dir: bool


class XisoError(ValueError):
    pass


class Xiso:
    def __init__(self, path: str):
        self.path = path
        self.f = open(path, "rb")
        self.base = None
        for off in OFFSETS:
            self.f.seek(off + 32 * SECTOR)
            head = self.f.read(28)
            if head[:20] == MAGIC:
                self.base = off
                self.root_sector, self.root_size = struct.unpack("<II", head[20:28])
                break
        if self.base is None:
            raise XisoError(f"{path}: no Xbox disc volume (XDVDFS) found")

    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _read(self, sector: int, size: int) -> bytes:
        self.f.seek(self.base + sector * SECTOR)
        return self.f.read(size)

    def _dir(self, sector: int, size: int, prefix: str, depth: int = 0) -> Iterator[Entry]:
        if size == 0:
            return
        if depth > 32:
            raise XisoError("directory tree too deep: damaged image")
        table = self._read(sector, size)
        seen = set()
        stack = [0]
        while stack:
            off = stack.pop()
            if off in seen or off + 14 > len(table):
                continue
            seen.add(off)
            left, right, sec, sz, attr, n = struct.unpack("<HHIIBB", table[off:off + 14])
            if left == 0xFFFF and right == 0xFFFF and sec == 0xFFFFFFFF:
                continue                                    # padding: an empty directory
            name = table[off + 14:off + 14 + n].decode("latin-1")
            if not NAME_OK.match(name) or name in (".", ".."):
                raise XisoError(f"unsafe or damaged name in the image: {name!r}")
            path = f"{prefix}{name}"
            is_dir = bool(attr & ATTR_DIR)
            yield Entry(path, sec, sz, is_dir)
            if is_dir:
                yield from self._dir(sec, sz, path + "/", depth + 1)
            for nxt in (left, right):
                if nxt and nxt != 0xFFFF:
                    stack.append(nxt * 4)

    def entries(self) -> Iterator[Entry]:
        return self._dir(self.root_sector, self.root_size, "")

    def read_file(self, e: Entry) -> bytes:
        return self._read(e.sector, e.size)

    def extract(self, dest: str, progress: Optional[Callable[[int, int], None]] = None) -> int:
        """write every file under dest; returns the number of files"""
        entries = list(self.entries())
        total = sum(e.size for e in entries if not e.is_dir)
        done = n = 0
        root = os.path.abspath(dest)
        for e in entries:
            out = os.path.abspath(os.path.join(root, *e.path.split("/")))
            if os.path.commonpath([root, out]) != root:
                raise XisoError(f"{e.path}: outside the destination")
            if e.is_dir:
                os.makedirs(out, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(out), exist_ok=True)
            self.f.seek(self.base + e.sector * SECTOR)
            left = e.size
            with open(out, "wb") as fh:
                while left:
                    chunk = self.f.read(min(left, 1 << 22))
                    if not chunk:
                        raise XisoError(f"{e.path}: image ends early")
                    fh.write(chunk)
                    left -= len(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
            n += 1
        return n
