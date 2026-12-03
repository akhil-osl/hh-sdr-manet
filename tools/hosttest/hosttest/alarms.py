"""Alarms of the status application, built only from values the status reads already give.

No Tkinter and no board I/O here. Time is the caller's seconds (an injected
clock), never the system clock. The engine is fed by the controller after each
read (on_read) and by a timer (tick), and keeps the active alarms and a
history of fixed size.

Alarm list and conditions: README.md, section Alarms.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from enum import IntEnum

from .status import HeadRow, Snapshot


class Severity(IntEnum):
    INFO = 0
    MINOR = 1
    MAJOR = 2
    CRITICAL = 3

    @property
    def label(self) -> str:
        """Name as shown."""
        return self.name.capitalize()


@dataclass(frozen=True)
class AlarmLimits:
    """PLACEHOLDER values. Every number that sets when an alarm raises, clears or is dropped.

    TODO: replace each value once the real limits are known.
    """
    source_timeout_s: float = 10.0    # T_SOURCE: no good read for this long
    snapshot_timeout_s: float = 10.0  # T_SNAP: snapshot seq not rising for this long
    neighbour_silent_sf: int = 10     # N_SF: neighbour not heard for more than this many superframes
    bad_frames_per_read: int = 5      # BAD_RATE: crc_bad_count rise per read above this raises
    bad_clear_reads: int = 3          # reads at or below BAD_RATE in a row that clear the alarm
    no_frames_reads: int = 3          # A3: reads in a row with the link down before it raises
    history_size: int = 200           # records kept; the oldest is dropped first


PLACEHOLDER_LIMITS = AlarmLimits()

# Alarm codes, as listed in the README.
SOURCE_LOST = "A1"
SNAPSHOT_STOPPED = "A2"
NO_GOOD_FRAMES = "A3"
COUNTER_RESET = "A4"
NEIGHBOUR_SILENT = "A5"
BAD_FRAME_RATE = "A6"
RADIO_NOT_OPERATIONAL = "A7"

NAMES = {
    SOURCE_LOST: ("Status source lost", Severity.MAJOR),
    SNAPSHOT_STOPPED: ("Snapshot writer stopped", Severity.MAJOR),
    NO_GOOD_FRAMES: ("No good frames", Severity.MINOR),
    COUNTER_RESET: ("Counter reset", Severity.INFO),
    NEIGHBOUR_SILENT: ("Neighbour not heard", Severity.MINOR),
    BAD_FRAME_RATE: ("Bad frame rate", Severity.MINOR),
    RADIO_NOT_OPERATIONAL: ("Radio not operational", Severity.MAJOR),
}

RAISED = "raised"
CLEARED = "cleared"
EVENT = "event"


@dataclass(frozen=True)
class AlarmRecord:
    """One history entry: an alarm raised or cleared, or an Info event."""
    time: float
    node: str
    severity: Severity
    code: str
    subject: str
    state: str
    text: str

    @property
    def name(self) -> str:
        """Alarm name as shown."""
        return NAMES[self.code][0]


class AlarmEngine:
    """Active alarms and a bounded history for one status source."""

    def __init__(self, limits: AlarmLimits = PLACEHOLDER_LIMITS, node: str = "") -> None:
        self.limits = limits
        self.reset(node)

    def reset(self, node: str = "") -> None:
        """Forget everything. node is the label used until the snapshot names the node."""
        self.node = node
        self.origin: float | None = None    # clock value when monitoring first started
        self._active: dict[tuple, AlarmRecord] = {}
        self._history: deque = deque(maxlen=self.limits.history_size)
        self._monitoring = False
        self._last_good = 0.0
        self._snap_seq: int | None = None
        self._snap_changed: float | None = None
        self._seen_good = False
        self._down_reads = 0
        self._prev_bad: int | None = None
        self._bad_ok_reads = 0

    def set_monitoring(self, now: float, on: bool) -> None:
        """Start or stop judging time-outs. A stopped source is not a lost source."""
        self._monitoring = on
        if on:
            if self.origin is None:
                self.origin = now
            self._last_good = now
            self._snap_changed = now if self._snap_seq is not None else None

    def on_read(self, now: float, error: str, head: HeadRow | None, snapshot: Snapshot | None,
                operational: int | None) -> None:
        """Apply one read. error is set (and head None) when the read failed."""
        if error or head is None:
            self._raise(now, SOURCE_LOST, "", error or "no reply")
            return
        self._clear(now, SOURCE_LOST, "")
        self._last_good = now
        self._link(now, head)
        self._bad_frames(now, head)
        if snapshot is not None:
            self._snapshot(now, snapshot)
        if operational is not None:
            if operational == 0:
                self._raise(now, RADIO_NOT_OPERATIONAL, "", "radioctl status says operational=0")
            else:
                self._clear(now, RADIO_NOT_OPERATIONAL, "")
        self.tick(now)

    def tick(self, now: float) -> None:
        """Judge the time-outs. Call on a timer, whether or not a read arrived."""
        if not self._monitoring:
            return
        lost = (SOURCE_LOST, "") in self._active
        gap = now - self._last_good
        if not lost and gap > self.limits.source_timeout_s:
            self._raise(now, SOURCE_LOST, "", f"no good read for {gap:.0f} s")
            lost = True
        if lost or self._snap_changed is None:
            return    # a lost source explains an unchanged snapshot
        gap = now - self._snap_changed
        if gap > self.limits.snapshot_timeout_s:
            self._raise(now, SNAPSHOT_STOPPED, "", f"snapshot seq {self._snap_seq} unchanged for {gap:.0f} s")

    def active(self) -> list[AlarmRecord]:
        """Raised alarms, most severe first, then oldest first."""
        return sorted(self._active.values(), key=lambda a: (-a.severity, a.time))

    def grouped(self) -> dict[str, list[AlarmRecord]]:
        """Active alarms per node label."""
        groups: dict[str, list[AlarmRecord]] = {}
        for alarm in self.active():
            groups.setdefault(alarm.node, []).append(alarm)
        return groups

    def history(self) -> list[AlarmRecord]:
        """History, oldest first. Holds at most limits.history_size records."""
        return list(self._history)

    def history_by_node(self) -> dict[str, list[AlarmRecord]]:
        """History per node label, oldest first."""
        groups: dict[str, list[AlarmRecord]] = {}
        for rec in self._history:
            groups.setdefault(rec.node, []).append(rec)
        return groups

    # -- conditions ------------------------------------------------------

    def _link(self, now: float, head: HeadRow) -> None:
        """A3 from the link verdict, A4 when a counter went backwards."""
        if head.link == "down":
            self._down_reads += 1
            if self._down_reads >= self.limits.no_frames_reads:
                self._raise(now, NO_GOOD_FRAMES, "",
                            f"good frame count not rising for {self._down_reads} reads "
                            "(also when nobody sends)")
            return
        self._down_reads = 0
        if head.link == "up":
            self._clear(now, NO_GOOD_FRAMES, "")
        elif self._seen_good:
            self._event(now, COUNTER_RESET, "good frame count went backwards: the radio restarted")
        self._seen_good = True

    def _bad_frames(self, now: float, head: HeadRow) -> None:
        """A6 from the rise of crc_bad_count since the previous read."""
        prev, self._prev_bad = self._prev_bad, head.crc_bad
        if prev is None or head.crc_bad < prev:
            return    # first read, or a restart: no rise to judge
        rise = head.crc_bad - prev
        if rise > self.limits.bad_frames_per_read:
            self._bad_ok_reads = 0
            self._raise(now, BAD_FRAME_RATE, "", f"{rise} bad frames in one read")
            return
        self._bad_ok_reads += 1
        if self._bad_ok_reads >= self.limits.bad_clear_reads:
            self._clear(now, BAD_FRAME_RATE, "")

    def _snapshot(self, now: float, snap: Snapshot) -> None:
        """Name the node, follow the sequence number (A2) and judge each neighbour (A5)."""
        self._rename(f"node {snap.node}")
        if snap.seq != self._snap_seq:
            self._snap_seq, self._snap_changed = snap.seq, now
            self._clear(now, SNAPSHOT_STOPPED, "")
        for n in snap.neighbours:
            gap = snap.superframe - n.heard_sf
            subject = f"node {n.node}"
            if gap > self.limits.neighbour_silent_sf:
                self._raise(now, NEIGHBOUR_SILENT, subject, f"{subject} not heard for {gap} superframes")
            else:
                self._clear(now, NEIGHBOUR_SILENT, subject)

    # -- records ---------------------------------------------------------

    def _rename(self, node: str) -> None:
        """The snapshot names the node: active alarms move to the new label, history keeps the old one."""
        if node == self.node:
            return
        self.node = node
        self._active = {k: replace(a, node=node) for k, a in self._active.items()}

    def _raise(self, now: float, code: str, subject: str, text: str) -> None:
        """Raise an alarm once; a raised alarm keeps its first time and text."""
        key = (code, subject)
        if key in self._active:
            return
        rec = AlarmRecord(now, self.node, NAMES[code][1], code, subject, RAISED, text)
        self._active[key] = rec
        self._history.append(rec)

    def _clear(self, now: float, code: str, subject: str) -> None:
        """Clear an alarm if it is raised."""
        old = self._active.pop((code, subject), None)
        if old is not None:
            self._history.append(replace(old, time=now, state=CLEARED, text="cleared"))

    def _event(self, now: float, code: str, text: str) -> None:
        """An Info record with no clear."""
        self._history.append(AlarmRecord(now, self.node, NAMES[code][1], code, "", EVENT, text))
