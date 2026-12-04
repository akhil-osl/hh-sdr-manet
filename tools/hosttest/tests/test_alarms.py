import gc
import tracemalloc
import unittest

from hosttest.alarms import (AlarmEngine, AlarmLimits, CLEARED, EVENT, RAISED, Severity,
                             BAD_FRAME_RATE, COUNTER_RESET, NEIGHBOUR_SILENT, NO_GOOD_FRAMES,
                             RADIO_NOT_OPERATIONAL, SNAPSHOT_STOPPED, SOURCE_LOST)
from fake_board import FakeSsh
from hosttest.board_ssh import SshStatusSource
from hosttest.config import StatusConfig
from hosttest.controller import Controller
from hosttest.status import HeadRow, Neighbour, Snapshot

LIMITS = AlarmLimits(source_timeout_s=10, snapshot_timeout_s=10, neighbour_silent_sf=5,
                     bad_frames_per_read=2, bad_clear_reads=2, no_frames_reads=2, history_size=6)


class FakeClock:
    """Seconds the test moves by hand. Nothing here sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


def head(link="up", bad=0):
    return HeadRow(0, link, 100, bad, 7, 0.0, False)


def snap(seq=1, superframe=100, node=7, heard=(100,)):
    neighbours = tuple(Neighbour(2 + i, 2 + i, h, 1, 0, 0, 0, 0, 0, 0) for i, h in enumerate(heard))
    return Snapshot(seq, superframe, node, node, 1, neighbours)


def codes(engine):
    return sorted(a.code for a in engine.active())


class Case(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.engine = AlarmEngine(LIMITS, node="board")
        self.engine.set_monitoring(self.clock(), True)

    def good(self, advance=2, **kw):
        """One good read after `advance` seconds."""
        self.engine.on_read(self.clock.advance(advance), "", kw.pop("head", head()),
                            kw.pop("snapshot", None), kw.pop("operational", None))


class SourceLostTest(Case):
    def test_a_failed_read_raises_and_a_good_read_clears(self):
        self.engine.on_read(self.clock.advance(2), "no reply within 4s", None, None, None)
        self.assertEqual(codes(self.engine), [SOURCE_LOST])
        self.assertEqual(self.engine.active()[0].severity, Severity.MAJOR)
        self.good()
        self.assertEqual(codes(self.engine), [])
        self.assertEqual([r.state for r in self.engine.history()], [RAISED, CLEARED])

    def test_no_read_at_all_raises_after_the_timeout_and_not_before(self):
        self.engine.tick(self.clock.advance(10))
        self.assertEqual(codes(self.engine), [])
        self.engine.tick(self.clock.advance(0.5))
        self.assertEqual(codes(self.engine), [SOURCE_LOST])
        self.good()
        self.assertEqual(codes(self.engine), [])

    def test_a_stopped_source_is_not_a_lost_source(self):
        self.engine.set_monitoring(self.clock(), False)
        self.engine.tick(self.clock.advance(1000))
        self.assertEqual(codes(self.engine), [])


class SnapshotStoppedTest(Case):
    def test_an_unchanged_seq_raises_and_a_new_seq_clears(self):
        self.good(snapshot=snap(seq=1))
        for _ in range(6):
            self.good(snapshot=snap(seq=1))
        self.assertEqual(codes(self.engine), [SNAPSHOT_STOPPED])
        self.good(snapshot=snap(seq=2))
        self.assertEqual(codes(self.engine), [])

    def test_a_lost_source_is_reported_instead_of_the_snapshot(self):
        self.good(snapshot=snap(seq=1))
        self.engine.on_read(self.clock.advance(2), "no reply", None, None, None)
        self.engine.tick(self.clock.advance(30))
        self.assertEqual(codes(self.engine), [SOURCE_LOST])


class NoGoodFramesTest(Case):
    def test_down_for_the_set_number_of_reads_raises_and_up_clears(self):
        self.good(head=head("unknown"))
        self.good(head=head("down"))
        self.assertEqual(codes(self.engine), [])
        self.good(head=head("down"))
        self.assertEqual(codes(self.engine), [NO_GOOD_FRAMES])
        self.assertEqual(self.engine.active()[0].severity, Severity.MINOR)
        self.good(head=head("up"))
        self.assertEqual(codes(self.engine), [])

    def test_an_up_read_resets_the_count(self):
        for link in ("unknown", "down", "up", "down"):
            self.good(head=head(link))
        self.assertEqual(codes(self.engine), [])


class CounterResetTest(Case):
    def test_a_backwards_counter_is_an_info_event_with_no_clear(self):
        self.good(head=head("unknown"))
        self.good(head=head("up"))
        self.good(head=head("unknown"))
        self.assertEqual(codes(self.engine), [])
        last = self.engine.history()[-1]
        self.assertEqual((last.code, last.state, last.severity), (COUNTER_RESET, EVENT, Severity.INFO))

    def test_the_first_read_is_not_a_reset(self):
        self.good(head=head("unknown"))
        self.assertEqual(self.engine.history(), [])


class NeighbourSilentTest(Case):
    def test_raise_and_clear_per_neighbour(self):
        self.good(snapshot=snap(seq=1, superframe=100, heard=(100, 100)))
        self.good(snapshot=snap(seq=2, superframe=106, heard=(100, 106)))
        alarms = self.engine.active()
        self.assertEqual([(a.code, a.subject) for a in alarms], [(NEIGHBOUR_SILENT, "node 2")])
        self.good(snapshot=snap(seq=3, superframe=107, heard=(107, 106)))
        self.assertEqual(codes(self.engine), [])

    def test_exactly_the_limit_is_not_silent(self):
        self.good(snapshot=snap(superframe=105, heard=(100,)))
        self.assertEqual(codes(self.engine), [])


class BadFrameRateTest(Case):
    def test_a_big_rise_raises_and_quiet_reads_clear(self):
        self.good(head=head(bad=0))
        self.good(head=head(bad=2))
        self.assertEqual(codes(self.engine), [])
        self.good(head=head(bad=5))
        self.assertEqual(codes(self.engine), [BAD_FRAME_RATE])
        self.good(head=head(bad=5))
        self.assertEqual(codes(self.engine), [BAD_FRAME_RATE])
        self.good(head=head(bad=5))
        self.assertEqual(codes(self.engine), [])

    def test_a_counter_restart_is_not_a_rise(self):
        self.good(head=head(bad=500))
        self.good(head=head(bad=1))
        self.assertEqual(codes(self.engine), [])


class RadioOperationalTest(Case):
    def test_zero_raises_one_clears_and_missing_changes_nothing(self):
        self.good(operational=1)
        self.assertEqual(codes(self.engine), [])
        self.good(operational=0)
        self.assertEqual(codes(self.engine), [RADIO_NOT_OPERATIONAL])
        self.assertEqual(self.engine.active()[0].severity, Severity.MAJOR)
        self.good(operational=None)
        self.assertEqual(codes(self.engine), [RADIO_NOT_OPERATIONAL])
        self.good(operational=1)
        self.assertEqual(codes(self.engine), [])


class RecordTest(Case):
    def test_a_raised_alarm_keeps_its_first_time_and_is_recorded_once(self):
        for _ in range(3):
            self.engine.on_read(self.clock.advance(2), "down", None, None, None)
        self.assertEqual(len(self.engine.history()), 1)
        self.assertEqual(self.engine.active()[0].time, 2)

    def test_grouping_per_node_after_the_snapshot_names_the_node(self):
        self.engine.on_read(self.clock.advance(2), "no reply", None, None, None)
        self.assertEqual(list(self.engine.grouped()), ["board"])
        self.good(snapshot=snap(node=7), operational=0)
        self.assertEqual(self.engine.grouped().keys(), {"node 7"})
        self.assertEqual([a.code for a in self.engine.grouped()["node 7"]], [RADIO_NOT_OPERATIONAL])
        self.assertEqual(set(self.engine.history_by_node()), {"board", "node 7"})

    def test_active_alarms_are_most_severe_first(self):
        self.good(head=head(bad=0), operational=1)
        self.good(head=head(bad=9), operational=0)
        self.assertEqual([a.severity for a in self.engine.active()], [Severity.MAJOR, Severity.MINOR])

    def test_history_drops_the_oldest_at_the_limit(self):
        for i in range(10):
            self.engine.on_read(self.clock.advance(1), "x", None, None, None)
            self.good(advance=1)
        history = self.engine.history()
        self.assertEqual(len(history), LIMITS.history_size)
        self.assertEqual(history[-1].time, 20)
        self.assertEqual(history[0].time, 15)

    def test_time_is_the_injected_clock(self):
        self.clock.now = 5000.0
        self.engine.on_read(self.clock(), "x", None, None, None)
        self.assertEqual(self.engine.history()[0].time, 5000.0)


class ControllerFeedTest(unittest.TestCase):
    """Reads from the fake ssh board go through the controller into the alarms."""

    def setUp(self):
        self.clock = FakeClock()
        self.ctl = Controller(clock=self.clock)
        self.ctl.alarms.reset("fake")
        self.ctl.alarms.set_monitoring(self.clock(), True)
        self.ssh = FakeSsh()
        self.source = SshStatusSource(StatusConfig("root@192.0.2.10", "/opt/x", "/tmp/r.sock", 2.0), self.ssh)

    def read(self):
        ok, found, reason = self.source.read()
        self.ctl._apply_status(self.clock.advance(2), ok, found, reason)

    def test_radio_not_operational_raises_and_clears_from_the_status_reply(self):
        self.ssh.operational = 0
        self.read()
        self.assertEqual(codes(self.ctl.alarms), [RADIO_NOT_OPERATIONAL])
        self.ssh.operational = 1
        self.read()
        self.assertEqual(codes(self.ctl.alarms), [])

    def test_a_board_that_rejects_status_raises_nothing(self):
        for _ in range(3):
            self.read()
        self.assertEqual(codes(self.ctl.alarms), [])

    def test_a_failed_ssh_raises_source_lost_and_the_next_good_read_clears_it(self):
        self.ssh.fail = "Connection refused"
        self.read()
        self.assertEqual(codes(self.ctl.alarms), [SOURCE_LOST])
        self.ssh.fail = ""
        self.read()
        self.assertEqual(codes(self.ctl.alarms), [])

    def test_frames_that_stop_raise_no_good_frames(self):
        self.read()
        self.ssh.frames_flow = False
        for _ in range(4):
            self.read()
        self.assertEqual(codes(self.ctl.alarms), [NO_GOOD_FRAMES])


class UnattendedRunTest(unittest.TestCase):
    """72 hours of reads on the fake clock, with faults injected and cleared."""

    READ_S = 2.0
    HOURS = 72

    def test_history_stays_within_its_limit_and_nothing_leaks(self):
        limits = AlarmLimits(history_size=200)
        clock = FakeClock()
        engine = AlarmEngine(limits, node="board")
        engine.set_monitoring(clock(), True)
        reads = int(self.HOURS * 3600 / self.READ_S)
        ok, bad, sf, seq = 100, 0, 1000, 1
        sizes, seen = {}, set()
        tracemalloc.start()
        for i in range(reads):
            minute = int(clock() // 60)
            phase = minute % 60                      # a fault pattern that repeats every hour
            if phase == 5:                           # radio output drops for a minute: link down
                pass
            else:
                ok += 10
            if phase == 15:
                bad += 50                            # bursts of bad frames
            sf += 1
            seq += 0 if phase == 25 else 1           # snapshot writer stops for a minute
            heard = 0 if phase == 35 else sf         # neighbour silent for a minute
            operational = 0 if phase == 45 else 1
            if phase == 55:                          # no reply for a minute
                engine.on_read(clock.advance(self.READ_S), "no reply", None, None, None)
            else:
                link = "unknown" if i == 0 else ("up" if phase != 5 else "down")
                engine.on_read(clock.advance(self.READ_S), "", HeadRow(0, link, ok, bad, 7, 0, False),
                               snap(seq, sf, 7, (heard,)), operational)
            engine.tick(clock())
            self.assertLessEqual(len(engine.history()), limits.history_size)
            self.assertLessEqual(len(engine.active()), 7)
            seen |= {a.code for a in engine.active()}
            if i in (reads // 3, reads - 1):
                gc.collect()
                sizes[i] = tracemalloc.get_traced_memory()[0]
        tracemalloc.stop()
        self.assertEqual(clock(), self.HOURS * 3600)
        self.assertEqual(seen, {SOURCE_LOST, SNAPSHOT_STOPPED, NO_GOOD_FRAMES, NEIGHBOUR_SILENT,
                                BAD_FRAME_RATE, RADIO_NOT_OPERATIONAL})
        self.assertEqual(len(engine.history()), limits.history_size)
        for _ in range(10):                          # quiet reads: everything clears
            sf += 1
            seq += 1
            ok += 10
            engine.on_read(clock.advance(self.READ_S), "", HeadRow(0, "up", ok, bad, 7, 0, False),
                           snap(seq, sf, 7, (sf,)), 1)
        self.assertEqual(engine.active(), [])
        growth = sizes[reads - 1] - sizes[reads // 3]
        self.assertLess(growth, 64 * 1024, f"memory grew by {growth} bytes between hour 24 and hour 72")


if __name__ == "__main__":
    unittest.main()
