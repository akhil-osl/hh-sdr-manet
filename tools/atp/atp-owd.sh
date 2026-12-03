#!/bin/sh
#
# atp-owd.sh — one-way delay and loss from two pcap files, paired by IP ID.
#
# usage: atp-owd.sh TX_PCAP RX_PCAP SRC_IP DST_IP
#
# TX_PCAP is captured on the sender, RX_PCAP on the receiver, both with
# tcpdump on the same flow. A packet is paired by (SRC_IP, DST_IP, IP ID),
# which a router leaves unchanged. Delay is rx time minus tx time, so it is
# only meaningful when both captures use one clock (all Docker mesh nodes
# share the host clock). IP ID wraps at 65536: use runs under that many packets.
# Capture points: Linux taps outgoing packets after the qdisc, so in the Docker
# mesh the sender capture is stamped after the sender's own netem delay and the
# result excludes that first egress delay. On a promiscuous shared segment the
# receiver capture also sees earlier hops: filter it with "ether dst <rx MAC>".
# Prints sent, received, lost, loss percent and delay min, mean, max in ms.

set -u

[ $# -eq 4 ] || { sed -n '5,6p' "$0" >&2; exit 2; }
tx=$1 rx=$2 src=$3 dst=$4

# Print "id time_s" for each packet from src to dst in one pcap.
list() {
    tcpdump -r "$1" -n -tt -v 2>/dev/null | awk -v s="$src" -v d="$dst" '
        /^[0-9]+\.[0-9]+ IP / { t = $1; id = ""
            for (i = 1; i <= NF; i++) if ($i == "id") { id = $(i + 1); sub(",", "", id) } }
        /^ +[0-9.]+ > [0-9.]+: / {
            split($1, a, "."); split($3, b, ".")
            if (a[1] "." a[2] "." a[3] "." a[4] == s && b[1] "." b[2] "." b[3] "." b[4] == d)
                print id, t }'
}

list "$tx" >"${TMPDIR:-.}/owd.tx.$$" || exit 3
list "$rx" >"${TMPDIR:-.}/owd.rx.$$" || exit 3

awk -v txf="${TMPDIR:-.}/owd.tx.$$" '
    BEGIN { while ((getline l < txf) > 0) { split(l, f, " "); sent[f[1]] = f[2]; n++ } }
    { if ($1 in sent) { dt = ($2 - sent[$1]) * 1000; got++; sum += dt
          if (got == 1 || dt < mn) mn = dt; if (got == 1 || dt > mx) mx = dt
          delete sent[$1] } }
    END { lost = n - got
          printf "sent=%d received=%d lost=%d loss_pct=%.2f", n, got, lost, n ? 100 * lost / n : 0
          if (got) printf " delay_ms_min=%.3f delay_ms_mean=%.3f delay_ms_max=%.3f", mn, sum / got, mx
          printf "\n" }' "${TMPDIR:-.}/owd.rx.$$"
rc=$?
rm -f "${TMPDIR:-.}/owd.tx.$$" "${TMPDIR:-.}/owd.rx.$$"
exit "$rc"
