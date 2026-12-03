"""Link status window: the RF head link, its frame counters and the neighbours, with the age of each value.

A thin view over Controller.status. It never touches the board. Values that
were not just read are shown as STALE, in grey, never as live.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .controller import Busy, Controller, StatusNotConfigured

PAD = 8
REFRESH_MS = 500
LIVE_COLOUR = "#1b5e20"
DOWN_COLOUR = "#b71c1c"
STALE_COLOUR = "#757575"
SEVERITY_COLOURS = {"Critical": "#880e4f", "Major": "#b71c1c", "Minor": "#e65100", "Info": "#455a64"}

HEAD_COLUMNS = (("head", "RF head", 80), ("link", "Link", 80),
                ("good", "Good frames", 110), ("bad", "Bad frames", 110),
                ("lock", "Lock (link_status)", 130), ("age", "Age", 80),
                ("state", "State", 80))

NEIGHBOUR_COLUMNS = (("air", "Address (16-bit)", 110), ("node", "Node id (32-bit)", 110),
                     ("snr", "SNR", 80), ("rssi", "RSSI", 80), ("per", "PER from", 80),
                     ("heard", "Last heard (sf)", 110), ("rx", "Frames rx", 80),
                     ("flags", "Valid bits", 80), ("age", "Age", 70), ("state", "State", 70))


ALARM_COLUMNS = (("severity", "Severity", 80), ("alarm", "Alarm", 240),
                 ("since", "Since", 90), ("text", "Detail", 460))

HISTORY_COLUMNS = (("time", "Time", 90), ("node", "Node", 100), ("severity", "Severity", 80),
                   ("state", "State", 70), ("alarm", "Alarm", 240), ("text", "Detail", 340))


def elapsed_text(seconds: float) -> str:
    """Seconds from the start of monitoring as +H:MM:SS."""
    s = max(0, int(seconds))
    return f"+{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def alarm_values(alarm, origin: float) -> tuple:
    """Table cells for one active alarm."""
    return (alarm.severity.label, alarm.name + (f" ({alarm.subject})" if alarm.subject else ""),
            elapsed_text(alarm.time - origin), alarm.text)


def history_values(rec, origin: float) -> tuple:
    """Table cells for one history record."""
    return (elapsed_text(rec.time - origin), rec.node, rec.severity.label, rec.state,
            rec.name + (f" ({rec.subject})" if rec.subject else ""), rec.text)


def age_text(age_s: float) -> str:
    """Age of a value as shown, one decimal."""
    return f"{age_s:.1f} s"


def head_values(row) -> tuple:
    """Table cells for one RF head row."""
    return (f"head {row.head}", row.link, str(row.crc_ok), str(row.crc_bad),
            str(row.lock), age_text(row.age_s), "STALE" if row.stale else "live")


def neighbour_values(row) -> tuple:
    """Table cells for one neighbour row. The node id is shown as hex as well as decimal."""
    return (f"0x{row.air:04X}", f"{row.node} (0x{row.node:08X})", row.snr, row.rssi, row.per_from,
            str(row.heard_sf), str(row.rx), f"0x{row.flags:04X}", age_text(row.age_s),
            "STALE" if row.stale else "live")


class StatusWindow(tk.Toplevel):
    """Start or stop reading the board and show what it said."""

    def __init__(self, master, controller: Controller) -> None:
        super().__init__(master)
        self.title("Link status")
        self.ctl = controller
        self.note = tk.StringVar()
        self.node_text = tk.StringVar()
        self.neighbour_note = tk.StringVar()
        self.history_note = tk.StringVar()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()

    def _build(self) -> None:
        """Lay out the buttons, the two tables and the error line."""
        self.columnconfigure(0, weight=1)
        bar = ttk.Frame(self, padding=PAD)
        bar.grid(row=0, column=0, sticky="ew")
        self.start_button = ttk.Button(bar, text="Start", command=self.start)
        self.start_button.grid(row=0, column=0)
        self.stop_button = ttk.Button(bar, text="Stop", command=self.ctl.stop_status)
        self.stop_button.grid(row=0, column=1, padx=PAD)
        ttk.Label(bar, textvariable=self.note).grid(row=0, column=2, sticky="w")
        self.heads = self._table("RF heads", 1, HEAD_COLUMNS, 2)
        box = ttk.LabelFrame(self, text="Neighbours", padding=PAD)
        box.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(0, PAD))
        ttk.Label(box, textvariable=self.node_text).grid(row=0, column=0, sticky="w")
        self.neighbours = self._table_in(box, 1, NEIGHBOUR_COLUMNS, 4)
        ttk.Label(box, textvariable=self.neighbour_note).grid(row=2, column=0, sticky="w")
        self.active = self._alarm_table("Active alarms (per node)", 3, ALARM_COLUMNS, 4, tree=True)
        self.history = self._alarm_table("Alarm history", 4, HISTORY_COLUMNS, 8)
        ttk.Label(self, textvariable=self.history_note).grid(row=5, column=0, sticky="w", padx=PAD, pady=(0, PAD))

    def _table(self, title: str, row: int, columns, height: int) -> ttk.Treeview:
        box = ttk.LabelFrame(self, text=title, padding=PAD)
        box.grid(row=row, column=0, sticky="nsew", padx=PAD, pady=(0, PAD))
        return self._table_in(box, 0, columns, height)

    def _alarm_table(self, title: str, row: int, columns, height: int, tree: bool = False) -> ttk.Treeview:
        """An alarm table in its own frame. With tree=True the first column holds the node groups."""
        box = ttk.LabelFrame(self, text=title, padding=PAD)
        box.grid(row=row, column=0, sticky="nsew", padx=PAD, pady=(0, PAD))
        table = ttk.Treeview(box, columns=[c[0] for c in columns], show="tree headings" if tree else "headings",
                             height=height, selectmode="none")
        if tree:
            table.heading("#0", text="Node")
            table.column("#0", width=120, anchor="w")
        for key, heading, width in columns:
            table.heading(key, text=heading)
            table.column(key, width=width, anchor="w")
        for name, colour in SEVERITY_COLOURS.items():
            table.tag_configure(name, foreground=colour)
        table.grid(row=0, column=0, sticky="nsew")
        return table

    def _table_in(self, box, row: int, columns, height: int) -> ttk.Treeview:
        """A table inside a frame, at a grid row."""
        tree = ttk.Treeview(box, columns=[c[0] for c in columns], show="headings",
                            height=height, selectmode="none")
        for key, heading, width in columns:
            tree.heading(key, text=heading)
            tree.column(key, width=width, anchor="w")
        tree.tag_configure("live", foreground=LIVE_COLOUR)
        tree.tag_configure("down", foreground=DOWN_COLOUR)
        tree.tag_configure("stale", foreground=STALE_COLOUR)
        tree.grid(row=row, column=0, sticky="nsew")
        return tree

    def start(self) -> None:
        """Begin reading. One task runs at a time."""
        try:
            self.ctl.start_status()
        except Busy:
            self.note.set("Another task is running")
        except StatusNotConfigured as exc:
            self.note.set(str(exc))
        self.refresh()

    def close(self) -> None:
        self.ctl.stop_status()
        self.destroy()

    def refresh(self) -> None:
        """Redraw from the controller's model. Runs on the GUI thread."""
        if not self.winfo_exists():
            return
        ctl = self.ctl
        now = ctl.clock()
        ctl.alarms.tick(now)
        view = ctl.status.view(now)
        self._fill(self.heads, [(head_values(r), r.stale, r.link == "down")
                                for r in view.heads])
        self._fill(self.neighbours, [(neighbour_values(r), r.stale, False) for r in view.neighbours])
        self._fill_alarms(ctl.alarms)
        self.node_text.set(view.node_text)
        self.neighbour_note.set(view.neighbour_note)
        if view.error:
            self.note.set(view.error)
        elif ctl.loaded and not ctl.status_configured:
            self.note.set("The config has no status section")
        else:
            self.note.set("Reading" if ctl.status_running else "Stopped")
        ready = ctl.status_configured and not ctl.running
        self.start_button.state(["!disabled" if ready else "disabled"])
        self.stop_button.state(["!disabled" if ctl.status_running else "disabled"])
        self.after(REFRESH_MS, self.refresh)

    def _fill_alarms(self, engine) -> None:
        """Redraw the active alarms grouped per node, and the history, newest first."""
        origin = engine.origin or 0.0
        self.active.delete(*self.active.get_children())
        for node, alarms in engine.grouped().items():
            parent = self.active.insert("", "end", text=node, open=True)
            for a in alarms:
                self.active.insert(parent, "end", values=alarm_values(a, origin), tags=(a.severity.label,))
        self.history.delete(*self.history.get_children())
        for rec in reversed(engine.history()):
            self.history.insert("", "end", values=history_values(rec, origin), tags=(rec.severity.label,))
        self.history_note.set(f"History keeps the last {engine.limits.history_size} records "
                              "(size is a placeholder); the oldest is dropped first.")

    @staticmethod
    def _fill(tree: ttk.Treeview, rows: list) -> None:
        tree.delete(*tree.get_children())
        for values, stale, down in rows:
            tree.insert("", "end", values=values,
                        tags=("stale" if stale else "down" if down else "live",))
