"""Test fixtures: AnyLink360 v5.3.0's AnyLink360_PeerPressure.xex (from its GitHub release),
saved as AnyLink360.xex in XBDSM_FIXTURES (default ~/.xbdsm/fixtures). The patched builds the
tests use are made from it, so that one file is all they need."""
import os
import tempfile

FIX = os.environ.get("XBDSM_FIXTURES") or os.path.expanduser("~/.xbdsm/fixtures")
ORIG = os.path.join(FIX, "AnyLink360.xex")
_DERIVED = os.path.join(tempfile.gettempdir(), "xbdsm-test-fixtures")
have_fixtures = os.path.exists(ORIG)


def derived(name: str, **patch) -> str:
    """ORIG with anylink-guitar applied (with `patch` settings), built once and cached"""
    from xbdsm.patches import anylink_guitar
    from xbdsm.xex import Xex
    os.makedirs(_DERIVED, exist_ok=True)
    out = os.path.join(_DERIVED, name)
    if not os.path.exists(out) and have_fixtures:
        x = Xex.load(ORIG)
        anylink_guitar.apply(x, **patch)
        with open(out, "wb") as fh:
            fh.write(x.build())
    return out


# the normal setup's build (CRC 64A35B8E) and a different valid one
DEPLOYED = derived("AnyLink360_guitar.xex") if have_fixtures else ""
OTHER = derived("AnyLink360_guitar_tilt2c.xex", tilt_on=0x2C) if have_fixtures else ""
