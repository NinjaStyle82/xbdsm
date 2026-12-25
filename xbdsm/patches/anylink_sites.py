"""Where the AnyLink360 patches go, found by code pattern (see xbdsm/sigs.py).

The patterns come from AnyLink360 v5.3.0 (PeerPressure build); V530 holds that build's
addresses, checked first. In another build each pattern must match exactly once, or the patch
refuses: then that code changed and the patch needs a look, not a guess.
Regenerate after updating a patch for a new build: python -m xbdsm.patches.anylink_sites FILE.xex
"""
from typing import Dict, Iterable

from .. import sigs
from ..xex import Xex

V530 = {
    "id_hook": 0x91D60C98,
    "id_resume": 0x91D60C9C,
    "in_hook": 0x91D60D40,
    "in_resume": 0x91D60D54,
    "in_fail": 0x91D60E0C,
    "in_report": 0x91D60DEC,
    "subtype_ex": 0x91DDF914,
    "subtype_std": 0x91DDF9C4,
    "xa_log": 0x91D8BD40,
    "xinput_hook": 0x91DE02C0,
    "kread_hook": 0x91DDF010,
    "kbm_enabled": 0x91D78CF8,
    "kbm_ready": 0x91D7A930,
    "kbm_state": 0x91D7A898,
}

SIGS = {
    "id_hook": sigs.decode(
        "6:555B063E 7F1BD040 41980000/FFFF0003 89770033 9AB70032 280B0000 41820000/FFFF0003 7EE3BB78 48000001/FC000003 48000000/FC000003 38600000 48000000/FC000003 38600000"),
    "id_resume": sigs.decode(
        "6:7F1BD040 41980000/FFFF0003 89770033 9AB70032 280B0000 41820000/FFFF0003 7EE3BB78 48000001/FC000003 48000000/FC000003 38600000 48000000/FC000003 38600000 382100B0"),
    "in_hook": sigs.decode(
        "6:38630204 48000000/FC000003 7D8802A6 9181FFF8 9421FFA0 7C8B2378 2B05000E 41980000/FFFF0003 89430033 280A0000 41820000/FFFF0003 89440001 388301F0"),
    "in_resume": sigs.decode(
        "6:7C8B2378 2B05000E 41980000/FFFF0003 89430033 280A0000 41820000/FFFF0003 89440001 388301F0 892B0000 5548403E 81430010 7D094B78 2B0A0000"),
    "in_fail": sigs.decode(
        "6:2B0B0000 419A0000/FFFF0003 7D6903A6 4E800421 38600000 48000000/FC000003 3860FFEA 38210060 8181FFF8 7D8803A6 4E800020 7D8802A6 9181FFF8"),
    "in_report": sigs.decode(
        "6:B12301FC 892B000C 896B000D 556B403E 7D6B4B78 B16301FE 419A0000/FFFF0003 816A0004 2B0B0000 419A0000/FFFF0003 7D6903A6 4E800421 38600000"),
    "subtype_ex": sigs.decode(
        "0:552907FA 991F0007 3880F3FF B15F000C 38690001 B15F000E B09F0004 987F0001 B17F0010 B17F0012 38210070 8181FFF8 7D8803A6 EBC1FFE8 EBE1FFF0 4E800020 00000000 7D8802A6 9181FFF8 FBC1FFE8 FBE1FFF0 9421FF90 3940000A 7C7F1B78 3963FFFE"),
    "subtype_std": sigs.decode(
        "0:552907FA 991F0007 3880F3FF B15F000C 38690001 B15F000E B09F0004 987F0001 B17F0010 B17F0012 38210070 8181FFF8 7D8803A6 EBC1FFE8 EBE1FFF0 4E800020 00000000 91DFF078 91D27080 7D8802A6 48000001/FC000003 3BE1FF40 9421FF40 7C751B78 7C9A2378"),
    "xa_log": sigs.decode(
        "6:38210070 8181FFF8 7D8803A6 EBC1FFE8 EBE1FFF0 4E800020 7D8802A6 9181FFF8 FBE1FFF0 F8810018 F8A10020 F8C10028 F8E10030"),
    "xinput_hook": sigs.decode(
        "6:419A0000/FFFF0003 39600000 5563063E 4E800020 91DFF078 91D270F0 7D8802A6 48000001/FC000003 3BE1FEF0 9421FEF0 7C781B78 907F0124 7CB72B78"),
    "kread_hook": sigs.decode(
        "6:38210060 8181FFF8 7D8803A6 4E800020 91DFF078 91D27020 7D8802A6 48000001/FC000003 3BE1FF30 9421FF30 7C9A2378 7CB92B78 7CD83378"),
    "kbm_enabled": sigs.decode(
        "6:382100F0 8181FFF8 7D8803A6 EBC1FFE8 EBE1FFF0 4E800020 3D600000/FFFF0000 894B0000/FFFF0000 312AFFFF 7C695110 4E800020 00000000 7D8802A6"),
    "kbm_ready": sigs.decode(
        "6:7C862850 21641388 7D440194 7D2A2050 7D231838 4E800020 3D600000/FFFF0000 396B0000/FFFF0000 894B0000/FFFF0000 2B0A0000 419A0000/FFFF0003 816B0000/FFFF0000 2F0B0000"),
    "kbm_state": sigs.decode(
        "6:382101B0 CBA1FF50 CBC1FF58 CBE1FF60 48000000/FC000003 00000000 7D8802A6 9181FFF8 9421FFA0 48000001/FC000003 3D600000/FFFF0000 894B0000/FFFF0000 2B0A0000"),
}


def sites(x: Xex, names: Iterable[str]) -> Dict[str, int]:
    """the named patch points, plus the free space: guitar_cave, inject_cave (after .text) and
    block (after .data)"""
    want = {n: SIGS[n] for n in names}
    out = sigs.locate(x, want, V530)
    t0, t1 = sigs.free_after(x, ".text")
    cave = (t0 + 0xFF) // 0x100 * 0x100
    out.update(guitar_cave=cave, inject_cave=cave + 0x100, cave_end=t1)
    d0, d1 = sigs.free_after(x, ".data")
    out.update(block=(d0 + 0x7F) // 0x80 * 0x80, block_end=d1)
    return out


if __name__ == "__main__":                    # print fresh patterns for a build's V530 points
    import sys
    x = Xex.load(sys.argv[1])
    for n, va in V530.items():
        print(f'    "{n}": sigs.decode(\n        "{sigs.encode(sigs.make(x, va, *SIGS[n][0:1], len(SIGS[n][1]) - 1 - SIGS[n][0]))}"),')
