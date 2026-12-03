#!/bin/bash
# entry-scenarios.sh - runs the network entry and leave scenarios N times with different seeds.
# Usage: entry-scenarios.sh [N] [BUILD_DIR] [OUT_DIR]      (defaults 20, build, logs/entry-scenarios)
#
# Simulator (tests/sim/slot_net.c, build/tests/entry_scenarios), always run:
#   single  one node joins
#   double  two nodes join in the same contention window (3 nodes)
#   leave   a node joins, then leaves with an announced exit
#   silent  a node joins, then goes silent without a leave; the others age it out
# Output per scenario: OUT_DIR/sim-SCENARIO.csv and sim-SCENARIO.log (entry log lines, join_attempt).
# Columns: seed,node,join_ms,collisions,backoff_count and release_ms,freed_ms (leave) or
# age_out_ms,freed_ms (silent). age_out_ms: from the silence until every remaining node aged the slot out
# (entry t_age). freed_ms: until every remaining node lists the slot as free again. -1 = not reached.
#
# Real processes (build/hh-node and build/hh-ring-relay), only with ENTRY_NODE=1; needs the rights to
# create a TAP interface (root or CAP_NET_ADMIN):
#   single  a member and a joiner; the joiner node id is the seed (hh-node seeds its back-off with it)
#   silent  as single, then the joiner process is killed with SIGKILL; age_out_ms is measured on the member
# Output: OUT_DIR/node-SCENARIO.csv and node-SCENARIO.log.
# Columns: seed,join_ms,backoff_count,no_grant_count (and age_out_ms for silent). The joiner cannot tell a
# collision from a lost grant, so it counts no_grant. age_out_ms is wall time from the kill to the member's
# aged_out line, with the member start time taken from the script (error of a few ms).

set -u
N=${1:-20}
BUILD=${2:-build}
OUT=${3:-logs/entry-scenarios}
SIM=$BUILD/tests/entry_scenarios
ENTRY_MASK=0x80000     # slot 19 of 20 is the shared entry slot, as in the simulator runs

mkdir -p "$OUT" || exit 3
[ -x "$SIM" ] || { echo "$SIM not built" >&2; exit 3; }

# Runs one simulator scenario for seeds 1..N.
run_sim() {
    local scn=$1 seed
    "$SIM" header "$scn" >"$OUT/sim-$scn.csv"
    : >"$OUT/sim-$scn.log"
    for seed in $(seq 1 "$N"); do
        "$SIM" "$scn" "$seed" >>"$OUT/sim-$scn.csv" 2>>"$OUT/sim-$scn.log" ||
            echo "sim $scn seed=$seed failed" >&2
    done
    echo "sim-$scn.csv: $(($(wc -l <"$OUT/sim-$scn.csv") - 1)) rows"
}

# Waits up to $2 seconds for the pattern $1 in file $3. Returns 0 when found.
wait_for() {
    local i
    for i in $(seq 1 $(($2 * 10))); do
        grep -q "$1" "$3" 2>/dev/null && return 0
        sleep 0.1
    done
    return 1
}

# Runs one hh-node pair for a seed: node 1 is the member, node $seed + 1 joins. $1 = single or silent.
run_node() {
    local scn=$1 seed=$2 joiner dir t0_ms kill_ms mem_start_ms join_ms bo ng age relay_pid mem_pid j_pid
    joiner=$((seed + 1))
    dir=$OUT/node-work
    rm -rf "$dir"; mkdir -p "$dir"
    "$BUILD/hh-ring-relay" --a "$dir/a" --b "$dir/b" --create --duration 90 >"$dir/relay.out" 2>&1 &
    relay_pid=$!
    sleep 0.5
    mem_start_ms=$(( ${EPOCHREALTIME/./} / 1000 ))
    "$BUILD/hh-node" --node 1 --rings "$dir/a" --entry-slots $ENTRY_MASK --ifname hhe1 --duration 80 \
        >"$dir/member.out" 2>"$dir/member.err" &
    mem_pid=$!
    sleep 0.3
    "$BUILD/hh-node" --node "$joiner" --join --rings "$dir/b" --entry-slots $ENTRY_MASK --ifname hhe2 \
        --duration 80 >"$dir/joiner.out" 2>"$dir/joiner.err" &
    j_pid=$!
    if wait_for "entry state=MEMBER" 30 "$dir/joiner.err"; then
        join_ms=$(sed -n 's/.*entry state=MEMBER t_ms=\([0-9]*\).*/\1/p' "$dir/joiner.err" | head -1)
    else
        join_ms=-1
    fi
    age=-1
    if [ "$scn" = silent ] && [ "$join_ms" != -1 ]; then
        sleep 3
        kill_ms=$(( ${EPOCHREALTIME/./} / 1000 ))
        kill -KILL "$j_pid" 2>/dev/null
        if wait_for "entry aged_out=" 40 "$dir/member.err"; then
            t0_ms=$(sed -n 's/.*entry aged_out=[0-9]* t_ms=\([0-9]*\).*/\1/p' "$dir/member.err" | head -1)
            age=$((mem_start_ms + t0_ms - kill_ms))
        fi
    fi
    kill -TERM "$mem_pid" "$j_pid" "$relay_pid" 2>/dev/null
    wait 2>/dev/null
    bo=$(grep -c "entry attempt=" "$dir/joiner.err")
    ng=$(grep -c "entry attempt=.*outcome=\(no_grant\|gave_up\)" "$dir/joiner.err")
    {
        echo "# seed=$seed joiner_node=$joiner"
        cat "$dir/member.err" "$dir/joiner.err"
    } >>"$OUT/node-$scn.log"
    if [ "$scn" = silent ]; then echo "$seed,$join_ms,$bo,$ng,$age" >>"$OUT/node-$scn.csv"
    else echo "$seed,$join_ms,$bo,$ng" >>"$OUT/node-$scn.csv"; fi
    grep -q "Operation not permitted" "$dir/member.err" && return 1
    return 0
}

for scn in single double leave silent; do run_sim "$scn"; done

if [ "${ENTRY_NODE:-0}" = 1 ]; then
    for scn in single silent; do
        if [ "$scn" = silent ]; then echo "seed,join_ms,backoff_count,no_grant_count,age_out_ms" >"$OUT/node-$scn.csv"
        else echo "seed,join_ms,backoff_count,no_grant_count" >"$OUT/node-$scn.csv"; fi
        : >"$OUT/node-$scn.log"
        for seed in $(seq 1 "$N"); do
            run_node "$scn" "$seed" || { echo "hh-node could not create its TAP interface (needs root)" >&2; exit 3; }
        done
        echo "node-$scn.csv: $(($(wc -l <"$OUT/node-$scn.csv") - 1)) rows"
    done
    rm -rf "$OUT/node-work"
fi
