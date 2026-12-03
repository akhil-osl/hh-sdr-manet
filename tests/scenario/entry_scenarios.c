/*
 * Network entry and leave scenarios in the slot-timed simulator, one run per call:
 *
 *   entry_scenarios header SCENARIO      CSV header of the scenario
 *   entry_scenarios SCENARIO SEED        one CSV row per joiner on stdout, entry log lines on stderr
 *
 * Scenarios: single (one node joins), double (two nodes join in the same contention window),
 * leave (a node joins, then leaves with an announced exit), silent (a node joins, then goes
 * silent without a leave: the simulator resets it and never starts its entry again).
 * Virtual clock, no sleeps. The runner script is scripts/entry-scenarios.sh.
 */
#include "slot_net.h"
#include "hhsdr/core/log.h"
#include "hhsdr/mac/pdu.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define RUN_LIMIT_MS 120000u
#define SETTLE_MS    3000u    /* the net runs this long after the join, so the others have heard the new node */
#define WATCH_MS     30000u   /* longest wait for a leave or an age-out */
#define SLOTS        20u

typedef enum { SCN_SINGLE, SCN_DOUBLE, SCN_LEAVE, SCN_SILENT } scn_kind_t;

typedef struct {
    const char *name;
    scn_kind_t  kind;
    unsigned    nodes, joiners;
} scn_t;

static const scn_t SCENARIOS[] = {
    { "single", SCN_SINGLE, 2, 1 },
    { "double", SCN_DOUBLE, 3, 2 },
    { "leave",  SCN_LEAVE,  3, 1 },
    { "silent", SCN_SILENT, 3, 1 },
};

typedef struct {
    uint32_t cur_t;
    bool     have;
    uint16_t srcs[SN_MAX_NODES];
    unsigned n;
    uint32_t collisions[SN_MAX_NODES + 1u];   /* per node id: its requests that shared an entry slot with another */
    uint32_t backoffs[SN_MAX_NODES + 1u];     /* per node id: join_attempt lines, one back-off draw each */
} track_t;

static track_t g_trk;

/* Closes the entry slot being tracked: every sender in a slot with two or more requests collided. */
static void flush(track_t *k)
{
    if (k->have && k->n >= 2)
        for (unsigned i = 0; i < k->n; i++) k->collisions[k->srcs[i]]++;
    k->have = false;
    k->n = 0;
}

/* Called for every PDU sent: notes the senders of entry requests per slot. */
static void hook(void *ctx, uint32_t t, const uint8_t *pdu, size_t len)
{
    track_t *k = ctx;
    hh_pdu_t p;
    bool req = false;

    if (hh_pdu_decode(pdu, len, &p) != HH_OK || p.src > SN_MAX_NODES) return;
    for (unsigned i = 0; i < p.n_msg; i++)
        if (p.msg[i].proto == HH_PDU_PROTO_COMMAND && p.msg[i].len && p.msg[i].data[0] == HH_ENTRY_CMD_REQUEST) req = true;
    if (!req) return;
    if (k->have && t != k->cur_t) flush(k);
    k->cur_t = t;
    k->have = true;
    if (k->n < SN_MAX_NODES) k->srcs[k->n++] = p.src;
}

/* Log sink: counts the join_attempt lines per node and passes every line to stderr. */
static void sink(hh_log_level_t lvl, const char *line, void *ctx)
{
    const char *at;
    unsigned node;

    (void)lvl;
    (void)ctx;
    fprintf(stderr, "%s\n", line);
    if (strstr(line, "event=join_attempt") && (at = strstr(line, "node=")) && sscanf(at, "node=%u", &node) == 1 &&
        node <= SN_MAX_NODES)
        g_trk.backoffs[node]++;
}

/* Returns true if node `who` is no longer listed as a slot owner by the entry logic of `by`. */
static bool peer_gone(const slot_net_t *n, unsigned by, unsigned who)
{
    const hh_entry_t *e = sn_entry(n, by);
    for (unsigned i = 0; i < HH_ENTRY_PEERS_MAX; i++)
        if (e->peers[i].used && e->peers[i].src == who) return false;
    return true;
}

/* Runs the net to t_end, one ms at a time. */
static uint32_t advance(slot_net_t *n, uint32_t t, uint32_t t_end)
{
    for (; t < t_end; t++) {
        sn_set_time(n, t);
        sn_step(n);
    }
    return t;
}

/* Runs one scenario with one seed and prints its rows. Returns 0 on success. */
static int run(const scn_t *s, uint32_t seed)
{
    sn_config_t c;
    slot_net_t *n;
    unsigned first = s->nodes - s->joiners + 1u;
    uint32_t t, t_event = 0, watch_end, end_ms = 0, freed_ms = 0;
    unsigned aged_before[SN_MAX_NODES + 1u] = { 0 };
    long join_ms[SN_MAX_NODES + 1u] = { 0 };
    bool all_joined = false;

    memset(&g_trk, 0, sizeof g_trk);
    sn_config_default(&c, (uint16_t)s->nodes);
    c.slots_per_frame = SLOTS;
    c.seed = seed;
    c.hello_interval_ms = 0;
    c.tc_interval_ms = 0;
    c.entry_slots = 1ull << (SLOTS - 1u);
    c.joiners = s->joiners;
    c.pdu_hook = hook;
    c.hook_ctx = &g_trk;
    n = sn_create(&c);
    if (!n) return 1;
    sn_topology_mesh(n);
    hh_log_set_level(HH_LOG_INFO);
    hh_log_set_sink(sink, NULL);
    fprintf(stderr, "entry_run scenario=%s seed=%u\n", s->name, seed);

    /* All joiners start at 0, so they share the same contention window. */
    for (t = 0; t < RUN_LIMIT_MS && !all_joined; t++) {
        sn_set_time(n, t);
        if (t == 0)
            for (unsigned i = first; i <= s->nodes; i++)
                if (sn_join(n, i) != HH_OK) { sn_destroy(n); return 1; }
        sn_step(n);
        all_joined = true;
        for (unsigned i = first; i <= s->nodes; i++)
            if (!sn_entry(n, i)->st.joined) all_joined = false;
    }
    for (unsigned i = first; i <= s->nodes; i++) {   /* read before a reset clears the entry state */
        const hh_entry_t *e = sn_entry(n, i);
        join_ms[i] = e->st.joined ? (long)(e->st.t_joined - e->st.t_start) : -1;
    }
    if (all_joined && (s->kind == SCN_LEAVE || s->kind == SCN_SILENT)) {
        unsigned who = s->nodes;   /* the last joiner is the one that goes */

        t = advance(n, t, t + SETTLE_MS);
        t_event = t;
        for (unsigned i = 1; i < who; i++) aged_before[i] = sn_entry(n, i)->st.aged_out;
        if (s->kind == SCN_LEAVE) {
            if (sn_leave(n, who) != HH_OK) { sn_destroy(n); return 1; }
        } else if (sn_reset(n, who) != HH_OK) {
            sn_destroy(n);
            return 1;
        }
        for (watch_end = t + WATCH_MS; t < watch_end; t++) {
            bool done = true;
            sn_set_time(n, t);
            sn_step(n);
            if (s->kind == SCN_LEAVE && !end_ms && hh_entry_state(sn_entry(n, who)) == HH_ENTRY_OFF)
                end_ms = t - t_event;
            for (unsigned i = 1; i < who; i++) {
                if (s->kind == SCN_SILENT && sn_entry(n, i)->st.aged_out == aged_before[i]) done = false;
                if (!peer_gone(n, i, who)) done = false;
            }
            if (s->kind == SCN_SILENT && !end_ms) {
                bool aged = true;
                for (unsigned i = 1; i < who; i++)
                    if (sn_entry(n, i)->st.aged_out == aged_before[i]) aged = false;
                if (aged) end_ms = t - t_event;
            }
            if (done && (s->kind == SCN_SILENT || end_ms)) { freed_ms = t - t_event; break; }
        }
    }
    flush(&g_trk);

    for (unsigned i = first; i <= s->nodes; i++) {
        printf("%u,%u,%ld,%u,%u", seed, i, join_ms[i], g_trk.collisions[i], g_trk.backoffs[i]);
        if (s->kind == SCN_LEAVE || s->kind == SCN_SILENT) printf(",%ld,%ld", end_ms ? (long)end_ms : -1L,
                                                                    freed_ms ? (long)freed_ms : -1L);
        printf("\n");
    }
    hh_log_reset();
    sn_destroy(n);
    return all_joined ? 0 : 1;
}

/* Finds a scenario by name. */
static const scn_t *find(const char *name)
{
    for (unsigned i = 0; i < sizeof SCENARIOS / sizeof SCENARIOS[0]; i++)
        if (!strcmp(SCENARIOS[i].name, name)) return &SCENARIOS[i];
    return NULL;
}

/* Prints the CSV header or runs one scenario. */
int main(int argc, char **argv)
{
    const scn_t *s;

    if (argc == 3 && !strcmp(argv[1], "header") && (s = find(argv[2]))) {
        printf("seed,node,join_ms,collisions,backoff_count");
        if (s->kind == SCN_LEAVE) printf(",release_ms,freed_ms");
        if (s->kind == SCN_SILENT) printf(",age_out_ms,freed_ms");
        printf("\n");
        return 0;
    }
    if (argc == 3 && (s = find(argv[1]))) return run(s, (uint32_t)strtoul(argv[2], NULL, 10));
    fputs("usage: entry_scenarios header SCENARIO | entry_scenarios SCENARIO SEED\n"
          "scenarios: single double leave silent\n", stderr);
    return 2;
}
