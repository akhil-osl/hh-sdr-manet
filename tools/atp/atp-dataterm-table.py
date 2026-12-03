#!/usr/bin/env python3
"""atp-dataterm-table.py - results tables from one atp-dataterm-run.py run.

  atp-dataterm-table.py RUN_DIR

Reads RUN_DIR/run.log and writes in RUN_DIR:
  results.md    group send rows (one per sender, type and recipient), and
                one row per pair and message type: count, delivered, loss,
                min/mean/max delivery time, then the call signalling rows
  group-messages.csv  one line per group copy: sender, recipient, group id, class, DSCP,
                submit time, delivery time, delivered or lost
  messages.csv  one line per message: source, destination, class, DSCP,
                submit time, delivery time, delivered or lost

Submit time is the host stamp of the sender's `event=tx` line. Delivery time is
the host stamp of the receiver's `event=rx` line. Both are the Docker host clock
as read by the runner, not board clocks. A message is delivered when the
receiver logged it, lost when it did not. dataterm's class and DSCP are the
values it logged, not read from the wire.
"""
import csv
import os
import sys


def fields(line):
    """key=value tokens of a stamped line. The rest of an stdout line is msg=."""
    out = {}
    for tok in line.split(" "):
        k, eq, v = tok.partition("=")
        if eq and k not in out:
            out[k] = v
    return out


def load(path):
    cases = {}                        # case id -> {"meta": {}, "rows": [dict]}
    for line in open(path):
        line = line.rstrip("\n")
        f = fields(line)
        if "case" not in f:
            continue
        c = cases.setdefault(f["case"], {"meta": {}, "rows": []})
        f["ts"] = float(f["ts"])
        if f.get("event") == "case_start":
            c["meta"] = f
        else:
            c["rows"].append(f)
    return cases


def message_rows(case):
    """One dict per submitted message, paired by mid with the receiver's rx line.
    A case has one sender, so every rx line at the destination is from it."""
    m = case["meta"]
    tx, rx, res = {}, {}, {}
    for r in case["rows"]:
        if r.get("stream") != "err":
            continue
        if r["host"] == m["src"] and r.get("event") == "tx" and r.get("path") == "msg":
            tx.setdefault(r["mid"], r)
        elif r["host"] == m["src"] and r.get("event") == "result":
            res.setdefault(r["mid"], r)
        elif r["host"] == m["dst"] and r.get("event") == "rx":
            rx.setdefault(r["mid"], r)
    out = []
    for mid, t in tx.items():
        d, s = rx.get(mid), res.get(mid, {})
        out.append({
            "case": t["case"], "src": m["src"], "dst": m["dst"], "type": m["type"],
            "class": t["class"], "dscp": t["dscp"], "mid": mid,
            "submit_ts": "%.9f" % t["ts"],
            "delivery_ts": "%.9f" % d["ts"] if d else "",
            "delivery_ms": "%.3f" % ((d["ts"] - t["ts"]) * 1000) if d else "",
            "delivered": "delivered" if d else "lost",
            "sender_acked": s.get("acked", ""), "sender_reason": s.get("reason", ""),
        })
    return out


def stats(rows):
    ms = [float(r["delivery_ms"]) for r in rows if r["delivered"] == "delivered"]
    n, got = len(rows), len(ms)
    loss = "%.1f %%" % (100.0 * (n - got) / n) if n else "-"
    if not ms:
        return n, got, loss, "-", "-", "-"
    return n, got, loss, "%.2f" % min(ms), "%.2f" % (sum(ms) / got), "%.2f" % max(ms)


def group_rows(case):
    """One dict per copy of a group message (unicast copy per node).

    The group id is only in the sender's log (event=group_copy, written when the
    copy is queued). Copies to one node leave in queue order, so the k-th
    group_copy to a node is its k-th tx line. Sender submit time is that tx line,
    delivery time the recipient's rx line with the same Message ID."""
    m = case["meta"]
    copies, txs, rxs = {}, {}, {}
    for r in case["rows"]:
        if r.get("stream") != "err":
            continue
        if r["host"] == m["src"] and r.get("event") == "group_copy":
            copies.setdefault(r["to"], []).append(r)
        elif r["host"] == m["src"] and r.get("event") == "tx" and r.get("path") == "msg":
            txs.setdefault(str(int(r["to"])), []).append(r)
        elif r.get("event") == "rx" and r["host"] in m["recipients"]:
            rxs.setdefault(r["host"], {}).setdefault(r["mid"], r)
    out = []
    for to, cl in copies.items():
        dst = chr(64 + int(to))
        for k, c in enumerate(cl):
            t = txs.get(to, [])
            t = t[k] if k < len(t) else None
            d = rxs.get(dst, {}).get(t["mid"]) if t else None
            out.append({
                "case": c["case"], "sender": m["src"], "recipient": dst, "type": m["type"],
                "group": c["group"], "class": c["class"], "dscp": t["dscp"] if t else "",
                "mid": t["mid"] if t else "",
                "submit_ts": "%.9f" % t["ts"] if t else "",
                "delivery_ts": "%.9f" % d["ts"] if d else "",
                "delivery_ms": "%.3f" % ((d["ts"] - t["ts"]) * 1000) if d else "",
                "delivered": "delivered" if d else "lost",
            })
    return out


def call_lines(case):
    """Call events in time order, relative to the runner's /call command."""
    ev = ("call_state", "call_tx", "call_rx", "call_ended", "call_rx_bad", "call_tx_failed")
    rows = [r for r in case["rows"]
            if r.get("event") in ev or r.get("stream") == "cmd"]
    rows.sort(key=lambda r: r["ts"])
    t0 = next((r["ts"] for r in rows if r.get("cmd") == "/call"), rows[0]["ts"] if rows else 0)
    out = []
    for r in rows:
        if r.get("stream") == "cmd":
            what = "runner types " + r["cmd"]
        elif r["event"] == "call_state":
            what = "state %s to %s (peer %s)" % (r.get("from"), r.get("to"), r.get("peer"))
        elif r["event"] == "call_ended":
            what = "ended, reason %s" % r.get("reason")
        else:
            what = "%s msg=%s reason=%s peer=%s" % (r["event"], r.get("msg"), r.get("reason"),
                                                    r.get("to", r.get("from")))
        out.append("| %+.3f | %s | %s |" % (r["ts"] - t0, r["host"], what))
    return out


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: atp-dataterm-table.py RUN_DIR")
    d = sys.argv[1]
    cases = load(os.path.join(d, "run.log"))
    msgs, notes = [], []
    md = ["# Data terminal run " + os.path.basename(os.path.normpath(d)), "",
          "Times: Docker host clock, not board clocks. Stamp = host time when the runner "
          "read the log line, so it includes the `docker exec` pipe delay. Delivery time is "
          "receiver stamp minus sender stamp, both from this one clock.", "",
          ]
    if any(c["meta"].get("kind") == "msg" for c in cases.values()):
        md += ["## Messages", "",
               "| Pair | Type | Count | Delivered | Loss | Min ms | Mean ms | Max ms |",
               "|---|---|---|---|---|---|---|---|"]
    for cid in sorted(cases):
        c = cases[cid]
        if c["meta"].get("kind") != "msg":
            continue
        rows = message_rows(c)
        msgs += rows
        n, got, loss, lo, mean, hi = stats(rows)
        m = c["meta"]
        pair = "%s to %s" % (m["src"], m["dst"]) + (" via %s" % m["via"] if m["via"] not in ("direct", m["dst"]) else "")
        md.append("| %s | %s | %d | %d | %s | %s | %s | %s |" % (
            pair, m["type"].upper(), n, got, loss, lo, mean, hi))
        if n != int(m["count"]):
            notes.append("%s: %d submitted of %s requested" % (cid, n, m["count"]))
    gmsgs = []
    gcases = [cid for cid in sorted(cases) if cases[cid]["meta"].get("kind") == "group"]
    if gcases:
        md += ["## Group send (unicast copy per node)", "",
               "One copy of each message goes to every other node as its own unicast CoAP "
               "message. Not multicast. Delivery time is per copy.", "",
               "| Sender | Type | Groups sent | Recipient | Copies delivered | Loss | Min ms | Mean ms | Max ms |",
               "|---|---|---|---|---|---|---|---|---|"]
    for cid in gcases:
        c = cases[cid]
        rows = group_rows(c)
        gmsgs += rows
        groups = len({r["group"] for r in rows})
        for dst in sorted(set(c["meta"]["recipients"])):
            sub_rows = [r for r in rows if r["recipient"] == dst]
            n, got, loss, lo, mean, hi = stats(sub_rows)
            md.append("| %s | %s | %d | %s | %d of %d | %s | %s | %s | %s |" % (
                c["meta"]["src"], c["meta"]["type"].upper(), groups, dst, got, n, loss, lo, mean, hi))
            if n != int(c["meta"]["count"]):
                notes.append("%s to %s: %d copies queued of %s requested" % (cid, dst, n, c["meta"]["count"]))
    if notes:
        md += ["", "Not every requested message was submitted: " + "; ".join(notes) + "."]
    for cid in sorted(cases):
        c = cases[cid]
        if c["meta"].get("kind") != "call":
            continue
        md += ["", "## Call signalling, %s (A to C via %s)" % (cid[5:], c["meta"]["via"]), "",
               "| Time s | Node | Event |", "|---|---|---|"] + call_lines(c)
    open(os.path.join(d, "results.md"), "w").write("\n".join(md) + "\n")
    with open(os.path.join(d, "messages.csv"), "w", newline="") as f:
        cols = ["case", "src", "dst", "type", "class", "dscp", "mid", "submit_ts",
                "delivery_ts", "delivery_ms", "delivered", "sender_acked", "sender_reason"]
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows(msgs)
    if gmsgs:
        with open(os.path.join(d, "group-messages.csv"), "w", newline="") as f:
            w = csv.DictWriter(f, list(gmsgs[0]))
            w.writeheader()
            w.writerows(gmsgs)
    print("\n".join(md))


if __name__ == "__main__":
    main()
