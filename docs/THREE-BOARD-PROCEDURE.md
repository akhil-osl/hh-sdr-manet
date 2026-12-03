# Three-board routing run on the conducted bed

PROPOSED procedure. Not run: it needs three boards and only one exists. The same steps were run on the PC in the Docker mesh (`tools/olsrd2-mesh-emulation`, chain topology) with the results kept in `evidence/t2499/`. Board start-up commands are in `docs/BOARD-RUNBOOK.md`; `$R` is defined there.

## 1. Layout

Nodes 1, 2 and 3 are in a line: 1 and 3 are the end nodes, 2 is the relay. Node 1 and node 3 must not hear each other. The link 1-2 and the link 2-3 must each work.

| Item | Value |
|---|---|
| Node ids | `--node 1`, `--node 2`, `--node 3` |
| Interface | `manet0` on each board |
| Addresses | 10.99.0.1, 10.99.0.2, 10.99.0.3 on /24, MTU 172 |
| Routing | OLSRd2 on `manet0` on each board (`[interface=manet0]` in the board config) |

TODO: how one board feeds two RF links (splitter or circulator), and which parts are on hand. The radio port layout is not recorded in the repository.

## 2. Cabling and attenuation

- One RF cable path per link: 1 to 2 and 2 to 3, each through a variable attenuator and fixed loads so the links can be set independently.
- No cable or coupler between 1 and 3.
- TODO: attenuator model, step size and range. The values below are set on the day from the measured link, not taken from this document.
- Start with each link at an attenuation where the receiver locks and `crc_ok_count` rises with the other link disconnected. Record the value for each link.
- Use enough attenuation on the 1 to 3 path (or no path) that node 1 and node 3 do not hear each other. TODO: what extra isolation is needed to stop leakage through the splitter, cable shielding and the boards' air coupling.

Both boards have the same Ethernet address today (see the runbook traps), so only one board is on the lab network at a time. Use the serial console or a separate addressed link for the others. TODO: management access for three boards at once.

## 3. Leakage check: the direct ping must fail

Before any relay test, with the relay board (node 2) powered but its radio stopped, or its links at maximum attenuation:

1. Start `hh-node` on nodes 1 and 3 (runbook section 7), set `manet0` on both.
2. From node 1 run `ping -c 10 -W 3 10.99.0.3`.
3. Pass: 0 of 10 replies, and `crc_ok_count` on node 3 does not rise from node 1's frames.
4. If any reply arrives, the ends hear each other. Raise the isolation and repeat. Do not continue.

Then bring node 2 up with both links set. Run `ping -c 10 -W 3 10.99.0.3` from node 1 again. With routes in place it must work through node 2. A direct ping that fails with a relayed ping that works is the proof of the relay path. Save both outputs.

## 4. Synchronised clock

The boards have no real-time clock and read February 2026 after boot. One-way delay needs the send and receive logs on the same time base.

TODO: pick the clock source. The hardware time plane is not implemented, so the options are a PC time server on the lab network or setting each board from one PC with `date -s` just before the run. Record the method and the measured offset between boards. One-way delay is not valid unless this offset is small against the measured delay (about 30 ms PS to PS per the status notes).

Check before each run: print `date -u +%s.%N` on all three boards within one second and write the values to the run log.

## 5. Commands per run

Evidence goes to `evidence/t2499/<date>/` on the PC, never `/tmp`.

1. Boards: runbook sections 3 to 5, then section 7 on each board (`--node N`).
2. OLSRd2 on each board, then wait for routes. Record: `ip route`, `nhdpinfo link`, `nhdpinfo neighbor`, `olsrv2info route` (telnet port 2009 on each board, as in `scripts/test-scripts-F04`).
3. Relay hops: `olsrv2info route` for node 3 on node 1 shows the hop count in the metric column; `traceroute` if present on the board image.
4. UDP and TCP, node 1 to node 3: `iperf3 -s` on node 3, then from node 1 `iperf3 -c 10.99.0.3 -t 30 -J` for TCP and `iperf3 -c 10.99.0.3 -u -b <rate> -l 144 -t 30 -J` for UDP. Payload 144 bytes fits the 172 byte MTU. Choose `<rate>` from the first run so loss is measured below saturation.
5. One-way delay: `tcpdump -i manet0 -n -tt -w` on node 1 and node 3 during the UDP run, then `tools/atp/atp-owd.sh` on the two files. Use the capture-point notes in that script.
6. Routing overhead: control packets on UDP 269 per second from `scripts/test-scripts-F04/04-log-routing.sh`, and the MAC link report and own-slot count from the MAC log so overhead can be given as a share of own slots. TODO: the board command that prints the own slot count and the link metric with its valid flags.
7. Link break: with a ping from node 1 to node 3 running, raise the 2 to 3 attenuation until the link is lost, record the time, wait, lower it again, and record the first delivered reply. Start time is the MAC link-loss event in the MAC log; if it is not raised (`HH_MAC_EV_NEIGHBOUR_SILENT` is not raised today), use the time of the attenuator change and label it so.
8. Multicast: join one group on node 3, send from node 1, and capture on all three nodes. Record whether node 2 forwards. No multicast forwarder exists today (see `evidence/t2499/`).

## 6. Pass conditions

| Step | Pass |
|---|---|
| Leakage check | 0 of 10 direct replies |
| Relay ping | 10 of 10 through node 2 |
| Routes | node 1 holds a route to node 3 via node 2, 2 hops |
| UDP and TCP | throughput, delay and loss recorded on synchronised logs |
| Link break | pings resume after the link is restored; repair time recorded with its start label |
