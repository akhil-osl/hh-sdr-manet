"""Link status: what the last board reads said, and how old they are.

No Tkinter and no board I/O here. A read is never shown as live once it is
old or the last attempt failed: view() flags such values as stale.

The board reports counters, not a link flag. The link is "up" when the good
frame count rose since the previous good read, "down" when it did not, and
"unknown" when there is nothing to compare (first read, or the counter went
backwards after a restart). link_status is shown but not used for the verdict:
it stayed 7 with the far transmitter off (docs/BOARD-RUNBOOK.md, section 5).

Neighbours come from the snapshot file that hh-node rewrites once per
superframe (tools/node/node_status.h). Each quality value is shown only when its
valid bit is set. The snapshot is stale when the read failed, is old, or its
sequence number has stopped rising (the writer stopped).

TODO: the number of RF heads is not defined, so one head is shown.
"""
from __future__ import annotations

from dataclasses import dataclass, field

LINK_UP = "up"
LINK_DOWN = "down"
LINK_UNKNOWN = "unknown"
STALE_AFTER_S = 5.0
RF_HEAD = 0
NEIGHBOURS_NOTE = "Not configured: set status.snapshot_file to the hh-node --status file."
NO_SNAPSHOT_NOTE = "No snapshot on the board: is hh-node running with --status?"
NO_VALUE = "--"

# Valid bits of the MAC link record (include/hhsdr/mac/mac.h, HH_MAC_L_*_VALID).
V_RSSI, V_SNR, V_PER_FROM, V_PER_TO, V_CRC_FAIL = 0x0001, 0x0002, 0x0004, 0x0008, 0x0200

COUNTER_KEYS = ("crc_ok_count", "crc_bad_count", "link_status")


@dataclass(frozen=True)
class Reading:
    """One good read: the three board values and the link verdict from the previous read."""
    crc_ok: int
    crc_bad: int
    lock: int
    link: str


class SnapshotError(ValueError):
    """A snapshot text that is not in the documented layout."""


@dataclass(frozen=True)
class Neighbour:
    """One neighbour line of the snapshot, as the MAC reported it."""
    air: int
    node: int
    heard_sf: int
    rx: int
    flags: int
    rssi_qdb: int
    snr_qdb: int
    per_from: int
    per_to: int
    crc_fail: int


@dataclass(frozen=True)
class Snapshot:
    seq: int
    superframe: int
    node: int
    air: int
    net: int
    neighbours: tuple = ()


@dataclass(frozen=True)
class Part:
    """The last good reading, when it was read, and the last error."""
    value: Reading | None = None
    read_at: float | None = None
    error: str = ""
    snap: Snapshot | None = None
    snap_changed_at: float | None = None


@dataclass(frozen=True)
class HeadRow:
    head: int
    link: str
    crc_ok: int
    crc_bad: int
    lock: int
    age_s: float
    stale: bool


@dataclass(frozen=True)
class NeighbourRow:
    """One neighbour as shown: a quality value is NO_VALUE when its valid bit is clear."""
    air: int
    node: int
    snr: str
    rssi: str
    per_from: str
    heard_sf: int
    rx: int
    flags: int
    age_s: float
    stale: bool


@dataclass(frozen=True)
class StatusView:
    heads: list = field(default_factory=list)
    error: str = ""
    neighbours: list = field(default_factory=list)
    neighbour_note: str = ""
    node_text: str = ""


class StatusModel:
    """What the last reads said. Times are the caller's monotonic seconds."""

    def __init__(self, stale_after_s: float = STALE_AFTER_S, snapshot_expected: bool = False) -> None:
        self.stale_after_s = stale_after_s
        self.snapshot_expected = snapshot_expected
        self._part = Part()

    def clear(self) -> None:
        self._part = Part()

    def set_reading(self, at: float, counters: dict | None, error: str = "",
                    snapshot: Snapshot | None = None) -> None:
        """Record one read: the counters by name, or the error. A failure keeps the old value.

        snapshot is the neighbour snapshot of the same read, or None if the board had none."""
        old = self._part
        if counters is not None and not error:
            try:
                ok, bad, lock = (int(counters[k]) for k in COUNTER_KEYS)
            except (KeyError, TypeError, ValueError):
                error = "reply is missing a counter"
            else:
                changed = at if snapshot is not None and (old.snap is None or old.snap.seq != snapshot.seq) \
                    else old.snap_changed_at if snapshot is not None else None
                self._part = Part(Reading(ok, bad, lock, _link(old.value, ok)), at, "", snapshot, changed)
                return
        self._part = Part(old.value, old.read_at, error or "no reply", old.snap, old.snap_changed_at)

    def view(self, now: float) -> StatusView:
        """Rows for the display. A value is stale after a failed read or when old."""
        part = self._part
        if part.value is None:
            return StatusView([], part.error, [], self._note())
        age = max(0.0, now - part.read_at)
        stale = bool(part.error) or age > self.stale_after_s
        v = part.value
        head = HeadRow(RF_HEAD, v.link, v.crc_ok, v.crc_bad, v.lock, age, stale)
        snap = part.snap
        if snap is None:
            return StatusView([head], part.error, [], self._note())
        snap_age = max(0.0, now - part.snap_changed_at)
        snap_stale = stale or snap_age > self.stale_after_s
        rows = [_neighbour_row(n, snap_age, snap_stale) for n in snap.neighbours]
        return StatusView([head], part.error, rows, "" if rows else "No neighbour heard yet.",
                          f"node {snap.node} (air 0x{snap.air:04X}), net {snap.net}")

    def _note(self) -> str:
        """What to say when there is no snapshot to show."""
        return NO_SNAPSHOT_NOTE if self.snapshot_expected else NEIGHBOURS_NOTE


def _link(previous: Reading | None, crc_ok: int) -> str:
    """Link verdict from the good frame count against the previous good read."""
    if previous is None or crc_ok < previous.crc_ok:
        return LINK_UNKNOWN
    return LINK_UP if crc_ok > previous.crc_ok else LINK_DOWN


def _neighbour_row(n: Neighbour, age: float, stale: bool) -> NeighbourRow:
    """A table row: each quality value only if its valid bit is set. Units are as the MAC names them (qdB)."""
    def pick(bit: int, text: str) -> str:
        return text if n.flags & bit else NO_VALUE
    return NeighbourRow(n.air, n.node, pick(V_SNR, f"{n.snr_qdb} qdB"), pick(V_RSSI, f"{n.rssi_qdb} qdB"),
                        pick(V_PER_FROM, f"{n.per_from / 100:.2f} %"), n.heard_sf, n.rx, n.flags, age, stale)


def _fields(line: str, want: tuple, base: int = 10) -> dict:
    """key=value words of one line as ints. Raises SnapshotError if a wanted key is absent or not a number."""
    found = dict(w.split("=", 1) for w in line.split() if "=" in w)
    out = {}
    for key in want:
        try:
            out[key] = int(found[key], 0 if key == "flags" else base)
        except (KeyError, ValueError):
            raise SnapshotError(f"snapshot line has no usable {key}: {line!r}") from None
    return out


def parse_snapshot(text: str) -> Snapshot:
    """Parse the hh-node snapshot (tools/node/node_status.h). Raises SnapshotError."""
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines or lines[0].startswith("neighbour"):
        raise SnapshotError("snapshot has no header line")
    head = _fields(lines[0], ("seq", "superframe", "node", "air", "net"))
    keys = ("air", "node", "heard_sf", "rx", "flags", "rssi_qdb", "snr_qdb", "per_from", "per_to", "crc_fail")
    neighbours = tuple(Neighbour(**_fields(l, keys)) for l in lines[1:] if l.startswith("neighbour "))
    return Snapshot(neighbours=neighbours, **head)
