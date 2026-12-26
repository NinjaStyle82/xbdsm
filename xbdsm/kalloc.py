"""Memory from the kernel's allocator, for buffers bigger than the spare space at the ends of
modules (the trace ring of `remote files --kernel`).

xbdm can only read and write memory: it has no command to allocate. So a thread is borrowed:
a one-shot routine goes on the kernel's NtCreateFile (a file function shown safe to trace) and
acts only when the caller is xbdm itself. The PC then asks xbdm to list a folder, which makes
xbdm's own thread (a system thread) call NtOpenFile. That thread claims the routine (lwarx /
stwcx., so only one thread ever does), makes a normal stack frame, saves r3-r10 and the return
address, calls ExAllocatePoolWithTag, writes the address into a mailbox, restores everything
and carries on into NtOpenFile as if nothing happened. Every other caller goes straight
through. Then the routine is taken out again.

The memory is system pool (the caller is a system thread), so it survives a game starting or
quitting; it is never freed (a reboot clears it; sessions end with one).

Mailbox (8 bytes, in spare writable space of a module that stays loaded): state (0 armed,
1 claimed, 2 done), then the address (0 if the allocator failed).
"""
import struct
import time
from typing import Optional, Tuple

from .asm import Asm, addi, cmplw, cmpwi, li, lis, lwz, ori, stw, stwu
from .hook import relocate
from .trace import (LWSYNC, MFLR_R12, PERSISTENT, SCN_EXEC, SCN_WRITE, TraceError, ld, lwarx,
                    mflr, mtctr, reads_scratch, std, stwcx_, tails, zero_run)
from .xbdm import Xbdm, XbdmError

KERNEL = "xboxkrnl.exe"
HOOK = "NtCreateFile"                   # xbdm lists folders through it (checked live)
ALLOC = "ExAllocatePoolWithTag"          # (size r3, tag r4) -> pointer or 0
TAG = 0x78626473                         # 'xbds'
FRAME = 0x90                             # our stack frame: r3-r10 at 0x40..0x7F
STUB_MAX = 64 * 4


def mtlr(rs): return (31 << 26) | (rs << 21) | (8 << 16) | (467 << 1)
def bctrl(): return 0x4E800421


def build_alloc_stub(org: int, target: int, displaced: int, lo: int, hi: int, mailbox: int,
                     alloc: int, size: int, tag: int = TAG) -> bytes:
    """the one-shot routine: if lo <= caller < hi and the mailbox is armed, allocate `size`
    bytes and post the address; then the displaced instruction and back to target+4"""
    a = Asm(org)
    a.emit(mflr(12),                                            # caller's return address
           lis(11, lo >> 16), ori(11, 11, lo & 0xFFFF), cmplw(0, 12, 11))
    a.blt(0, "skip")
    a.emit(lis(11, hi >> 16), ori(11, 11, hi & 0xFFFF), cmplw(0, 12, 11))
    a.bge(0, "skip")
    a.emit(lis(11, mailbox >> 16), ori(11, 11, mailbox & 0xFFFF))
    a.label("claim")
    a.emit(lwarx(12, 0, 11), cmpwi(0, 12, 0))
    a.bne(0, "skip")                                            # done or someone else has it
    a.emit(li(12, 1), stwcx_(12, 0, 11))
    a.bne(0, "claim")
    # a normal call: frame, LR and the caller's argument registers saved
    a.emit(mflr(12), stw(12, -8, 1), stwu(1, -FRAME, 1))
    for i, r in enumerate(range(3, 11)):
        a.emit(std(r, 0x40 + 8 * i, 1))
    a.emit(lis(3, size >> 16), ori(3, 3, size & 0xFFFF),
           lis(4, tag >> 16), ori(4, 4, tag & 0xFFFF),
           lis(11, alloc >> 16), ori(11, 11, alloc & 0xFFFF), mtctr(11), bctrl())
    a.emit(lis(11, mailbox >> 16), ori(11, 11, mailbox & 0xFFFF),
           stw(3, 4, 11), LWSYNC, li(12, 2), stw(12, 0, 11))      # address, then "done"
    for i, r in enumerate(range(3, 11)):
        a.emit(ld(r, 0x40 + 8 * i, 1))
    a.emit(addi(1, 1, FRAME), lwz(12, -8, 1), mtlr(12))
    a.label("skip")
    relocate(displaced, target, a)
    a.b(target + 4)
    code = a.link()
    if len(code) > STUB_MAX:
        raise TraceError("allocation routine too long")
    return code


def _module(x: Xbdm, name: str):
    return next((m for m in x.modules() if m.get("name", "").lower() == name.lower()), None)


def _space(x: Xbdm, flag: int, need: int, near: Optional[int] = None) -> int:
    """spare space in a module that stays loaded (within branch range of near, for code)"""
    for start, end, mod in sorted(tails(x, flag), key=lambda t: PERSISTENT.index(t[2].lower())
                                  if t[2].lower() in PERSISTENT else 99):
        if mod.lower() not in PERSISTENT:
            continue
        if near is not None and (abs(start - near) >= 0x1FFFFF0 or abs(end - near) >= 0x1FFFFF0):
            continue
        at = zero_run(x, start, end, need, from_end=True)
        if at is not None:
            x.write_memory(at, bytes(need))                     # test-write the zeros there
            if x.read_memory(at, need) == bytes(need):
                return at
    raise TraceError(f"no spare {'code' if flag == SCN_EXEC else 'data'} space for the allocation")


def list_a_folder(x: Xbdm):
    """make xbdm open a folder (read-only): the root of its first drive"""
    drives = x.drives() or ["HDD"]
    try:
        x.dirlist(drives[0] + ":\\")
    except XbdmError:
        pass


def allocate(x: Xbdm, size: int, cache_dir: Optional[str] = None, trigger=None,
             timeout: float = 10, log=print, hook: str = HOOK) -> int:
    """size bytes of system pool; returns the address. trigger(x) makes xbdm call the hooked
    file function (default: list a folder, read-only)"""
    from .symbols import system_symbols
    k = system_symbols(x, KERNEL, cache_dir)
    xb = _module(x, "xbdm.xex")
    if k is None or xb is None:
        raise TraceError("needs the kernel's names and xbdm loaded (a session)")
    if hook not in ("NtOpenFile", "NtCreateFile"):              # shown safe to trace
        raise TraceError(f"{hook}: the allocation goes only on NtOpenFile or NtCreateFile")
    target, alloc = k.address_of(hook), k.address_of(ALLOC)
    lo, hi = int(xb["base"], 0), int(xb["base"], 0) + int(xb["size"], 0)
    prev, word = struct.unpack(">II", x.read_memory(target - 4, 8))
    if word != MFLR_R12 or reads_scratch(word):
        raise TraceError(f"{hook} starts with {word:08X}, not mflr r12: not touching it")
    mailbox = _space(x, SCN_WRITE, 8)
    stub = _space(x, SCN_EXEC, STUB_MAX, near=target)
    code = build_alloc_stub(stub, target, word, lo, hi, mailbox, alloc, size)
    x.write_memory(stub, code)
    if x.read_memory(stub, len(code)) != code:
        raise TraceError("allocation routine didn't write correctly")
    x.write_memory(target, struct.pack(">I", (18 << 26) | ((stub - target) & 0x3FFFFFC)))
    try:
        (trigger or list_a_folder)(x)
        t0 = time.time()
        while time.time() - t0 < timeout:
            state, addr = struct.unpack(">II", x.read_memory(mailbox, 8))
            if state == 2:
                break
            time.sleep(0.2)
        else:
            raise TraceError(f"xbdm's thread never came through {hook} (state {state})")
    finally:
        x.write_memory(target, struct.pack(">I", word))             # original first instruction
        time.sleep(0.2)                                             # let a thread inside finish
        x.write_memory(stub, bytes(len(code)))
        x.write_memory(mailbox, bytes(8))
    if not addr:
        raise TraceError(f"{ALLOC}({size}) returned 0")
    log(f"allocated {size} bytes of system pool at {addr:08X} (freed at the next reboot)")
    return addr
