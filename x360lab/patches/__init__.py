"""Binary patches, by name. Each module has NAME, DESCRIPTION, DEFAULTS and apply(xex, **opts)."""
from . import anylink_guitar, anylink_inject

ALL = {m.NAME: m for m in (anylink_guitar, anylink_inject)}
