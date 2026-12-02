#!/usr/bin/env python3
"""atp-dataterm-run.py - run the data terminal across the Docker mesh nodes.

  atp-dataterm-run.py messages -o DIR   every ordered pair of A, B, C, CON and NON
  atp-dataterm-run.py calls    -o DIR   call setup A to C: accept, reject, no answer
  atp-dataterm-run.py groups   -o DIR   /group from each of A, B, C, CON and NON: group send
                                        (unicast copy per node), not multicast

Needs the mesh up (tools/olsrd2-mesh-emulation/mesh.sh up 3 chain default), routes
formed, and dataterm copied into each node (see README.md, "Data terminal across
the Docker mesh"). Docker is called as `docker exec -i f01-<node>`; set DOCKER to
change the command, MESH to change the mesh.sh path.

Every output line of every dataterm process is stamped with the Docker host clock
when this script reads it. The stamp is not a board clock and it includes the
pipe delay of `docker exec`. dataterm itself logs no time.

Evidence goes to DIR/run-<UTC time>/: run.log (stamped lines), routes.txt, and
the tables written by atp-dataterm-table.py.

Exit: 0 all cases ran, 1 a case did not finish, 3 setup error.
"""
import argparse
import datetime
import os
import selectors
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PREFIX = "f01-"                       # container name prefix, as in mesh.sh
NODES = "ABC"
DOCKER = os.environ.get("DOCKER", "docker")
MESH = os.environ.get("MESH", os.path.join(HERE, "..", "olsrd2-mesh-emulation", "mesh.sh"))
BIN = os.environ.get("DT_BIN", "/opt/dt/dataterm")


def die(msg):
    print("atp-dataterm-run: " + msg, file=sys.stderr)
    sys.exit(3)


def stamp():
    """Docker host clock, seconds.nanoseconds since the epoch."""
    t = time.time_ns()
    return "%d.%09d" % (t // 10**9, t % 10**9)


def node_id(n):
    return ord(n) - 64                # A=1, B=2, C=3


def mesh(*args):
    r = subprocess.run([MESH, *args], capture_output=True, text=True)
    return r.returncode, r.stdout.strip()


class Proc:
    """One dataterm process in a node, with its pipes read by Run.pump()."""

    def __init__(self, run, case, host, args, limit):
        cmd = [DOCKER, "exec", "-i", PREFIX + host, "timeout", "-s", "INT", str(limit),
               BIN, *args]
        self.run, self.case, self.host = run, case, host
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE)
        self.seen = []                # (stream, line) in arrival order
        self.buf = {"out": b"", "err": b""}
        for name, f in (("out", self.p.stdout), ("err", self.p.stderr)):
            os.set_blocking(f.fileno(), False)
            run.sel.register(f, selectors.EVENT_READ, (self, name))

    def say(self, text):
        """Write one line to the process stdin and log it as a runner command."""
        self.run.emit(self.case, self.host, "cmd", "cmd=" + text)
        self.p.stdin.write((text + "\n").encode())
        self.p.stdin.flush()

    def saw(self, stream, needle):
        return any(s == stream and needle in line for s, line in self.seen)

    def close_stdin(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass


class Run:
    def __init__(self, outdir):
        self.dir = outdir
        os.makedirs(outdir)
        self.log = open(os.path.join(outdir, "run.log"), "w")
        self.sel = selectors.DefaultSelector()
        self.ok = True

    def emit(self, case, host, stream, text):
        self.log.write("ts=%s case=%s host=%s stream=%s %s\n" %
                       (stamp(), case, host, stream, text))
        self.log.flush()

    def pump(self, timeout):
        """Read what is ready on all pipes for up to timeout seconds."""
        for key, _ in self.sel.select(timeout):
            proc, name = key.data
            data = os.read(key.fileobj.fileno(), 65536)
            if not data:
                self.sel.unregister(key.fileobj)
                continue
            proc.buf[name] += data
            *lines, proc.buf[name] = proc.buf[name].split(b"\n")
            for raw in lines:
                line = raw.decode(errors="replace")
                proc.seen.append((name, line))
                self.emit(proc.case, proc.host, name, ("msg=" + line) if name == "out" else line)

    def wait(self, cond, timeout):
        """Pump until cond() is true. False if timeout seconds pass first."""
        end = time.monotonic() + timeout
        while not cond():
            left = end - time.monotonic()
            if left <= 0:
                return False
            self.pump(min(left, 0.2))
        return True

    def wait_exit(self, proc, timeout):
        if not self.wait(lambda: proc.p.poll() is not None, timeout):
            proc.p.kill()
            self.ok = False
            return False
        self.wait(lambda: False, 0.5)     # drain what is left in the pipes
        return True


def common_args(node, peers):
    args = ["-n", str(node_id(node)), "-b", ip_of[node], "-v", "debug"]
    for n in peers:
        args += ["--peer", "%d=%s" % (node_id(n), ip_of[n])]
    return args


def start_case(run, case, **kv):
    run.emit(case, "runner", "run", "event=case_start " + " ".join("%s=%s" % i for i in kv.items()))


def message_case(run, src, dst, kind, opt):
    """src sends opt.count messages to dst, as CON or NON, one case."""
    case = "%s-%s-%s" % (src, dst, kind)
    via = route_via.get((src, dst), "unknown")
    start_case(run, case, kind="msg", src=src, dst=dst, type=kind, via=via,
               count=opt.count, interval_ms=opt.interval, size=opt.size)
    sec = opt.count * opt.interval / 1000 + 120
    rx = Proc(run, case, dst, common_args(dst, [src]) + ["-q", "chat", str(node_id(src))],
              int(sec + 30))
    if not run.wait(lambda: rx.saw("err", "event=start"), 10):
        run.ok = False
        run.emit(case, "runner", "run", "event=case_failed reason=receiver_not_started")
        rx.p.kill()
        return
    tx_args = common_args(src, [dst]) + (["--retries", "0"] if kind == "non" else [])
    tx = Proc(run, case, src, tx_args + ["send", str(node_id(dst)), "--count", str(opt.count),
              "--interval", str(opt.interval), "--size", str(opt.size)], int(sec))
    if not run.wait_exit(tx, sec + 20):
        run.emit(case, "runner", "run", "event=case_failed reason=sender_timeout")
    rx.close_stdin()
    if not run.wait_exit(rx, 15):
        run.emit(case, "runner", "run", "event=case_failed reason=receiver_timeout")
    run.emit(case, "runner", "run", "event=case_end")


def group_case(run, src, kind, opt):
    """src types /group opt.count times, one per interval: group send (unicast
    copy per node) to the two other nodes. The group id is in src's log only."""
    case = "group-%s-%s" % (src, kind)
    others = [n for n in NODES if n != src]
    start_case(run, case, kind="group", src=src, recipients="".join(others), type=kind,
               count=opt.count, interval_ms=opt.interval, size=opt.size)
    sec = opt.count * opt.interval / 1000 + 120
    rxs = [Proc(run, case, d, common_args(d, [src]) + ["-q", "chat", str(node_id(src))],
                int(sec + 30)) for d in others]
    tx = Proc(run, case, src, common_args(src, others) + (["--retries", "0"] if kind == "non" else [])
              + ["chat", str(node_id(others[0]))], int(sec))
    if not run.wait(lambda: tx.saw("err", "event=start") and all(x.saw("err", "event=start") for x in rxs), 10):
        run.ok = False
        run.emit(case, "runner", "run", "event=case_failed reason=not_started")
        for x in rxs + [tx]:
            x.p.kill()
        return
    t0 = time.monotonic()
    for i in range(opt.count):
        run.wait(lambda: False, max(0.0, t0 + i * opt.interval / 1000 - time.monotonic()))
        tx.say("/group " + ("grp %d " % (i + 1)).ljust(opt.size, "."))
    tx.close_stdin()
    if not run.wait_exit(tx, sec + 20):
        run.emit(case, "runner", "run", "event=case_failed reason=sender_timeout")
    for x in rxs:
        x.close_stdin()
        if not run.wait_exit(x, 15):
            run.emit(case, "runner", "run", "event=case_failed reason=receiver_timeout")
    run.emit(case, "runner", "run", "event=case_end")


def call_case(run, scenario, opt):
    """Node A calls node C. scenario: accept, reject or noanswer."""
    case = "call-" + scenario
    start_case(run, case, kind="call", src="A", dst="C", via=route_via.get(("A", "C"), "unknown"))
    c = Proc(run, case, "C", common_args("C", "A") + ["chat", "1"], 120)
    a = Proc(run, case, "A", common_args("A", "C") + ["chat", "3"], 120)
    if not run.wait(lambda: a.saw("err", "event=start") and c.saw("err", "event=start"), 10):
        run.ok = False
        run.emit(case, "runner", "run", "event=case_failed reason=not_started")
        a.p.kill(); c.p.kill()
        return
    a.say("/call")
    if scenario == "noanswer":
        # Caller setup timeout is 10 s in the call module; allow some more.
        if not run.wait(lambda: a.saw("out", "[call] ended"), 20):
            run.ok = False
        run.wait(lambda: c.saw("out", "[call] ended"), 5)
    else:
        if run.wait(lambda: c.saw("out", "[call] incoming"), 10):
            c.say("/accept" if scenario == "accept" else "/reject")
        else:
            run.ok = False
        if scenario == "accept":
            if run.wait(lambda: a.saw("out", "[call] active") and c.saw("out", "[call] active"), 10):
                run.wait(lambda: False, 2)            # hold the call 2 s
                a.say("/hangup")
            else:
                run.ok = False
        run.wait(lambda: a.saw("out", "[call] ended") and c.saw("out", "[call] ended"), 10)
    a.close_stdin()
    c.close_stdin()
    run.wait_exit(a, 15)
    run.wait_exit(c, 15)
    run.emit(case, "runner", "run", "event=case_end")


def precheck(run):
    """Nodes up, dataterm present, route for every ordered pair. Fills ip_of, route_via."""
    rc, out = mesh("nodes")
    if rc or sorted(out.split()) != list(NODES):
        die("mesh nodes are '%s', need A B C up (mesh.sh up 3 chain default)" % out)
    for n in NODES:
        ip_of[n] = mesh("ip", n)[1]
        if mesh("exec", n, "test", "-x", BIN)[0]:
            die("%s missing or not executable in node %s" % (BIN, n))
    lines = []
    for s in NODES:
        for d in NODES:
            if s == d:
                continue
            rc, out = mesh("exec", s, "ip", "route", "get", ip_of[d])
            lines.append("%s->%s: %s" % (s, d, out.replace("\n", " ")))
            via = out.split("via ")[1].split()[0] if "via " in out else "direct"
            hop = {v: k for k, v in ip_of.items()}.get(via, via)
            route_via[(s, d)] = "direct" if hop == d else hop   # OLSRd2 routes direct peers "via" themselves
            if rc:
                die("no route %s to %s" % (s, d))
    open(os.path.join(run.dir, "routes.txt"), "w").write("\n".join(lines) + "\n")
    if route_via[("A", "C")] != "B" or route_via[("C", "A")] != "B":
        die("A and C do not reach each other through B, see routes.txt")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mode", choices=["messages", "calls", "groups"])
    ap.add_argument("-o", dest="out", required=True, help="evidence directory")
    ap.add_argument("-c", dest="count", type=int, default=50, help="messages per case")
    ap.add_argument("-i", dest="interval", type=int, default=100, help="ms between messages")
    ap.add_argument("-s", dest="size", type=int, default=64, help="payload bytes")
    opt = ap.parse_args()
    run = Run(os.path.join(opt.out, "run-" + datetime.datetime.utcnow().strftime("%H%M%S")))
    precheck(run)
    if opt.mode == "messages":
        for src in NODES:
            for dst in NODES:
                if src != dst:
                    for kind in ("con", "non"):
                        print("case %s->%s %s" % (src, dst, kind), flush=True)
                        message_case(run, src, dst, kind, opt)
    elif opt.mode == "groups":
        for src in NODES:
            for kind in ("con", "non"):
                print("case group from %s %s" % (src, kind), flush=True)
                group_case(run, src, kind, opt)
    else:
        for scenario in ("accept", "reject", "noanswer"):
            print("case call %s" % scenario, flush=True)
            call_case(run, scenario, opt)
    run.log.close()
    subprocess.run([sys.executable, os.path.join(HERE, "atp-dataterm-table.py"), run.dir])
    print("evidence=" + run.dir)
    sys.exit(0 if run.ok else 1)


ip_of = {}
route_via = {}
if __name__ == "__main__":
    main()
