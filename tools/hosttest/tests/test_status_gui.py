import time
import tkinter as tk
import unittest

from hosttest.controller import Controller
from hosttest.gui import App
from hosttest.status import HeadRow, NeighbourRow, parse_snapshot
from hosttest.alarms import AlarmRecord, RAISED, Severity
from hosttest.status_gui import (StatusWindow, alarm_values, elapsed_text, head_values, history_values,
                                 neighbour_values)


def display_available() -> bool:
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    root.destroy()
    return True


class ValuesTest(unittest.TestCase):
    def test_head_cells(self):
        self.assertEqual(head_values(HeadRow(0, "down", 130, 40, 7, 2.04, False)),
                         ("head 0", "down", "130", "40", "7", "2.0 s", "live"))
        self.assertEqual(head_values(HeadRow(0, "up", 1, 0, 7, 9.0, True))[6], "STALE")

    def test_neighbour_cells(self):
        row = NeighbourRow(2, 2, "48 qdB", "--", "--", 9, 4, 2, 1.04, False)
        self.assertEqual(neighbour_values(row),
                         ("0x0002", "2 (0x00000002)", "48 qdB", "--", "--", "9", "4", "0x0002", "1.0 s", "live"))
        self.assertEqual(neighbour_values(NeighbourRow(2, 2, "--", "--", "--", 9, 4, 0, 9.0, True))[9], "STALE")


class AlarmValuesTest(unittest.TestCase):
    def test_elapsed_time_from_the_start(self):
        self.assertEqual(elapsed_text(3725.9), "+1:02:05")
        self.assertEqual(elapsed_text(-3), "+0:00:00")

    def test_alarm_and_history_cells(self):
        rec = AlarmRecord(130.0, "node 7", Severity.MINOR, "A5", "node 2", RAISED, "not heard")
        self.assertEqual(alarm_values(rec, 100.0), ("Minor", "Neighbour not heard (node 2)", "+0:00:30", "not heard"))
        self.assertEqual(history_values(rec, 100.0),
                         ("+0:00:30", "node 7", "Minor", "raised", "Neighbour not heard (node 2)", "not heard"))


@unittest.skipUnless(display_available(), "no display for Tk")
class StatusWindowTest(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.ctl = Controller()
        self.win = StatusWindow(self.root, self.ctl)

    def rows(self, tree):
        return [(tree.item(i, "values"), tree.item(i, "tags")[0])
                for i in tree.get_children()]

    def counters(self, ok):
        return {"crc_ok_count": ok, "crc_bad_count": 0, "link_status": 7}

    def test_a_down_link_is_marked_down(self):
        now = time.monotonic()
        self.ctl.status.set_reading(now, self.counters(5))
        self.ctl.status.set_reading(now, self.counters(5))
        self.win.refresh()
        cells = self.rows(self.win.heads)
        self.assertEqual([(v[0], v[1], t) for v, t in cells], [("head 0", "down", "down")])

    def test_a_failed_read_greys_the_row_and_shows_the_reason(self):
        now = time.monotonic()
        self.ctl.status.set_reading(now, self.counters(5))
        self.ctl.status.set_reading(now, None, "no reply within 4s")
        self.win.refresh()
        self.assertEqual([t for _, t in self.rows(self.win.heads)], ["stale"])
        self.assertIn("no reply", self.win.note.get())

    def test_table_is_redrawn_not_appended(self):
        self.ctl.status.set_reading(time.monotonic(), self.counters(5))
        self.win.refresh()
        self.win.refresh()
        self.assertEqual(len(self.rows(self.win.heads)), 1)

    def test_start_is_disabled_until_a_config_with_status_is_loaded(self):
        self.win.refresh()
        self.assertTrue(self.win.start_button.instate(["disabled"]))
        self.assertTrue(self.win.stop_button.instate(["disabled"]))

    def test_app_menu_opens_one_window(self):
        app = App(self.root, Controller())
        first = app.open_status()
        self.assertIs(app.open_status(), first)
        app.ctl.shutdown()


    def test_alarms_are_shown_per_node_with_the_history_below(self):
        eng = self.ctl.alarms
        eng.reset("board")
        eng.set_monitoring(0.0, True)
        eng.on_read(1.0, "no reply", None, None, None)
        self.win.refresh()
        groups = self.win.active.get_children()
        self.assertEqual([self.win.active.item(g, "text") for g in groups], ["board"])
        child = self.win.active.get_children(groups[0])[0]
        self.assertEqual(self.win.active.item(child, "values")[:2], ("Major", "Status source lost"))
        self.assertEqual([self.win.history.item(i, "values")[3] for i in self.win.history.get_children()], ["raised"])
        self.assertIn("placeholder", self.win.history_note.get())


if __name__ == "__main__":
    unittest.main()

    def test_neighbours_are_listed_with_the_node_line(self):
        snap = parse_snapshot("seq=1 superframe=9 node=7 air=7 net=1\n"
                              "neighbour air=2 node=2 heard_sf=9 rx=4 flags=0x0002 rssi_qdb=0 snr_qdb=48 "
                              "per_from=0 per_to=0 crc_fail=0\n")
        self.ctl.status.set_reading(time.monotonic(), self.counters(5), snapshot=snap)
        self.win.refresh()
        rows = self.rows(self.win.neighbours)
        self.assertEqual([(v[0], v[2], v[3], t) for v, t in rows], [("0x0002", "48 qdB", "--", "live")])
        self.assertEqual(self.win.node_text.get(), "node 7 (air 0x0007), net 1")
