/*
 * Group send (unicast copy per node): one copy of a message is queued for every
 * node in the peer table except the sender. Nothing is sent or waited for, so
 * the tests need no peer processes and no sleeping. The per-copy log lines are
 * the observable result besides the returned counts.
 */
#include "hh_test.h"
#include <stdlib.h>
#include "hhsdr/core/log.h"
#include "hhsdr/dataterm/dataterm.h"

static hh_dt_t       g_dt;
static hh_dt_peers_t g_peers;
static int           g_copies;      /* event=group_copy lines */
static int           g_failed;      /* event=group_copy_failed lines */
static char          g_last_failed[160];
static char          g_to[HH_DT_MAX_PEERS];   /* destinations seen in copy lines */

/* Counts the group copy log lines and keeps the destination of each. */
static void capture(hh_log_level_t lvl, const char *line, void *ctx)
{
    (void)lvl; (void)ctx;
    if (strstr(line, "event=group_copy_failed")) {
        g_failed++;
        snprintf(g_last_failed, sizeof g_last_failed, "%s", line);
    } else if (strstr(line, "event=group_copy ")) {
        const char *t = strstr(line, " to=");
        if (t && g_copies < HH_DT_MAX_PEERS) g_to[g_copies] = (char)atoi(t + 4);
        g_copies++;
    }
}

/* Opens the sender with the given peer node ids, all on one dummy address. */
static void setup(const unsigned *nodes, int n)
{
    hh_dt_config_t cfg;
    hh_dt_config_default(&cfg);
    g_copies = g_failed = 0;
    g_last_failed[0] = '\0';
    memset(g_to, 0, sizeof g_to);
    hh_dt_peers_init(&g_peers);
    for (int i = 0; i < n; i++) HH_ASSERT_OK(hh_dt_peers_add(&g_peers, nodes[i], "127.0.0.1", 5999));
    HH_ASSERT_OK(hh_dt_open(&g_dt, "127.0.0.1", 0, 0, &cfg, &g_peers));
}

static hh_status_t group(hh_node_id_t self, hh_dt_group_result_t *r)
{
    return hh_dt_group_send(&g_dt, self, HH_DT_CLASS_DATA, (const uint8_t *)"hi", 2, r);
}

static void test_no_peer(void)
{
    hh_dt_group_result_t r;
    setup(NULL, 0);
    HH_ASSERT_ERR(group(1, &r), HH_ERR_NOTFOUND);
    HH_ASSERT_EQ_INT(r.queued, 0);
    HH_ASSERT_EQ_INT(r.failed, 0);
    HH_ASSERT_EQ_INT(r.group_id, 0);
    HH_ASSERT_EQ_INT(g_dt.pend_n[HH_DT_CLASS_DATA], 0);
    hh_dt_close(&g_dt);
}

static void test_one_peer(void)
{
    hh_dt_group_result_t r;
    const unsigned nodes[] = { 2 };
    setup(nodes, 1);
    HH_ASSERT_OK(group(1, &r));
    HH_ASSERT_EQ_INT(r.queued, 1);
    HH_ASSERT_EQ_INT(r.failed, 0);
    HH_ASSERT_EQ_INT(r.group_id, 1);
    HH_ASSERT_EQ_INT(g_copies, 1);
    HH_ASSERT_EQ_INT(g_to[0], 2);
    HH_ASSERT_EQ_INT(g_dt.pend_n[HH_DT_CLASS_DATA], 1);
    hh_dt_close(&g_dt);
}

static void test_two_peers_and_group_ids(void)
{
    hh_dt_group_result_t r;
    const unsigned nodes[] = { 2, 3 };
    setup(nodes, 2);
    HH_ASSERT_OK(group(1, &r));
    HH_ASSERT_EQ_INT(r.queued, 2);
    HH_ASSERT_EQ_INT(r.failed, 0);
    HH_ASSERT_EQ_INT(r.group_id, 1);
    HH_ASSERT_EQ_INT(g_copies, 2);
    HH_ASSERT(g_to[0] != g_to[1]);
    HH_ASSERT_EQ_INT(g_dt.pend_n[HH_DT_CLASS_DATA], 2);
    HH_ASSERT_OK(group(1, &r));
    HH_ASSERT_EQ_INT(r.group_id, 2);      /* a new message, a new group id */
    hh_dt_close(&g_dt);
}

static void test_sender_is_excluded(void)
{
    hh_dt_group_result_t r;
    const unsigned nodes[] = { 1, 2, 3 };
    setup(nodes, 3);
    HH_ASSERT_OK(group(1, &r));
    HH_ASSERT_EQ_INT(r.queued, 2);
    for (int i = 0; i < g_copies; i++) HH_ASSERT(g_to[i] != 1);
    hh_dt_close(&g_dt);
    /* A table holding only the sender has nobody to send to. */
    const unsigned only[] = { 1 };
    setup(only, 1);
    HH_ASSERT_ERR(group(1, &r), HH_ERR_NOTFOUND);
    HH_ASSERT_EQ_INT(g_copies, 0);
    hh_dt_close(&g_dt);
}

static void test_a_failed_copy_does_not_stop_the_others(void)
{
    hh_dt_group_result_t r;
    const unsigned nodes[] = { 2, 3, 4 };
    setup(nodes, 3);
    /* Leave room for one more message in the data class: the first copy fits,
     * the next two are refused, and both refusals are still tried. */
    for (unsigned i = 0; i < HH_DT_PENDING_LEN - 1; i++)
        HH_ASSERT_OK(hh_dt_send_class(&g_dt, 2, HH_DT_CLASS_DATA, (const uint8_t *)"x", 1));
    HH_ASSERT_ERR(group(1, &r), HH_ERR_AGAIN);
    HH_ASSERT_EQ_INT(r.queued, 1);
    HH_ASSERT_EQ_INT(r.failed, 2);
    HH_ASSERT_EQ_INT(g_copies, 1);
    HH_ASSERT_EQ_INT(g_failed, 2);
    HH_ASSERT(strstr(g_last_failed, "to=") && strstr(g_last_failed, "status="));
    HH_ASSERT_EQ_INT(hh_dt_counters(&g_dt)->tx_pending_full, 2);
    hh_dt_close(&g_dt);
}

static void test_bad_arguments_attempt_nothing(void)
{
    hh_dt_group_result_t r;
    const unsigned nodes[] = { 2, 3 };
    uint8_t big[HH_DT_PAYLOAD_MAX];
    setup(nodes, 2);
    memset(big, 'x', sizeof big);
    HH_ASSERT_ERR(hh_dt_group_send(&g_dt, 1, HH_DT_CLASS_DATA, big, g_dt.cfg.max_payload + 1u, &r),
                  HH_ERR_INVAL);
    HH_ASSERT_ERR(hh_dt_group_send(&g_dt, 1, HH_DT_CLASS_SIGNAL, big, 2, &r), HH_ERR_INVAL);
    HH_ASSERT_ERR(hh_dt_group_send(&g_dt, 1, HH_DT_CLASS_DATA, big, 2, NULL), HH_ERR_INVAL);
    HH_ASSERT_EQ_INT(r.queued + r.failed, 0);
    HH_ASSERT_EQ_INT(g_dt.pend_n[HH_DT_CLASS_DATA], 0);
    hh_dt_close(&g_dt);
}

HH_TEST_MAIN_BEGIN("dataterm group send (unicast copy per node)")
    hh_log_set_sink(capture, NULL);
    hh_log_set_level(HH_LOG_INFO);
    HH_RUN(test_no_peer);
    HH_RUN(test_one_peer);
    HH_RUN(test_two_peers_and_group_ids);
    HH_RUN(test_sender_is_excluded);
    HH_RUN(test_a_failed_copy_does_not_stop_the_others);
    HH_RUN(test_bad_arguments_attempt_nothing);
    hh_log_reset();
HH_TEST_MAIN_END()
