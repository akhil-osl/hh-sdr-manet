#include "hhsdr/ring/mac_driver.h"

#include <string.h>

hh_status_t hh_ring_mac_init(hh_ring_mac_t *m, hh_ring_region_t *region, hh_slot_t *slot,
                             uint16_t lead_frames)
{
    if (!m || !region || !slot || lead_frames == 0) return HH_ERR_INVAL;
    if (!slot->cfg.logic_adds_crc) return HH_ERR_STATE;   /* ring frames carry no CRC-32 */
    memset(m, 0, sizeof *m);
    m->region = region;
    m->slot = slot;
    m->lead_frames = lead_frames;
    return HH_OK;
}

#define TRAILER_BYTES 2u

/* Turns the fixed-width mode on or off. */
hh_status_t hh_ring_mac_set_width(hh_ring_mac_t *m, uint16_t width)
{
    if (!m) return HH_ERR_INVAL;
    if (width != 0 && (width <= TRAILER_BYTES + 1 || width > m->region->tx.slot_size ||
                       width > m->region->rx.slot_size))
        return HH_ERR_INVAL;
    m->width = width;
    return HH_OK;
}

/* Ring class for a PDU: the most urgent class among its messages, control for
 * a PDU with none. Classes 0 to 4 are numbered alike in the PDU and the ring. */
static uint8_t class_of(const uint8_t *pdu, size_t len)
{
    hh_pdu_t p;
    uint8_t best = HH_RING_CLASS_CONTROL;
    bool any = false;

    if (hh_pdu_decode_nocrc(pdu, len, &p) != HH_OK) return HH_RING_CLASS_CONTROL;
    for (unsigned i = 0; i < p.n_msg; i++) {
        uint8_t c = p.msg[i].cls > HH_RING_CLASS_DATA ? HH_RING_CLASS_DATA : p.msg[i].cls;
        if (!any || c < best) best = c;
        any = true;
    }
    return best;
}

/* Scheduler transmit function: queues the PDU for the same slot of a later frame. */
bool hh_ring_mac_tx(void *ctx, const hh_slot_pos_t *pos, const uint8_t *pdu, size_t len)
{
    hh_ring_mac_t *m = ctx;
    hh_ring_view_t *tx;
    hh_ring_slot_t s;
    hh_ring_tx_desc_t d;
    uint32_t frame, super;

    if (!m || !pos || !pdu) return false;
    tx = &m->region->tx;
    if (len > (m->width ? (size_t)m->width - TRAILER_BYTES : tx->slot_size)) {
        m->st.tx_too_big++;
        return false;
    }
    if (hh_ring_produce_begin(tx, &s) != HH_OK) {
        m->st.tx_ring_full++;
        return false;
    }
    frame = (uint32_t)pos->frame + m->lead_frames;
    super = pos->superframe + frame / m->slot->cfg.frames_per_superframe;
    frame %= m->slot->cfg.frames_per_superframe;

    memcpy(s.frame, pdu, len);
    if (m->width) {
        memset(s.frame + len, 0, m->width - len);
        s.frame[m->width - 2] = (uint8_t)(len & 0xFF);
        s.frame[m->width - 1] = (uint8_t)(len >> 8);
    }
    memset(&d, 0, sizeof d);
    d.length = m->width ? m->width : (uint16_t)len;
    d.traffic_class = class_of(pdu, len);
    d.target_superframe = super;
    d.target_frame = (uint16_t)frame;
    d.target_slot = pos->slot;
    hh_ring_tx_desc_write(s.desc, &d);
    hh_ring_produce_commit(tx, &s, 0);
    m->st.tx_frames++;
    return true;
}

/* Position for a received frame. With a valid receive slot: superframe and slot from the descriptor,
 * the frame inside the superframe from the clock, because the descriptor has none. Without it: the
 * whole position from this radio's clock, marked slot_unknown. */
static void rx_pos(const hh_slot_t *s, const hh_ring_rx_desc_t *d, hh_slot_pos_t *pos)
{
    const hh_slot_config_t *c = &s->cfg;
    uint64_t per_frame = c->slots_per_frame;
    uint64_t per_super = per_frame * c->frames_per_superframe;
    hh_time_ms_t now = hh_now(s->clock);
    uint64_t abs_now = now >= c->epoch_ms ? (now - c->epoch_ms) / c->slot_ms : 0;

    if (!(d->metric_flags & HH_RING_M_SLOT_VALID)) {
        pos->abs_slot = abs_now;
        pos->superframe = (uint32_t)(abs_now / per_super);
        pos->frame = (uint16_t)((abs_now % per_super) / per_frame);
        pos->slot = (uint16_t)(abs_now % per_frame);
        pos->slot_unknown = true;
        return;
    }
    pos->slot_unknown = false;
    pos->superframe = d->superframe;
    pos->slot = d->slot_in_frame;
    pos->frame = (uint16_t)((abs_now % per_super) / per_frame);
    pos->abs_slot = (uint64_t)d->superframe * per_super + (uint64_t)pos->frame * per_frame + d->slot_in_frame;
}

/* Drains the RX ring into the scheduler. */
uint32_t hh_ring_mac_poll(hh_ring_mac_t *m)
{
    hh_ring_view_t *rx;
    hh_ring_slot_t s;
    uint32_t n = 0;

    if (!m) return 0;
    rx = &m->region->rx;
    while (hh_ring_consume_peek(rx, &s) == HH_OK) {
        hh_ring_rx_desc_t d;
        hh_slot_pos_t pos;

        hh_ring_rx_desc_read(s.desc, &d);
        if (d.length > s.cap) {
            m->st.rx_bad_descriptor++;
        } else if (!(d.flags & HH_RING_RX_CRC_OK)) {
            m->st.rx_crc_bad++;
        } else {
            size_t len = d.length;
            if (m->width) {
                len = d.length == m->width
                          ? (size_t)s.frame[m->width - 2] | ((size_t)s.frame[m->width - 1] << 8)
                          : (size_t)m->width;
                if (d.length != m->width || len > (size_t)m->width - TRAILER_BYTES) {
                    m->st.rx_bad_width++;
                    hh_ring_consume_release(rx, &s, 0);
                    continue;
                }
            }
            rx_pos(m->slot, &d, &pos);
            if (!(d.metric_flags & HH_RING_M_SLOT_VALID)) m->st.rx_slot_unknown++;
            if (d.slot_in_frame < 64u) m->st.rx_slot_seen |= 1ull << d.slot_in_frame;
            m->st.rx_slot_last = d.slot_in_frame;
            m->st.rx_super_last = d.superframe;
            hh_slot_receive(m->slot, &pos, s.frame, len);
            m->st.rx_frames++;
            n++;
        }
        hh_ring_consume_release(rx, &s, 0);
    }
    return n;
}
