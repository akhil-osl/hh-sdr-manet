#!/usr/bin/env python3
"""atp_metrics.py - merge the logs of one MANET test run onto one time base.

Reads the logs found in a run folder, converts every timestamp to epoch
seconds, subtracts the run start, and writes metrics.csv (one row per time
bin) and one plot for the hop count of the run.

Python 3 standard library plus matplotlib (plot only). Nothing is estimated:
a column whose source is not in the run folder stays empty, and the CSV
header says why.

usage: atp_metrics.py RUN_DIR --hops N [--out DIR] [--bin SECONDS]
                      [--ping FILE] [--cut FILE] [--dataterm FILE]
                      [--iperf FILE] [--slots FILE]
"""

import argparse
import csv
import glob
import json
import math
import os
import re
import sys
from datetime import datetime, timezone

COLUMNS = [
    "time_s", "route_changes", "one_way_delay_ms", "round_trip_delay_ms", "loss_packets", "repair_events",
    "routing_load_pct_of_own_slots", "voice_latency_per_hop_ms", "repair_time_s",
]
CUT_NOTE = "from harness cut time, not a MAC event"


class MetricsError(Exception):
    """A usage or input problem; the message is printed and nothing is written."""


# ---------------------------------------------------------------- parsers

def parse_ping(path):
    """Reads a `ping -D` log: replies {seq: epoch}, round trips {seq: ms} from time=, summary count if printed."""
    replies, rtts, sent = {}, {}, None
    with open(path, errors="replace") as f:
        for line in f:
            m = re.match(r"\[(\d+\.\d+)\] \d+ bytes from .*icmp_seq=(\d+)", line)
            if m:
                seq = int(m.group(2))
                replies.setdefault(seq, float(m.group(1)))
                t = re.search(r"time=([\d.]+) ms", line)
                if t:
                    rtts.setdefault(seq, float(t.group(1)))
                continue
            m = re.search(r"(\d+) packets transmitted, (\d+) received", line)
            if m:
                sent = int(m.group(1))
    return {"replies": replies, "rtts": rtts, "summary_sent": sent}


def analyse_ping(ping, cut_epoch):
    """Counts sent, delivered and lost packets; lost ones are placed at the reply that ends the gap."""
    replies = ping["replies"]
    if not replies:
        raise MetricsError("ping log has no replies")
    seqs = sorted(replies)
    sent = ping["summary_sent"]
    sent_note = "ping summary line"
    if sent is None:
        sent, sent_note = seqs[-1], "highest icmp_seq seen, a lower bound: the log has no ping summary"
    losses = []                       # (epoch, count)
    prev = 0
    for s in seqs:
        if s > prev + 1:
            losses.append((replies[s], s - prev - 1))
        prev = s
    if sent > seqs[-1]:
        losses.append((replies[seqs[-1]], sent - seqs[-1]))
    repair = None                     # (epoch of first reply after the gap, seconds from cut)
    if cut_epoch is not None:
        prev = 0
        for s in seqs:
            if s > prev + 1 and replies[s] > cut_epoch:
                repair = (replies[s], replies[s] - cut_epoch)
                break
            prev = s
    rtts = [(replies[q], ping["rtts"][q]) for q in seqs if q in ping["rtts"]]
    return {"sent": sent, "sent_note": sent_note, "delivered": len(seqs), "losses": losses, "repair": repair, "rtts": rtts}


def parse_cut(path):
    """Finds the harness cut time: harness_cut_epoch_after= or a timeline 'cut link' / 'SILENCE' line."""
    with open(path, errors="replace") as f:
        for line in f:
            m = re.search(r"harness_cut_epoch_after=(\d+\.\d+)", line)
            if m:
                return float(m.group(1))
            m = re.match(r"(\d+\.\d+) (?:cut link|SILENCE)", line)
            if m:
                return float(m.group(1))
    return None


def parse_dataterm(path):
    """Pairs tx and rx events of the data terminal log by (case, mid): [(tx_epoch, rx_epoch or None)]."""
    tx, rx, saw_dt, saw_ts = {}, {}, False, False
    with open(path, errors="replace") as f:
        for line in f:
            if "comp=dataterm " not in line:
                continue
            saw_dt = True
            kv = dict(t.split("=", 1) for t in line.split() if "=" in t)
            if "ts" not in kv:
                continue
            saw_ts = True
            key = (kv.get("case", ""), kv.get("mid"))
            if kv.get("event") == "tx":
                tx.setdefault(key, float(kv["ts"]))
            elif kv.get("event") == "rx":
                rx.setdefault(key, float(kv["ts"]))
    if not saw_dt:
        return None
    if not saw_ts:
        raise MetricsError("data terminal log has no ts= field on its lines; its format is not changed here")
    return [(t, rx.get(k)) for k, t in tx.items()]


def to_epoch_local(text):
    """Converts a naive ISO time to epoch seconds in the time zone of this host."""
    return datetime.fromisoformat(text).timestamp()


def parse_route_monitor(paths):
    """Reads `ip -ts monitor route` logs: one epoch per route change line."""
    out = []
    for p in paths:
        with open(p, errors="replace") as f:
            for line in f:
                m = re.match(r"\[(\d{4}-\d\d-\d\dT[\d:.]+)\]", line)
                if m:
                    out.append(to_epoch_local(m.group(1)))
    return out


def parse_route_snapshots(paths):
    """Reads F04 04-routes.log snapshots: (epoch, changed lines) between consecutive snapshots."""
    out = []
    for p in paths:
        snaps, cur = [], None
        with open(p, errors="replace") as f:
            for line in f:
                m = re.match(r"== (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)", line)
                if m:
                    t = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
                    cur = (t, set())
                    snaps.append(cur)
                elif cur is not None and line.strip():
                    cur[1].add(" ".join(line.split()))
        for a, b in zip(snaps, snaps[1:]):
            n = len(a[1] ^ b[1])
            if n:
                out.append((b[0], n))
    return out


def parse_iperf(path):
    """Reads iperf3 JSON with lost_packets per interval (server side): [(epoch, lost)], else None."""
    with open(path) as f:
        d = json.load(f)
    t0 = d["start"]["timestamp"]["timesecs"]
    out = []
    for iv in d.get("intervals", []):
        s = iv["sum"]
        if "lost_packets" not in s:
            return None
        out.append((t0 + s["start"], s["lost_packets"]))
    return out or None


def parse_slots(path):
    """Reads simulator slots.log: [(epoch, routing bytes > 0)] per own-slot PDU, anchored by ev=start."""
    base, out = None, []
    with open(path, errors="replace") as f:
        for line in f:
            m = re.match(r"t=(\d+) ev=start unix_ms=(\d+)", line)
            if m:
                base = int(m.group(2)) / 1000.0 - int(m.group(1)) / 1000.0
                continue
            m = re.match(r"t=(\d+) ev=slot_tx .* routing=(\d+)", line)
            if m:
                out.append((int(m.group(1)) / 1000.0, int(m.group(2)) > 0))
    if base is None:
        raise MetricsError("slots.log has no 'ev=start unix_ms=' line, so its time cannot be anchored")
    return [(base + t, r) for t, r in out]


# -------------------------------------------------------------- discovery

def pick(run, patterns, override, what):
    """Returns the one matching file in the run folder, None if absent; errors if several match."""
    if override:
        if not os.path.isfile(override):
            raise MetricsError("%s: %s not found" % (what, override))
        return override
    found = sorted({p for pat in patterns for p in glob.glob(os.path.join(run, pat))})
    if len(found) > 1:
        raise MetricsError("%s: several files match (%s); pass one with the option" %
                           (what, ", ".join(os.path.basename(p) for p in found)))
    return found[0] if found else None


def first_epoch(path):
    """First epoch at the start of a timeline.txt line."""
    with open(path, errors="replace") as f:
        for line in f:
            m = re.match(r"(\d+\.\d+) ", line)
            if m:
                return float(m.group(1))
    return None


# --------------------------------------------------------------- the merge

def collect(run, opts):
    """Reads every input found in the run folder into one dict of series, epochs and notes."""
    col = {}                                   # column name -> (source text, clock text) or reason
    ev = {"route": [], "delay": [], "rtt": [], "loss": [], "repair": [], "share": []}
    span = []                                  # epochs that set the time range of the table
    cut = None
    totals = {}

    cut_file = pick(run, ["repair-*.log", "timeline.txt"], opts.get("cut"), "cut time")
    if cut_file:
        cut = parse_cut(cut_file)

    # routes
    mon = sorted(glob.glob(os.path.join(run, "routes-n*.log")))
    snap = sorted(glob.glob(os.path.join(run, "04-routes.log")) + glob.glob(os.path.join(run, "out-*", "04-routes.log")))
    if mon:
        ev["route"] = [(t, 1) for t in parse_route_monitor(mon)]
        col["route_changes"] = ("%d route monitor log(s) (ip -ts monitor route), one change per line" % len(mon),
                                "route_monitor_local (naive local time, read in the time zone of this host)")
    elif snap:
        ev["route"] = parse_route_snapshots(snap)
        col["route_changes"] = ("%d route snapshot log(s) (04-routes.log), lines differing between consecutive snapshots; resolution is the snapshot interval" % len(snap),
                                "route_snapshot_utc (ISO time with Z)")
    else:
        col["route_changes"] = "EMPTY: no routes-n*.log or 04-routes.log in the run folder"
    if "route_changes" in col and not isinstance(col["route_changes"], str):
        totals["route_changes"] = sum(n for _, n in ev["route"])

    # delay and loss; loss takes the first available source: data terminal, ping, iperf3
    dt_file = pick(run, ["run.log", "dataterm*.log"], opts.get("dataterm"), "data terminal log")
    ping_file = pick(run, ["ping*.txt", "ping*.log"], opts.get("ping"), "ping log")
    iperf_file = pick(run, ["iperf3-server.json"], opts.get("iperf"), "iperf3 JSON")
    ping_res, msgs = None, None
    if dt_file:
        msgs = parse_dataterm(dt_file)
    if dt_file and msgs is not None:
        span += [t for t, _ in msgs]
        ev["delay"] = [(t, (r - t) * 1000.0) for t, r in msgs if r is not None]
        ev["loss"] = [(t, 1) for t, r in msgs if r is None]
        col["one_way_delay_ms"] = ("%s, delivery time minus submit time per message; valid only if all hosts share one clock" % os.path.basename(dt_file),
                                   "dataterm_ts (ts= field, epoch seconds of the capturing host)")
        col["loss_packets"] = ("%s, messages sent with no rx event" % os.path.basename(dt_file), "dataterm_ts")
        totals.update(sent=len(msgs), delivered=sum(1 for _, r in msgs if r is not None))
        totals["lost"] = totals["sent"] - totals["delivered"]
    else:
        col["one_way_delay_ms"] = "EMPTY: no data terminal log with ts= fields in the run folder (ping gives round trip only, which is not one-way delay)"
    if ping_file:
        ping = parse_ping(ping_file)
        ping_res = analyse_ping(ping, cut)
        span += ping["replies"].values()
        if ping_res["rtts"]:
            ev["rtt"] = ping_res["rtts"]
            col["round_trip_delay_ms"] = ("%s, time= of each reply, round trip, not one way" % os.path.basename(ping_file),
                                          "ping_epoch (ping -D, host wall clock)")
        if msgs is None:
            ev["loss"] = [(t, n) for t, n in ping_res["losses"]]
            col["loss_packets"] = ("%s, icmp_seq gaps; lost packets are placed at the reply that ends the gap, sent = %s" %
                                   (os.path.basename(ping_file), ping_res["sent_note"]), "ping_epoch (ping -D, host wall clock)")
            totals.update(sent=ping_res["sent"], delivered=ping_res["delivered"], lost=ping_res["sent"] - ping_res["delivered"])
    if "round_trip_delay_ms" not in col:
        col["round_trip_delay_ms"] = "EMPTY: " + ("the ping log has no time= values" if ping_file else "no ping log in the run folder")
    if "loss_packets" not in col and iperf_file:
        iv = parse_iperf(iperf_file)
        if iv:
            span += [t for t, _ in iv]
            ev["loss"] = [(t, n) for t, n in iv]
            col["loss_packets"] = ("%s, lost_packets per interval" % os.path.basename(iperf_file),
                                   "iperf_epoch (start.timestamp.timesecs, whole seconds, plus interval start)")
            totals["lost"] = sum(n for _, n in iv)
    if "loss_packets" not in col:
        col["loss_packets"] = "EMPTY: no data terminal log, ping log or iperf3 server JSON with lost_packets per interval in the run folder"

    # repair
    if ping_res and cut is not None:
        ev["repair"] = [ping_res["repair"]] if ping_res["repair"] else []
        col["repair_events"] = ("%s; first reply after the cut that ends a gap in icmp_seq, counted once; label: %s" %
                                (os.path.basename(ping_file), CUT_NOTE), "ping_epoch")
        col["repair_time_s"] = ("%s and %s; that reply minus the cut time; label: %s" %
                                (os.path.basename(ping_file), os.path.basename(cut_file), CUT_NOTE),
                                "ping_epoch and harness_epoch (date +%s.%N on the harness host)")
        if ping_res["repair"]:
            totals["repair_time_s"] = ping_res["repair"][1]
        else:
            totals["repair_time_s"] = None
    else:
        why = "no ping log" if not ping_res else "no harness cut time (repair-*.log with harness_cut_epoch_after= or timeline.txt with 'cut link'/'SILENCE') in the run folder"
        col["repair_events"] = "EMPTY: " + why
        col["repair_time_s"] = "EMPTY: " + why

    # routing share of own slots
    sl_file = pick(run, ["slots.log"], opts.get("slots"), "slots.log")
    if sl_file:
        ev["share"] = parse_slots(sl_file)
        span += [t for t, _ in ev["share"]]
        col["routing_load_pct_of_own_slots"] = (
            "%s, own-slot PDUs with routing bytes > 0 over own-slot PDUs sent, all nodes together; own slots missed by the poll are not in the log" % os.path.basename(sl_file),
            "slot_sim (t= in ms from the simulator start, anchored by ev=start unix_ms=)")
    else:
        col["routing_load_pct_of_own_slots"] = "EMPTY: no slots.log (simulator log); the hh-node summary and the Docker mesh have no routing slot counter"
    col["voice_latency_per_hop_ms"] = "EMPTY: no per-hop voice latency exists in any log; voice latency is measured end to end from RTP captures outside this script"

    tl = pick(run, ["timeline.txt"], None, "timeline")
    start = first_epoch(tl) if tl else None
    return {"col": col, "ev": ev, "span": span, "cut": cut, "totals": totals, "start": start, "ping": ping_res}


def build_rows(data, width):
    """Bins the events into rows of the CSV; returns (run_start, rows)."""
    ev = data["ev"]
    times = [t for k in ev for t, _ in ev[k]] + list(data["span"])
    if data["cut"] is not None:
        times.append(data["cut"])
    if not times:
        raise MetricsError("no timestamped events found in the run folder")
    start = data["start"] if data["start"] is not None else min(times)
    rel = lambda t: t - start
    lo = math.floor(min(rel(t) for t in times) / width)
    hi = math.floor(max(rel(t) for t in times) / width)
    col = data["col"]
    live = lambda name: not isinstance(col[name], str)
    rows = []
    for i in range(lo, hi + 1):
        rows.append({"time_s": round(i * width, 6)})
    idx = lambda t: math.floor(rel(t) / width) - lo

    def total(key, name):
        if not live(name):
            return
        for r in rows:
            r[name] = 0
        for t, n in ev[key]:
            rows[idx(t)][name] += n

    total("route", "route_changes")
    total("loss", "loss_packets")
    if live("repair_events"):
        for r in rows:
            r["repair_events"] = 0
        for t, secs in ev["repair"]:
            r = rows[idx(t)]
            r["repair_events"] += 1
            r["repair_time_s"] = round(secs, 3)
    if live("round_trip_delay_ms"):
        acc = {}
        for t, d in ev["rtt"]:
            acc.setdefault(idx(t), []).append(d)
        for i, v in acc.items():
            rows[i]["round_trip_delay_ms"] = round(sum(v) / len(v), 3)
    if live("one_way_delay_ms"):
        acc = {}
        for t, d in ev["delay"]:
            acc.setdefault(idx(t), []).append(d)
        for i, v in acc.items():
            rows[i]["one_way_delay_ms"] = round(sum(v) / len(v), 3)
    if live("routing_load_pct_of_own_slots"):
        acc = {}
        for t, routed in ev["share"]:
            a = acc.setdefault(idx(t), [0, 0])
            a[0] += 1 if routed else 0
            a[1] += 1
        for i, (r, n) in acc.items():
            rows[i]["routing_load_pct_of_own_slots"] = round(100.0 * r / n, 3)
    return start, rows


def write_csv(path, run, hops, width, start, rows, data):
    """Writes the CSV: '#' header lines with source, clock or reason per column, then the table."""
    col, tot = data["col"], data["totals"]
    with open(path, "w", newline="") as f:
        f.write("# MANET metrics, run folder %s, hops=%d, bin=%gs\n" % (os.path.abspath(run), hops, width))
        f.write("# time_s: seconds from run start, one row per bin; run start = %.6f epoch (%s)\n" %
                (start, "first line of timeline.txt, clock timeline_epoch" if data["start"] is not None else "earliest event of any input"))
        f.write("# every input is converted to epoch seconds first, then run start is subtracted; clock names are per column below\n")
        for name in COLUMNS[1:]:
            c = col[name]
            if isinstance(c, str):
                f.write("# %s: %s\n" % (name, c))
            else:
                f.write("# %s: source %s; clock %s\n" % (name, c[0], c[1]))
        f.write("# empty cell in a filled column: no event of that kind in the bin (one_way_delay_ms, round_trip_delay_ms, routing_load_pct_of_own_slots, repair_time_s)\n")
        f.write("# totals: " + " ".join("%s=%s" % (k, "none" if v is None else (("%.3f" % v) if isinstance(v, float) else v)) for k, v in sorted(tot.items())) + "\n")
        w = csv.DictWriter(f, fieldnames=COLUMNS, restval="")
        w.writeheader()
        w.writerows(rows)


def write_plot(path, hops, rows, data):
    """Draws one plot: route changes, delay, loss and routing load on one time axis."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    panels = [("route_changes", "route changes", "bar"), ("one_way_delay_ms", "one-way delay (ms)", "line"),
              ("round_trip_delay_ms", "round trip delay (ms)", "line"),
              ("loss_packets", "lost packets", "bar"), ("routing_load_pct_of_own_slots", "routing load (% own slots)", "line")]
    fig, axes = plt.subplots(len(panels), 1, sharex=True, figsize=(9, 9.5))
    xs = [r["time_s"] for r in rows]
    cut = data["cut"]
    cut_rel = None if cut is None else cut - (data["start"] if data["start"] is not None else 0)
    for ax, (name, label, kind) in zip(axes, panels):
        ax.set_ylabel(label, fontsize=8)
        c = data["col"][name]
        if isinstance(c, str):
            ax.text(0.5, 0.5, "no data: " + c[len("EMPTY: "):], ha="center", va="center", transform=ax.transAxes, fontsize=7, wrap=True)
        else:
            pts = [(r["time_s"], r[name]) for r in rows if r.get(name, "") != ""]
            if kind == "bar":
                ax.bar([p[0] for p in pts], [p[1] for p in pts], width=(xs[1] - xs[0]) if len(xs) > 1 else 1.0, align="edge")
            elif name == "round_trip_delay_ms":
                # An empty bin breaks the line, so a gap is not drawn as data.
                ys = [r.get(name, float("nan")) if r.get(name, "") != "" else float("nan") for r in rows]
                ax.plot(xs, ys, marker=".", linewidth=0.8)
            else:
                ax.plot([p[0] for p in pts], [p[1] for p in pts], marker=".", linewidth=0.8)
    cut_rows = [r for r in rows if r.get("repair_events")]
    for ax in axes:
        if cut_rel is not None and data["start"] is not None:
            ax.axvline(cut_rel, color="red", linestyle="--", linewidth=0.8)
        for r in cut_rows:
            ax.axvline(r["time_s"], color="green", linestyle=":", linewidth=0.8)
    axes[-1].set_xlabel("seconds from run start (red: harness cut, green: delivery resumed)", fontsize=8)
    rt = data["totals"].get("repair_time_s")
    fig.suptitle("%d hops%s" % (hops, "" if rt is None else ", repair time %.2f s (%s)" % (rt, CUT_NOTE)), fontsize=10)
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def main(argv=None):
    """Command line entry: reads the run folder, writes metrics.csv and the plot."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run")
    ap.add_argument("--hops", type=int, required=True, help="hop count of the run, used in the plot name")
    ap.add_argument("--out", help="output folder (default: the run folder)")
    ap.add_argument("--bin", type=float, default=1.0, help="time bin in seconds (default 1)")
    for o in ("ping", "cut", "dataterm", "iperf", "slots"):
        ap.add_argument("--" + o)
    a = ap.parse_args(argv)
    try:
        if not os.path.isdir(a.run):
            raise MetricsError("%s is not a folder" % a.run)
        if a.hops < 1 or a.bin <= 0:
            raise MetricsError("--hops must be at least 1 and --bin above 0")
        data = collect(a.run, vars(a))
        start, rows = build_rows(data, a.bin)
        out = a.out or a.run
        os.makedirs(out, exist_ok=True)
        csv_path = os.path.join(out, "metrics.csv")
        png_path = os.path.join(out, "metrics-%dhops.png" % a.hops)
        write_csv(csv_path, a.run, a.hops, a.bin, start, rows, data)
        data["start"] = start if data["start"] is None else data["start"]
        write_plot(png_path, a.hops, rows, data)
    except (MetricsError, OSError, ValueError, KeyError, json.JSONDecodeError) as e:
        print("atp_metrics: %s" % e, file=sys.stderr)
        return 3
    print(csv_path)
    print(png_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
