/*
 * MAC side of the rings: the scheduler's PDUs go into the TX ring with the
 * right target and class, and frames from the RX ring reach the scheduler.
 * Two nodes joined by the fake PL. Virtual clock, no sleeps.
 */
#include "hhsdr/ring/mac_driver.h"
#include "hhsdr/core/log.h"
#include "hhsdr/mac/entry.h"
#include "fake_pl.h"
#include "hh_test.h"
#include <stdalign.h>
#include <string.h>

#define NET   0x0010u
#define A     1u
#define B     2u
#define EPOCH 1000u
#define SLOT_SIZE 256u
#define FRAME_MS  20u   /* 20 slots of 1 ms */

typedef struct {
    alignas(32) uint8_t mem[65536];
    hh_ring_region_t    region;
    hh_mac_t            mac;
    hh_slot_t           slot;
    hh_ring_mac_t       drv;
    fake_pl_t           pl;
    hh_mac_rx_frame_t   got[8];
    int                 n_got;
} node_t;

static node_t na, nb;
static hh_time_ms_t t_now;

/* Virtual clock callback. */
static hh_time_ms_t vnow(void *ctx) { (void)ctx; return t_now; }
static const hh_clock_t vclock = { vnow, NULL };

/* Network layer receive callback: records delivered frames. */
static bool receiver(void *ctx, const hh_mac_indication_t *ind)
{
    node_t *n = ctx;
    if (ind->type == HH_MAC_IND_FRAME && n->n_got < 8) n->got[n->n_got++] = *ind->frame;
    return true;
}

/* Brings up one node on its own ring region. ring_slots sets both ring sizes. */
static void setup(node_t *n, hh_node_id_t id, uint64_t own, uint32_t ring_slots)
{
    hh_mac_config_t mc;
    hh_slot_config_t sc;

    memset(n, 0, sizeof *n);
    hh_mac_config_default(&mc, id, &vclock);
    mc.receive = receiver;
    mc.receive_ctx = n;
    mc.report_period_sf = 0;
    hh_mac_init(&n->mac, &mc);
    hh_mac_open(&n->mac);
    hh_mac_set_state(&n->mac, HH_MAC_STEADY);

    HH_ASSERT_OK(hh_ring_region_init(n->mem, hh_ring_region_size(ring_slots, ring_slots, SLOT_SIZE), ring_slots, ring_slots, SLOT_SIZE));
    HH_ASSERT_OK(hh_ring_region_attach(&n->region, n->mem, hh_ring_region_size(ring_slots, ring_slots, SLOT_SIZE)));
    hh_slot_config_default(&sc, id, NET);
    sc.own_slots = own;
    sc.capacity = 128;
    sc.epoch_ms = EPOCH;
    sc.logic_adds_crc = true;                         /* the PL owns the CRC-32 */
    HH_ASSERT_OK(hh_slot_init(&n->slot, &sc, &vclock, &n->mac, hh_ring_mac_tx, &n->drv));
    HH_ASSERT_OK(hh_ring_mac_init(&n->drv, &n->region, &n->slot, 1));
    fake_pl_init(&n->pl);
}

/* Starts a test: quiet log, clock at the epoch, both nodes up. */
static void reset(uint32_t ring_slots)
{
    hh_log_set_level(HH_LOG_ERROR);
    t_now = EPOCH;
    setup(&na, A, 1u << 0, ring_slots);
    setup(&nb, B, 1u << 1, ring_slots);
}

/* Polls the scheduler once per ms for ms milliseconds. */
static void run_ms(node_t *n, unsigned ms)
{
    for (unsigned i = 0; i < ms; i++) {
        hh_slot_poll(&n->slot);
        t_now++;
    }
}

/* Reads the oldest TX descriptor without taking it. */
static hh_status_t peek_tx(node_t *n, hh_ring_tx_desc_t *d)
{
    hh_ring_slot_t s;
    hh_status_t st = hh_ring_consume_peek(&n->region.tx, &s);
    if (st == HH_OK) hh_ring_tx_desc_read(s.desc, d);
    return st;
}

/* A PDU built in frame 0 is targeted at the same slot of frame 1, with its class and length. */
static void test_tx_descriptor(void)
{
    uint8_t pay[20];
    hh_ring_tx_desc_t d;
    hh_ring_slot_t s;
    hh_pdu_t p;

    reset(16);
    memset(pay, 0x5A, sizeof pay);
    HH_ASSERT_EQ_INT(hh_mac_send(&na.mac, HH_FRAME_DATA, HH_MAC_CLASS_DATA, B, 0, pay, sizeof pay), HH_MAC_ACCEPTED);
    run_ms(&na, 1);

    HH_ASSERT_OK(peek_tx(&na, &d));
    HH_ASSERT_EQ_INT(d.target_superframe, 0);
    HH_ASSERT_EQ_INT(d.target_frame, 1);
    HH_ASSERT_EQ_INT(d.target_slot, 0);
    HH_ASSERT_EQ_INT(d.traffic_class, HH_RING_CLASS_DATA);
    HH_ASSERT_EQ_INT(na.drv.st.tx_frames, 1);

    hh_ring_consume_peek(&na.region.tx, &s);
    HH_ASSERT_OK(hh_pdu_decode_nocrc(s.frame, d.length, &p));   /* no CRC-32 in the ring */
    HH_ASSERT_ERR(hh_pdu_decode(s.frame, d.length, &p), HH_ERR_INVAL);
    HH_ASSERT_EQ_INT(p.n_msg, 1);
    HH_ASSERT_EQ_INT(p.msg[0].len, 20);
}

/* The most urgent class among the messages is the ring class; an empty PDU is control. */
static void test_class_is_most_urgent(void)
{
    uint8_t pay[8] = {1};
    hh_ring_tx_desc_t d;
    hh_ring_slot_t s;

    reset(16);
    run_ms(&na, 1);                                  /* nothing queued */
    HH_ASSERT_OK(peek_tx(&na, &d));
    HH_ASSERT_EQ_INT(d.traffic_class, HH_RING_CLASS_CONTROL);
    hh_ring_consume_peek(&na.region.tx, &s);
    hh_ring_consume_release(&na.region.tx, &s, 0);

    run_ms(&na, FRAME_MS - 1);                       /* to the next own slot */
    hh_mac_send(&na.mac, HH_FRAME_DATA, HH_MAC_CLASS_DATA, B, 0, pay, sizeof pay);
    hh_mac_send(&na.mac, HH_FRAME_DATA, HH_MAC_CLASS_EMERGENCY, B, 0, pay, sizeof pay);
    run_ms(&na, 1);
    HH_ASSERT_OK(peek_tx(&na, &d));
    HH_ASSERT_EQ_INT(d.traffic_class, HH_RING_CLASS_EMERGENCY);
}

/* A PDU built in the last frame of a superframe is targeted at frame 0 of the next. */
static void test_target_wraps_superframe(void)
{
    hh_ring_tx_desc_t d;
    hh_ring_slot_t s;

    reset(64);
    run_ms(&na, 49 * FRAME_MS + 1);                  /* own slot of frame 49 is the last */
    for (int i = 0; i < 49; i++) {                   /* take frames 0 to 48 */
        hh_ring_consume_peek(&na.region.tx, &s);
        hh_ring_consume_release(&na.region.tx, &s, 0);
    }
    HH_ASSERT_OK(peek_tx(&na, &d));
    HH_ASSERT_EQ_INT(d.target_superframe, 1);
    HH_ASSERT_EQ_INT(d.target_frame, 0);
    HH_ASSERT_EQ_INT(d.target_slot, 0);
}

/* A full TX ring refuses the PDU, and the scheduler counts the failure. */
static void test_tx_ring_full(void)
{
    reset(4);
    run_ms(&na, 5 * FRAME_MS);                       /* five own slots, four places */
    HH_ASSERT_EQ_INT(na.drv.st.tx_frames, 4);
    HH_ASSERT_EQ_INT(na.drv.st.tx_ring_full, 1);
    HH_ASSERT_EQ_INT(na.slot.st.tx_failed, 1);
}

/* A frame goes node A, TX ring, fake PL pull, air, node B RX ring, node B network layer. */
static void test_end_to_end(void)
{
    uint8_t pay[20];
    uint16_t own = 0;
    fake_pl_sent_t out;
    hh_ring_tx_desc_t d;
    hh_ring_rx_desc_t meta = { .slot_in_frame = 0, .superframe = 0 };

    reset(16);
    for (unsigned i = 0; i < sizeof pay; i++) pay[i] = (uint8_t)(0xC0 + i);
    hh_mac_send(&na.mac, HH_FRAME_DATA, HH_MAC_CLASS_DATA, B, 0, pay, sizeof pay);
    run_ms(&na, 1);

    HH_ASSERT_OK(peek_tx(&na, &d));
    HH_ASSERT_OK(fake_pl_transmit(&na.pl, &na.region, 0, 1, &own, 1, &out));
    HH_ASSERT_EQ_INT(out.control_only, 0);
    HH_ASSERT_EQ_INT(out.length, d.length + HH_PDU_CRC_LEN);      /* the PL added the CRC-32 */
    HH_ASSERT_EQ_INT(na.pl.servant.frames_returned, 1);

    t_now = EPOCH + FRAME_MS;                        /* B hears it in frame 1, slot 0 */
    HH_ASSERT_OK(fake_pl_receive(&nb.pl, &nb.region, out.bytes, out.length, &meta));
    HH_ASSERT_EQ_INT(hh_ring_mac_poll(&nb.drv), 1);
    HH_ASSERT_EQ_INT(nb.n_got, 1);
    HH_ASSERT_EQ_INT(nb.got[0].src, A);
    HH_ASSERT_EQ_INT(nb.got[0].len, sizeof pay);
    HH_ASSERT(memcmp(nb.got[0].payload, pay, sizeof pay) == 0);
    HH_ASSERT_EQ_INT(hh_ring_view_used(&nb.region.rx), 0);
}

/* A frame marked bad by the PL, or longer than the slot, is dropped and counted. */
static void test_rx_drops(void)
{
    hh_ring_slot_t s;
    hh_ring_rx_desc_t d = { .slot_in_frame = 0, .superframe = 0, .length = 10 };

    reset(16);
    hh_ring_produce_begin(&nb.region.rx, &s);        /* CRC flag clear */
    hh_ring_rx_desc_write(s.desc, &d);
    hh_ring_produce_commit(&nb.region.rx, &s, 0);

    hh_ring_produce_begin(&nb.region.rx, &s);        /* length over the slot */
    d.length = SLOT_SIZE + 1;
    hh_ring_rx_desc_write(s.desc, &d);
    hh_ring_produce_commit(&nb.region.rx, &s, HH_RING_RX_CRC_OK);

    HH_ASSERT_EQ_INT(hh_ring_mac_poll(&nb.drv), 0);
    HH_ASSERT_EQ_INT(nb.drv.st.rx_crc_bad, 1);
    HH_ASSERT_EQ_INT(nb.drv.st.rx_bad_descriptor, 1);
    HH_ASSERT_EQ_INT(nb.n_got, 0);
    HH_ASSERT_EQ_INT(hh_ring_view_used(&nb.region.rx), 0);
}

/* Fixed-width mode: the ring frame is the PDU, zeros, and the PDU length in the last two bytes. */
static void test_fixed_width(void)
{
    enum { W = 100 };
    uint8_t pay[20], pdu[W - 1];
    uint16_t own = 0;
    fake_pl_sent_t out;
    hh_ring_tx_desc_t d;
    hh_ring_slot_t s;
    hh_slot_pos_t pos = { 0 };
    hh_ring_rx_desc_t meta = { .slot_in_frame = 0, .superframe = 0 };

    reset(16);
    HH_ASSERT_ERR(hh_ring_mac_set_width(NULL, W), HH_ERR_INVAL);
    HH_ASSERT_ERR(hh_ring_mac_set_width(&na.drv, 3), HH_ERR_INVAL);
    HH_ASSERT_ERR(hh_ring_mac_set_width(&na.drv, SLOT_SIZE + 1), HH_ERR_INVAL);
    HH_ASSERT_OK(hh_ring_mac_set_width(&na.drv, W));
    HH_ASSERT_OK(hh_ring_mac_set_width(&nb.drv, W));
    na.slot.cfg.capacity = W - 2;

    for (unsigned i = 0; i < sizeof pay; i++) pay[i] = (uint8_t)(0xC0 + i);
    hh_mac_send(&na.mac, HH_FRAME_DATA, HH_MAC_CLASS_DATA, B, 0, pay, sizeof pay);
    run_ms(&na, 1);

    HH_ASSERT_OK(peek_tx(&na, &d));
    HH_ASSERT_EQ_INT(d.length, W);                              /* always the full width */
    HH_ASSERT_EQ_INT(d.traffic_class, HH_RING_CLASS_DATA);
    hh_ring_consume_peek(&na.region.tx, &s);
    unsigned plen = s.frame[W - 2] | (s.frame[W - 1] << 8);
    HH_ASSERT(plen > sizeof pay && plen <= W - 2);
    HH_ASSERT_EQ_INT(s.frame[plen], 0);                         /* zeros between PDU and trailer */
    HH_ASSERT_EQ_INT(s.frame[W - 3], 0);

    HH_ASSERT_OK(fake_pl_transmit(&na.pl, &na.region, 0, 1, &own, 1, &out));
    t_now = EPOCH + FRAME_MS;
    HH_ASSERT_OK(fake_pl_receive(&nb.pl, &nb.region, out.bytes, out.length, &meta));
    HH_ASSERT_EQ_INT(hh_ring_mac_poll(&nb.drv), 1);
    HH_ASSERT_EQ_INT(nb.n_got, 1);
    HH_ASSERT_EQ_INT(nb.got[0].len, sizeof pay);
    HH_ASSERT(memcmp(nb.got[0].payload, pay, sizeof pay) == 0);

    /* A PDU over width - 2 is refused. */
    memset(pdu, 0, sizeof pdu);
    HH_ASSERT(!hh_ring_mac_tx(&na.drv, &pos, pdu, W - 1));
    HH_ASSERT_EQ_INT(na.drv.st.tx_too_big, 1);

    /* A frame of another width, and a trailer longer than the frame, are dropped and counted. */
    hh_ring_produce_begin(&nb.region.rx, &s);
    meta.length = W - 4;
    hh_ring_rx_desc_write(s.desc, &meta);
    hh_ring_produce_commit(&nb.region.rx, &s, HH_RING_RX_CRC_OK);
    hh_ring_produce_begin(&nb.region.rx, &s);
    memset(s.frame, 0, W);
    s.frame[W - 2] = W - 1;                                     /* length W - 1 does not fit */
    meta.length = W;
    hh_ring_rx_desc_write(s.desc, &meta);
    hh_ring_produce_commit(&nb.region.rx, &s, HH_RING_RX_CRC_OK);
    HH_ASSERT_EQ_INT(hh_ring_mac_poll(&nb.drv), 0);
    HH_ASSERT_EQ_INT(nb.drv.st.rx_bad_width, 2);
    HH_ASSERT_EQ_INT(hh_ring_view_used(&nb.region.rx), 0);
}

/* Join request vector D (MAC frame specification v2 part 6), as it is on the air with its CRC-32. The fake PL
 * checks and strips the CRC the way the real PL does, so the MAC sees the PDU without it. */
static const uint8_t req_pdu[] = {
    0x41, 0xA8, 0x01, 0x10, 0x00, 0xFF, 0xFF, 0x03, 0x00, 0x14, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x20, 0xFF, 0xFF, 0x0B, 0x00, 0x01, 0xE7, 0x91, 0x3C, 0x5A, 0x01, 0x01, 0x03, 0xDE, 0xFD,
    0x0F, 0xE2, 0x55, 0x5B, 0x6A };

/* A join request comes through the RX ring into a member's entry logic. What the descriptor says about the
 * receive slot decides: flag clear = unknown, taken; flag set and an entry slot, taken; flag set and another
 * slot, refused. The old behaviour (zeros read as slot 0) is the flag set with slot 0. */
static void test_request_receive_slot(void)
{
    enum { ENTRY = 19 };
    hh_slot_config_t sc;
    hh_entry_t e;
    hh_entry_params_t ep;
    hh_ring_rx_desc_t meta;

    reset(16);
    sc = na.slot.cfg;
    sc.entry_slots = 1ull << ENTRY;
    HH_ASSERT_OK(hh_slot_init(&na.slot, &sc, &vclock, &na.mac, hh_ring_mac_tx, &na.drv));
    HH_ASSERT_OK(hh_ring_mac_init(&na.drv, &na.region, &na.slot, 1));
    hh_entry_params_default(&ep);
    ep.n_found = 0;
    HH_ASSERT_OK(hh_entry_init(&e, &ep, &sc, 1));
    HH_ASSERT_OK(hh_slot_attach_entry(&na.slot, &e));
    t_now = EPOCH + 7;                                           /* this MAC's own clock is in slot 7 */

    memset(&meta, 0, sizeof meta);                               /* 1. unknown: flag clear, zeros */
    HH_ASSERT_OK(fake_pl_receive(&na.pl, &na.region, req_pdu, sizeof req_pdu, &meta));
    HH_ASSERT_EQ_INT(hh_ring_mac_poll(&na.drv), 1);
    HH_ASSERT_EQ_INT((int)na.slot.st.rx_bad, 0);
    HH_ASSERT_EQ_INT((int)e.st.requests_rx, 1);
    HH_ASSERT_EQ_INT((int)e.st.wrong_slot, 0);

    meta.metric_flags = HH_RING_M_SLOT_VALID;                    /* 2. known slot 7: not an entry slot */
    meta.slot_in_frame = 7;
    HH_ASSERT_OK(fake_pl_receive(&na.pl, &na.region, req_pdu, sizeof req_pdu, &meta));
    HH_ASSERT_EQ_INT(hh_ring_mac_poll(&na.drv), 1);
    HH_ASSERT_EQ_INT((int)e.st.wrong_slot, 1);
    HH_ASSERT_EQ_INT((int)e.st.requests_rx, 1);

    meta.slot_in_frame = 0;                                      /* 3. the old board behaviour: zeros presented as slot 0 */
    HH_ASSERT_OK(fake_pl_receive(&na.pl, &na.region, req_pdu, sizeof req_pdu, &meta));
    HH_ASSERT_EQ_INT(hh_ring_mac_poll(&na.drv), 1);
    HH_ASSERT_EQ_INT((int)e.st.wrong_slot, 2);                   /* refused: this is the reported failure */
    HH_ASSERT_EQ_INT((int)e.st.requests_rx, 1);

    meta.slot_in_frame = ENTRY;                                  /* 4. known entry slot */
    HH_ASSERT_OK(fake_pl_receive(&na.pl, &na.region, req_pdu, sizeof req_pdu, &meta));
    HH_ASSERT_EQ_INT(hh_ring_mac_poll(&na.drv), 1);
    HH_ASSERT_EQ_INT((int)e.st.requests_rx, 2);
    HH_ASSERT_EQ_INT((int)e.st.wrong_slot, 2);
}

/* Bad arguments are refused. */
static void test_args(void)
{
    hh_ring_mac_t m;
    reset(16);
    HH_ASSERT_ERR(hh_ring_mac_init(&m, NULL, &na.slot, 1), HH_ERR_INVAL);
    HH_ASSERT_ERR(hh_ring_mac_init(&m, &na.region, NULL, 1), HH_ERR_INVAL);
    HH_ASSERT_ERR(hh_ring_mac_init(&m, &na.region, &na.slot, 0), HH_ERR_INVAL);
    na.slot.cfg.logic_adds_crc = false;                          /* a scheduler that writes the CRC-32 */
    HH_ASSERT_ERR(hh_ring_mac_init(&m, &na.region, &na.slot, 1), HH_ERR_STATE);
    na.slot.cfg.logic_adds_crc = true;
    HH_ASSERT_EQ_INT(hh_ring_mac_poll(NULL), 0);
}

HH_TEST_MAIN_BEGIN("ring_mac")
    HH_RUN(test_tx_descriptor);
    HH_RUN(test_class_is_most_urgent);
    HH_RUN(test_target_wraps_superframe);
    HH_RUN(test_tx_ring_full);
    HH_RUN(test_end_to_end);
    HH_RUN(test_rx_drops);
    HH_RUN(test_fixed_width);
    HH_RUN(test_request_receive_slot);
    HH_RUN(test_args);
HH_TEST_MAIN_END()
