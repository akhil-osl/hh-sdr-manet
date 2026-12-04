"""Unit tests for atp_metrics.py on the tiny recorded fixture in fixtures/metrics-run.

Fixture (epoch seconds): ping replies 1..3 at 1000.0 to 1000.4, seq 4 and 5
lost, replies 6 and 7 at 1002.0 and 1002.2; harness cut at 1000.5; route
snapshots at 1000, 1005, 1010 s with one added route at 1010; three data
terminal messages (5 ms, lost, 10 ms); slots.log with three own-slot PDUs
in bin 0 and bin 1.
"""

import contextlib
import csv
import io
import os
import shutil
import tempfile
import unittest

import atp_metrics as am

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "metrics-run")


def rows_of(path):
    """Reads the table of a metrics.csv, skipping the '#' header lines."""
    with open(path, newline="") as f:
        return list(csv.DictReader(line for line in f if not line.startswith("#")))


class MetricsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def run_dir(self, names):
        """Copies the named fixture files into a fresh run folder."""
        d = os.path.join(self.tmp, "run%d" % len(os.listdir(self.tmp)))
        os.mkdir(d)
        for n in names:
            shutil.copy(os.path.join(FIX, n), d)
        return d

    def test_ping_gap_loss_and_repair_time(self):
        res = am.analyse_ping(am.parse_ping(os.path.join(FIX, "ping.txt")), 1000.5)
        self.assertEqual((res["sent"], res["delivered"]), (7, 5))
        self.assertEqual(res["losses"], [(1002.0, 2)])
        self.assertAlmostEqual(res["repair"][1], 1.5)

    def test_ping_without_cut_has_no_repair(self):
        res = am.analyse_ping(am.parse_ping(os.path.join(FIX, "ping.txt")), None)
        self.assertIsNone(res["repair"])

    def test_cut_time_from_repair_log_and_timeline(self):
        self.assertEqual(am.parse_cut(os.path.join(FIX, "repair-cut.log")), 1000.5)
        p = os.path.join(self.tmp, "timeline.txt")
        with open(p, "w") as f:
            f.write("5.5 bridge up\n7.25 cut link 1-2\n")
        self.assertEqual(am.parse_cut(p), 7.25)

    def test_route_snapshot_changes(self):
        self.assertEqual(am.parse_route_snapshots([os.path.join(FIX, "04-routes.log")]), [(1010.0, 1)])

    def test_route_monitor_lines(self):
        p = os.path.join(self.tmp, "routes-n1.log")
        with open(p, "w") as f:
            f.write("[2026-11-19T10:30:11.500000] 10.0.0.2 via 10.0.0.2 dev tap0\n"
                    "[2026-11-19T10:30:12.500000]Deleted 10.0.0.2 via 10.0.0.2 dev tap0\nnoise\n")
        t = am.parse_route_monitor([p])
        self.assertEqual(len(t), 2)
        self.assertAlmostEqual(t[1] - t[0], 1.0)

    def test_dataterm_pairs_and_loss(self):
        msgs = am.parse_dataterm(os.path.join(FIX, "run.log"))
        self.assertEqual(sorted(msgs, key=lambda m: m[0]),
                         [(1000.1, 1000.105), (1001.1, None), (1001.2, 1001.21)])

    def test_dataterm_without_ts_is_reported(self):
        p = os.path.join(self.tmp, "run.log")
        with open(p, "w") as f:
            f.write("lvl=debug comp=dataterm event=tx to=2 mid=1\n")
        with self.assertRaises(am.MetricsError):
            am.parse_dataterm(p)

    def test_slots_anchor_and_routing_flag(self):
        s = am.parse_slots(os.path.join(FIX, "slots.log"))
        self.assertEqual(s, [(1000.1, False), (1000.2, True), (1001.1, False)])

    def test_full_run_rows_and_totals(self):
        d = self.run_dir(["ping.txt", "repair-cut.log", "04-routes.log", "run.log", "slots.log"])
        data = am.collect(d, {})
        start, rows = am.build_rows(data, 1.0)
        self.assertEqual(start, 1000.0)
        self.assertEqual(data["totals"], {"route_changes": 1, "sent": 3, "delivered": 2, "lost": 1,
                                          "repair_time_s": data["totals"]["repair_time_s"]})
        self.assertAlmostEqual(data["totals"]["repair_time_s"], 1.5)
        self.assertEqual([r["time_s"] for r in rows], [float(i) for i in range(0, 11)])
        self.assertEqual(rows[0]["one_way_delay_ms"], 5.0)
        self.assertEqual(rows[0]["round_trip_delay_ms"], 25.0)
        self.assertEqual(rows[1]["one_way_delay_ms"], 10.0)
        self.assertEqual(rows[1]["loss_packets"], 1)
        self.assertEqual(rows[2]["repair_events"], 1)
        self.assertEqual(rows[2]["repair_time_s"], 1.5)
        self.assertEqual(rows[0]["routing_load_pct_of_own_slots"], 50.0)
        self.assertEqual(rows[1]["routing_load_pct_of_own_slots"], 0.0)
        self.assertEqual(rows[10]["route_changes"], 1)
        self.assertNotIn("voice_latency_per_hop_ms", rows[0])

    def test_ping_only_leaves_other_columns_empty_with_reason(self):
        d = self.run_dir(["ping.txt"])
        data = am.collect(d, {})
        start, rows = am.build_rows(data, 1.0)
        self.assertEqual(data["totals"], {"sent": 7, "delivered": 5, "lost": 2})
        for name in ("route_changes", "one_way_delay_ms", "repair_events", "repair_time_s",
                     "routing_load_pct_of_own_slots", "voice_latency_per_hop_ms"):
            self.assertTrue(data["col"][name].startswith("EMPTY: "), name)
            self.assertNotIn(name, rows[0])

    def test_round_trip_mean_per_bin_and_empty_bin(self):
        d = self.run_dir(["ping.txt"])
        data = am.collect(d, {})
        _, rows = am.build_rows(data, 1.0)
        self.assertEqual(rows[0]["round_trip_delay_ms"], 25.0)     # (10 + 20 + 45) / 3
        self.assertNotIn("round_trip_delay_ms", rows[1])           # no reply in bin 1
        self.assertEqual(rows[2]["round_trip_delay_ms"], 27.0)     # (24 + 30) / 2
        self.assertIn("round trip, not one way", data["col"]["round_trip_delay_ms"][0])
        self.assertIn("ping_epoch", data["col"]["round_trip_delay_ms"][1])

    def test_round_trip_empty_without_ping_log(self):
        d = self.run_dir(["run.log"])
        data = am.collect(d, {})
        _, rows = am.build_rows(data, 1.0)
        self.assertEqual(data["col"]["round_trip_delay_ms"], "EMPTY: no ping log in the run folder")
        self.assertTrue(all("round_trip_delay_ms" not in r for r in rows))

    def test_round_trip_empty_when_ping_has_no_time_values(self):
        d = self.run_dir([])
        with open(os.path.join(d, "ping.txt"), "w") as f:
            f.write("[1000.0] 64 bytes from 10.0.0.3: icmp_seq=1 ttl=63\n")
        data = am.collect(d, {})
        self.assertEqual(data["col"]["round_trip_delay_ms"], "EMPTY: the ping log has no time= values")

    def test_one_way_delay_not_filled_from_ping(self):
        d = self.run_dir(["ping.txt"])
        data = am.collect(d, {})
        _, rows = am.build_rows(data, 1.0)
        self.assertTrue(data["col"]["one_way_delay_ms"].startswith("EMPTY: "))
        self.assertTrue(all("one_way_delay_ms" not in r for r in rows))

    def test_several_ping_logs_need_a_choice(self):
        d = self.run_dir(["ping.txt"])
        shutil.copy(os.path.join(FIX, "ping.txt"), os.path.join(d, "ping2.txt"))
        with self.assertRaises(am.MetricsError):
            am.collect(d, {})
        am.collect(d, {"ping": os.path.join(d, "ping.txt")})

    def test_cli_writes_csv_with_clock_header_and_plot(self):
        try:
            import matplotlib  # noqa: F401
        except ImportError:
            self.skipTest("matplotlib not installed")
        d = self.run_dir(["ping.txt", "repair-cut.log", "04-routes.log", "run.log", "slots.log"])
        out = os.path.join(self.tmp, "out")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(am.main([d, "--hops", "3", "--out", out]), 0)
        with open(os.path.join(out, "metrics.csv")) as f:
            text = f.read()
        self.assertIn("# voice_latency_per_hop_ms: EMPTY:", text)
        self.assertIn("clock dataterm_ts", text)
        self.assertIn("from harness cut time, not a MAC event", text)
        self.assertEqual(len(rows_of(os.path.join(out, "metrics.csv"))), 11)
        self.assertTrue(os.path.getsize(os.path.join(out, "metrics-3hops.png")) > 0)


if __name__ == "__main__":
    unittest.main()
