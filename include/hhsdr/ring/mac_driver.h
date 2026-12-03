/*
 * MAC side of the frame rings. Sits between the slot scheduler and the ring
 * region: the scheduler's transmit function writes each PDU into the TX ring
 * with a descriptor, and the receive side drains the RX ring into the scheduler.
 *
 * The PL pulls the TX frames of a TDMA frame ahead of time, so a PDU is
 * targeted lead_frames TDMA frames after the slot the scheduler built it in.
 * Single-threaded, no allocation. No ORB and no hardware access here.
 */
#ifndef HHSDR_RING_MAC_DRIVER_H
#define HHSDR_RING_MAC_DRIVER_H

#include "hhsdr/mac/slot.h"
#include "hhsdr/ring/ring.h"

typedef struct {
    uint64_t tx_frames;        /* PDUs written to the TX ring */
    uint64_t tx_ring_full;     /* PDU refused, ring full */
    uint64_t tx_too_big;       /* PDU larger than a ring slot */
    uint64_t rx_frames;        /* frames passed to the scheduler */
    uint64_t rx_crc_bad;       /* frames the PL marked bad, not passed up */
    uint64_t rx_bad_descriptor;/* length larger than the slot, dropped */
    uint64_t rx_bad_width;     /* fixed-width mode: frame not of that width, or trailer length too large */
    uint64_t rx_slot_unknown;  /* frames passed up whose descriptor had no valid receive slot */
    uint64_t rx_slot_seen;     /* bit n set: a frame passed up had slot_in_frame n (slots 0 to 63) */
    uint32_t rx_slot_last;     /* slot_in_frame of the last frame passed up */
    uint32_t rx_super_last;    /* superframe of the last frame passed up */
} hh_ring_mac_stats_t;

typedef struct {
    hh_ring_region_t   *region;
    hh_slot_t          *slot;
    uint16_t            lead_frames;   /* TDMA frames between building and sending, at least 1 */
    uint16_t            width;         /* fixed ring frame width in bytes, 0 = frames are the PDU length */
    hh_ring_mac_stats_t st;
} hh_ring_mac_t;

/* HH_ERR_INVAL on a null argument or lead_frames of 0. HH_ERR_STATE if the
 * scheduler is not configured with logic_adds_crc: frames in the rings carry no
 * CRC-32, because the PL appends it on transmit and removes it on receive. */
hh_status_t hh_ring_mac_init(hh_ring_mac_t *m, hh_ring_region_t *region, hh_slot_t *slot,
                             uint16_t lead_frames);

/* Fixed-width mode for a radio that carries one frame size only. Every ring
 * frame is then exactly width bytes: the PDU, zero padding, and the PDU length
 * as 2 bytes little-endian in the last two bytes. The scheduler capacity must
 * not exceed width - 2. A received frame of another width is dropped. 0 turns
 * the mode off. HH_ERR_INVAL on a null argument, or a width of 1 to 3 or above
 * the ring slot size. */
hh_status_t hh_ring_mac_set_width(hh_ring_mac_t *m, uint16_t width);

/* Transmit function for hh_slot_init; pass the hh_ring_mac_t as ctx. */
bool hh_ring_mac_tx(void *ctx, const hh_slot_pos_t *pos, const uint8_t *pdu, size_t len);

/* Passes every frame waiting in the RX ring to the scheduler. Returns how many. */
uint32_t hh_ring_mac_poll(hh_ring_mac_t *m);

#endif /* HHSDR_RING_MAC_DRIVER_H */
