"""Games-on-Demand (SVOD) packages: verify a package against its own SHA-1 hash tree.

Part file (DataNNNN), 0xA290000 bytes max:
  [master hash block 0x1000] then up to 0xCB subparts of
  [sub hash block 0x1000][up to 0xCC data blocks of 0x1000]
  sub hash block:    SHA1 of each data block in the subpart (0xCC x 20 bytes)
  master hash block: SHA1 of each sub hash block (0xCB x 20), then SHA1 of the next part's
                     master hash block
  header (the file beside the .data folder): holds SHA1(part 0's master hash block)
"""
import hashlib
import os
import queue
import threading
from dataclasses import dataclass, field
from typing import Iterable, List, Optional

BLK = 0x1000
SUBPARTS = 0xCB
BLOCKS = 0xCC
ZERO20 = bytes(20)


@dataclass
class Result:
    name: str
    parts: int = 0
    blocks: int = 0
    errors: List[str] = field(default_factory=list)
    chain_ok: bool = False
    root_ok: bool = False

    @property
    def ok(self) -> bool:
        return self.parts > 0 and not self.errors and self.chain_ok and self.root_ok

    def summary(self) -> str:
        return (f"{self.name}: {self.parts} parts, {self.blocks * BLK / 1e9:.2f} GB checked, "
                f"part chain {'ok' if self.chain_ok else 'BROKEN'}, "
                f"root hash {'ok' if self.root_ok else 'NOT FOUND'}, {len(self.errors)} errors "
                f"-> {'INTACT' if self.ok else 'PROBLEMS'}")


class Checker:
    def __init__(self, name: str, on_error=None):
        self.r = Result(name)
        self.on_error = on_error
        self._mht_hashes: List[bytes] = []
        self._mht_next: List[bytes] = []

    def _err(self, msg):
        self.r.errors.append(msg)
        if self.on_error:
            self.on_error(msg)

    def part(self, idx: int, blocks: Iterable[bytes]):
        """blocks: the part file as consecutive 0x1000-byte blocks"""
        it = iter(blocks)
        mht = next(it, None)
        if mht is None:
            self._err(f"part {idx}: empty file")
            return
        self._mht_hashes.append(hashlib.sha1(mht).digest())
        self._mht_next.append(mht[SUBPARTS * 20:SUBPARTS * 20 + 20])
        for s in range(SUBPARTS):
            sht = next(it, None)
            if sht is None:
                if any(mht[r * 20:r * 20 + 20] != ZERO20 for r in range(s, SUBPARTS)):
                    self._err(f"part {idx}: file ends before subpart {s}, which the master table lists")
                return
            if hashlib.sha1(sht).digest() != mht[s * 20:s * 20 + 20]:
                self._err(f"part {idx} subpart {s}: hash block does not match the master table")
            for b in range(BLOCKS):
                data = next(it, None)
                if data is None:
                    if any(sht[r * 20:r * 20 + 20] != ZERO20 for r in range(b, BLOCKS)):
                        self._err(f"part {idx} subpart {s}: file ends at block {b}, hash table lists more")
                    return
                self.r.blocks += 1
                if hashlib.sha1(data).digest() != sht[b * 20:b * 20 + 20]:
                    off = (1 + s * (BLOCKS + 1) + 1 + b) * BLK
                    self._err(f"part {idx} subpart {s} block {b}: data corrupt (file offset 0x{off:X})")
        if next(it, None) is not None:
            self._err(f"part {idx}: file longer than a full part")

    def finish(self, header: bytes) -> Result:
        h = self._mht_hashes
        self.r.parts = len(h)
        self.r.chain_ok = all(self._mht_next[i] == h[i + 1] for i in range(len(h) - 1))
        self.r.root_ok = bool(h) and header.find(h[0]) >= 0
        return self.r


def _file_blocks(path: str):
    with open(path, "rb") as fh:
        while True:
            b = fh.read(BLK)
            if not b:
                return
            if len(b) != BLK:
                raise ValueError(f"{path}: size is not a multiple of 0x1000")
            yield b


def find_header_local(folder: str) -> str:
    """folder: <TitleID> dir or its 00007000 dir, or the header file itself"""
    if os.path.isfile(folder):
        return folder
    sub = os.path.join(folder, "00007000") if os.path.isdir(os.path.join(folder, "00007000")) else folder
    heads = [os.path.join(sub, n) for n in os.listdir(sub)
             if os.path.isfile(os.path.join(sub, n)) and os.path.isdir(os.path.join(sub, n + ".data"))]
    if len(heads) != 1:
        raise SystemExit(f"{folder}: expected one GOD package, found {len(heads)}")
    return heads[0]


def verify_local(folder: str, on_error=None) -> Result:
    hp = find_header_local(folder)
    d = hp + ".data"
    c = Checker(hp, on_error)
    for i, n in enumerate(sorted(x for x in os.listdir(d) if x.startswith("Data"))):
        c.part(i, _file_blocks(os.path.join(d, n)))
    with open(hp, "rb") as fh:
        return c.finish(fh.read())


def find_header_remote(con, folder: str) -> str:
    folder = folder.rstrip("/")
    sub = folder + "/00007000" if con.is_dir(folder + "/00007000") else folder
    ents = con.listdir(sub)
    dirs = {e.name for e in ents if e.is_dir}
    heads = [e.name for e in ents if not e.is_dir and e.name + ".data" in dirs]
    if len(heads) != 1:
        raise SystemExit(f"{folder}: expected one GOD package on the console, found {len(heads)}")
    return sub + "/" + heads[0]


def verify_remote(con, folder: str, on_error=None, progress=None) -> Result:
    """streams the package from the console; nothing is saved"""
    hp = find_header_remote(con, folder)
    header = con.read(hp)
    d = hp + ".data"
    parts = sorted((e.name, e.size) for e in con.listdir(d) if not e.is_dir and e.name.startswith("Data"))
    total = sum(s for _, s in parts)
    done = 0
    c = Checker(hp, on_error)
    for i, (n, size) in enumerate(parts):
        q: "queue.Queue[Optional[bytes]]" = queue.Queue(maxsize=8192)
        buf = bytearray()

        def cb(chunk):
            nonlocal done
            buf.extend(chunk)
            while len(buf) >= BLK:
                q.put(bytes(buf[:BLK]))
                del buf[:BLK]
            done += len(chunk)
            if progress:
                progress(done, total)

        def gen():
            while True:
                b = q.get()
                if b is None:
                    return
                yield b

        th = threading.Thread(target=c.part, args=(i, gen()), daemon=True)
        th.start()
        try:
            con.retr(d + "/" + n, cb)
        finally:
            q.put(None)
            th.join()
    return c.finish(header)
