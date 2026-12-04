import json
import os
import tempfile
import time
import unittest

from fake_board import FakeSsh, config_doc
from hosttest.board_ssh import SshStatusSource
from hosttest.controller import Busy, Controller, StatusNotConfigured
from hosttest.status import SnapshotError, StatusModel, parse_snapshot


def counters(ok, bad=0, lock=7):
    return {"crc_ok_count": ok, "crc_bad_count": bad, "link_status": lock}

HEADER = "seq=%d superframe=%d node=7 air=7 net=1\n"
NEIGHBOUR = ("neighbour air=2 node=2 heard_sf=9 rx=4 flags=0x%04x rssi_qdb=-120 snr_qdb=48 "
             "per_from=250 per_to=0 crc_fail=0\n")


def snap_text(seq=1, flags=0, neighbours=1):
    return HEADER % (seq, seq + 8) + NEIGHBOUR % flags * neighbours


class SnapshotTest(unittest.TestCase):
    def test_parse_header_and_neighbour(self):
        snap = parse_snapshot(snap_text(seq=3, flags=0x2))
        self.assertEqual((snap.seq, snap.node, snap.air, snap.net), (3, 7, 7, 1))
        n = snap.neighbours[0]
        self.assertEqual((n.air, n.node, n.rx, n.flags, n.snr_qdb), (2, 2, 4, 2, 48))

    def test_no_neighbours_is_a_valid_snapshot(self):
        self.assertEqual(parse_snapshot(snap_text(neighbours=0)).neighbours, ())

    def test_bad_text_is_refused(self):
        for text in ("", NEIGHBOUR % 0, "seq=1 node=7\n", HEADER % (1, 2) + "neighbour air=2\n",
                     "seq=x superframe=1 node=7 air=7 net=1\n"):
            with self.assertRaises(SnapshotError, msg=text):
                parse_snapshot(text)

    def view(self, flags, now=2.0):
        m = StatusModel()
        m.set_reading(1.0, counters(1), snapshot=parse_snapshot(snap_text(flags=flags)))
        return m.view(now)

    def test_a_value_is_shown_only_when_its_valid_bit_is_set(self):
        row = self.view(0).neighbours[0]
        self.assertEqual((row.snr, row.rssi, row.per_from), ("--", "--", "--"))
        row = self.view(0x2 | 0x4).neighbours[0]
        self.assertEqual((row.snr, row.rssi, row.per_from), ("48 qdB", "--", "2.50 %"))
        self.assertEqual(self.view(0x1).neighbours[0].rssi, "-120 qdB")

    def test_the_view_names_the_node(self):
        self.assertEqual(self.view(0).node_text, "node 7 (air 0x0007), net 1")

    def test_a_frozen_sequence_makes_neighbours_stale_while_heads_stay_live(self):
        m = StatusModel(stale_after_s=5.0)
        for at in (1.0, 3.0, 5.0, 7.0):
            m.set_reading(at, counters(at * 10), snapshot=parse_snapshot(snap_text(seq=1)))
        v = m.view(7.0)
        self.assertFalse(v.heads[0].stale)
        self.assertTrue(v.neighbours[0].stale)
        m.set_reading(8.0, counters(90), snapshot=parse_snapshot(snap_text(seq=2)))
        self.assertFalse(m.view(8.0).neighbours[0].stale)

    def test_a_failed_read_makes_neighbours_stale_too(self):
        m = StatusModel()
        m.set_reading(1.0, counters(1), snapshot=parse_snapshot(snap_text()))
        m.set_reading(2.0, None, "no reply")
        self.assertTrue(m.view(2.0).neighbours[0].stale)

    def test_the_note_says_why_there_are_no_neighbours(self):
        m = StatusModel()
        m.set_reading(1.0, counters(1))
        self.assertIn("Not configured", m.view(1.0).neighbour_note)
        m = StatusModel(snapshot_expected=True)
        m.set_reading(1.0, counters(1))
        self.assertIn("hh-node", m.view(1.0).neighbour_note)
        m.set_reading(2.0, counters(2), snapshot=parse_snapshot(snap_text(neighbours=0)))
        self.assertEqual(m.view(2.0).neighbour_note, "No neighbour heard yet.")


class ModelTest(unittest.TestCase):
    def view(self, m, now):
        return m.view(now).heads[0]

    def test_first_read_has_no_verdict(self):
        m = StatusModel()
        m.set_reading(1.0, counters(100))
        self.assertEqual(self.view(m, 1.0).link, "unknown")

    def test_rising_good_frames_mean_up_and_a_flat_count_means_down(self):
        m = StatusModel()
        m.set_reading(1.0, counters(100))
        m.set_reading(2.0, counters(130))
        self.assertEqual(self.view(m, 2.0).link, "up")
        m.set_reading(3.0, counters(130, bad=40))
        row = self.view(m, 3.0)
        self.assertEqual((row.link, row.crc_ok, row.crc_bad), ("down", 130, 40))

    def test_link_status_7_does_not_make_a_flat_count_up(self):
        m = StatusModel()
        m.set_reading(1.0, counters(5, lock=7))
        m.set_reading(2.0, counters(5, lock=7))
        self.assertEqual(self.view(m, 2.0).link, "down")

    def test_a_counter_that_goes_backwards_is_unknown_not_down(self):
        m = StatusModel()
        m.set_reading(1.0, counters(900))
        m.set_reading(2.0, counters(3))
        self.assertEqual(self.view(m, 2.0).link, "unknown")

    def test_a_fresh_good_read_is_live(self):
        m = StatusModel()
        m.set_reading(1.0, counters(1))
        row = self.view(m, 3.0)
        self.assertEqual((row.stale, row.age_s), (False, 2.0))

    def test_an_old_read_is_stale(self):
        m = StatusModel(stale_after_s=5.0)
        m.set_reading(1.0, counters(1))
        self.assertTrue(self.view(m, 6.5).stale)

    def test_a_failed_read_makes_the_value_stale_and_keeps_the_reason(self):
        m = StatusModel()
        m.set_reading(1.0, counters(1))
        m.set_reading(2.0, None, "no reply within 4s")
        view = m.view(2.1)
        self.assertTrue(view.heads[0].stale)
        self.assertEqual(view.error, "no reply within 4s")

    def test_a_good_read_after_a_failure_clears_the_error_and_compares_to_the_last_good(self):
        m = StatusModel()
        m.set_reading(1.0, counters(10))
        m.set_reading(2.0, None, "no reply")
        m.set_reading(3.0, counters(20))
        view = m.view(3.0)
        self.assertEqual((view.heads[0].link, view.heads[0].stale, view.error),
                         ("up", False, ""))

    def test_a_failure_before_any_read_shows_no_rows_but_the_reason(self):
        m = StatusModel()
        m.set_reading(1.0, None, "ssh failed")
        view = m.view(1.0)
        self.assertEqual((view.heads, view.error), ([], "ssh failed"))

    def test_a_reply_missing_a_counter_is_a_failure(self):
        m = StatusModel()
        m.set_reading(1.0, {"crc_ok_count": 1})
        self.assertIn("missing", m.view(1.0).error)
        self.assertEqual(m.view(1.0).heads, [])

    def test_clear_forgets_everything(self):
        m = StatusModel()
        m.set_reading(1.0, counters(1))
        m.clear()
        self.assertEqual(m.view(1.0).heads, [])


def wait_for(ctl, condition, timeout=5.0):
    """Apply worker events until condition() holds."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ctl.poll()
        if condition():
            return True
        time.sleep(0.01)
    return False


class ControllerStatusTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "c.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(config_doc(1, os.path.join(tmp.name, "r")), fh)
        self.fake = FakeSsh()
        self.ctl = Controller()
        self.addCleanup(self.ctl.shutdown)
        self.ctl.load(path)
        self.ctl.session.status_source = SshStatusSource(
            self.ctl.session.config.status, run=self.fake)

    def view(self):
        return self.ctl.status.view(time.monotonic())

    def start(self):
        self.ctl.start_status(period_s=0.02)
        self.assertTrue(wait_for(self.ctl, lambda: self.view().heads))

    def test_frames_flowing_shows_live_up(self):
        self.start()
        self.assertTrue(wait_for(self.ctl, lambda: self.view().heads[0].link == "up"))
        self.assertFalse(self.view().heads[0].stale)

    def test_frames_stopping_shows_down_within_a_few_reads(self):
        self.start()
        self.assertTrue(wait_for(self.ctl, lambda: self.view().heads[0].link == "up"))
        self.fake.frames_flow = False
        self.assertTrue(wait_for(self.ctl, lambda: self.view().heads[0].link == "down"))
        self.assertFalse(self.view().heads[0].stale)

    def test_an_unreachable_board_makes_the_row_stale(self):
        self.start()
        self.fake.fail = "Connection timed out"
        self.assertTrue(wait_for(self.ctl, lambda: self.view().heads[0].stale))
        self.assertIn("Connection timed out", self.view().error)
        self.fake.fail = ""
        self.assertTrue(wait_for(self.ctl, lambda: not self.view().heads[0].stale))

    def test_a_hung_ssh_makes_the_row_stale(self):
        self.start()
        self.fake.hang = True
        self.assertTrue(wait_for(self.ctl, lambda: self.view().heads[0].stale))

    def test_stop_ends_the_task_and_tests_can_run_again(self):
        self.start()
        with self.assertRaises(Busy):
            self.ctl.start_status()
        self.ctl.stop_status()
        self.assertTrue(wait_for(self.ctl, lambda: not self.ctl.running))
        self.assertFalse(self.ctl.status_running)

    def test_no_status_section_means_nothing_to_start(self):
        self.ctl.session.status_source = None
        self.assertFalse(self.ctl.status_configured)
        with self.assertRaises(StatusNotConfigured):
            self.ctl.start_status()
        self.assertFalse(self.ctl.running)


if __name__ == "__main__":
    unittest.main()


class SourceSnapshotTest(unittest.TestCase):
    def source(self, fake, snapshot_file="/tmp/hh-node.status"):
        from hosttest.config import StatusConfig
        return SshStatusSource(StatusConfig("root@192.0.2.10", "/opt/x", "/tmp/r.sock", 4.0,
                                            snapshot_file), run=fake)

    def test_the_remote_line_reads_the_file_only_when_configured(self):
        fake = FakeSsh()
        self.source(fake).read()
        self.assertIn("cat /tmp/hh-node.status", fake.calls[-1][-1])
        self.source(fake, "").read()
        self.assertNotIn("cat ", fake.calls[-1][-1])

    def test_a_snapshot_after_the_marker_is_parsed(self):
        fake = FakeSsh()
        fake.snapshot = snap_text(seq=5, flags=2)
        ok, found, reason = self.source(fake).read()
        self.assertTrue(ok, reason)
        self.assertEqual(found["crc_ok_count"], 10)
        self.assertEqual(found["snapshot"].seq, 5)

    def test_a_missing_file_is_not_a_failure(self):
        fake = FakeSsh()
        fake.snapshot = ""
        ok, found, _ = self.source(fake).read()
        self.assertTrue(ok)
        self.assertIsNone(found["snapshot"])

    def test_a_malformed_snapshot_fails_the_read_with_a_reason(self):
        fake = FakeSsh()
        fake.snapshot = "garbage\n"
        ok, _, reason = self.source(fake).read()
        self.assertFalse(ok)
        self.assertIn("snapshot", reason)

    def test_the_controller_shows_the_neighbours(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "c.json")
        doc = config_doc(1, os.path.join(tmp.name, "r"))
        doc["status"]["snapshot_file"] = "/tmp/hh-node.status"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        fake = FakeSsh()
        fake.snapshot = snap_text(seq=1, flags=2)
        ctl = Controller()
        self.addCleanup(ctl.shutdown)
        ctl.load(path)
        self.assertTrue(ctl.status.snapshot_expected)
        ctl.session.status_source = SshStatusSource(ctl.session.config.status, run=fake)
        ctl.start_status(period_s=0.02)
        self.assertTrue(wait_for(ctl, lambda: ctl.status.view(time.monotonic()).neighbours))
        self.assertEqual(ctl.status.view(time.monotonic()).neighbours[0].node, 2)
