/*
 * Node status snapshot: the text hh-node writes for the host, and the atomic
 * file write. Links the snapshot module and the MAC only. No sleeps.
 */
#include "node_status.h"
#include "hh_test.h"
#include <stdio.h>
#include <string.h>

#define SELF 7u

static hh_mac_t mac;   /* large, so not on the stack */
static hh_time_ms_t vnow(void *ctx) { (void)ctx; return 1000; }
static const hh_clock_t vclock = { vnow, NULL };

/* Starts an open MAC for node SELF with no neighbours. */
static void start_mac(void)
{
    hh_mac_config_t cfg;

    hh_mac_config_default(&cfg, SELF, &vclock);
    cfg.report_period_sf = 0;
    HH_ASSERT(hh_mac_init(&mac, &cfg) == HH_MAC_OK);
    HH_ASSERT(hh_mac_open(&mac) == HH_MAC_OK);
}

/* The header line is always there and names the node, the net and the sequence. */
static void test_header_without_neighbours(void)
{
    char buf[512];
    size_t n;

    start_mac();
    n = hh_node_status_format(buf, sizeof buf, &mac, SELF, 3, 41);
    HH_ASSERT(n > 0);
    HH_ASSERT(strstr(buf, "seq=41 ") == buf);
    HH_ASSERT(strstr(buf, "node=7 air=7 net=3\n") != NULL);
    HH_ASSERT(strstr(buf, "neighbour") == NULL);
}

/* A heard neighbour gets one line with its counters and every valid bit clear. */
static void test_neighbour_line(void)
{
    char buf[1024];

    start_mac();
    hh_mac_on_heard(&mac, 2, 55);
    hh_mac_on_heard(&mac, 2, 56);
    HH_ASSERT(hh_node_status_format(buf, sizeof buf, &mac, SELF, 1, 0) > 0);
    HH_ASSERT(strstr(buf, "neighbour air=2 node=2 heard_sf=56 rx=2 flags=0x0000 ") != NULL);
}

/* Two neighbours give two lines. */
static void test_two_neighbours(void)
{
    char buf[1024];
    const char *p;
    int lines = 0;

    start_mac();
    hh_mac_on_heard(&mac, 2, 1);
    hh_mac_on_heard(&mac, 9, 1);
    HH_ASSERT(hh_node_status_format(buf, sizeof buf, &mac, SELF, 1, 0) > 0);
    for (p = buf; (p = strstr(p, "neighbour ")) != NULL; p++) lines++;
    HH_ASSERT_EQ_INT(lines, 2);
}

/* A buffer that is too small returns 0 and never overruns. */
static void test_too_small_buffer(void)
{
    char buf[20];

    start_mac();
    HH_ASSERT_EQ_INT((int)hh_node_status_format(buf, sizeof buf, &mac, SELF, 1, 0), 0);
    HH_ASSERT_EQ_INT((int)hh_node_status_format(NULL, 10, &mac, SELF, 1, 0), 0);
}

/* The file is written whole and a rewrite replaces it, leaving no .tmp file behind. */
static void test_write_replaces_file(void)
{
    const char *path = "test_node_status.out";
    char tmp[64], back[64] = {0};
    FILE *f;

    HH_ASSERT_OK(hh_node_status_write(path, "seq=1\n", 6));
    HH_ASSERT_OK(hh_node_status_write(path, "seq=2\n", 6));
    f = fopen(path, "r");
    HH_ASSERT(f != NULL);
    HH_ASSERT(fread(back, 1, sizeof back - 1, f) == 6);
    fclose(f);
    HH_ASSERT_EQ_STR(back, "seq=2\n");
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    HH_ASSERT(fopen(tmp, "r") == NULL);
    remove(path);
}

/* An unwritable directory is an I/O error, and a missing path is invalid. */
static void test_write_errors(void)
{
    HH_ASSERT_ERR(hh_node_status_write("/nonexistent-dir/x", "a", 1), HH_ERR_IO);
    HH_ASSERT_ERR(hh_node_status_write(NULL, "a", 1), HH_ERR_INVAL);
}

HH_TEST_MAIN_BEGIN("node_status")
    HH_RUN(test_header_without_neighbours);
    HH_RUN(test_neighbour_line);
    HH_RUN(test_two_neighbours);
    HH_RUN(test_too_small_buffer);
    HH_RUN(test_write_replaces_file);
    HH_RUN(test_write_errors);
HH_TEST_MAIN_END()
