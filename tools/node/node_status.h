/*
 * Node status snapshot: one small key=value text file that hh-node rewrites
 * every superframe and a host reads with ssh. It carries the node identity and
 * one line per neighbour the MAC has heard. It is not a control interface and
 * never sits on the forwarding path. Development tooling.
 *
 *   seq=<n> superframe=<n> node=<id32> air=<id16> net=<n>
 *   neighbour air=<id16> node=<id32> heard_sf=<n> rx=<n> flags=0x<hex> rssi_qdb=<n> snr_qdb=<n> per_from=<n> per_to=<n> crc_fail=<n>
 *
 * flags is the MAC valid-bit word (HH_MAC_L_*_VALID). A value whose bit is
 * clear has no meaning and a reader must not show it.
 */
#ifndef HH_NODE_NODE_STATUS_H
#define HH_NODE_NODE_STATUS_H

#include <stddef.h>
#include <stdint.h>

#include "hhsdr/core/types.h"
#include "hhsdr/mac/mac.h"

/* Writes the snapshot text into buf. Returns its length, or 0 if it does not fit in cap. */
size_t hh_node_status_format(char *buf, size_t cap, const hh_mac_t *mac, hh_node_id_t node,
                             uint16_t net, uint32_t seq);

/* Writes text to path through path.tmp and a rename, so a reader never sees half a file. */
hh_status_t hh_node_status_write(const char *path, const char *text, size_t len);

#endif /* HH_NODE_NODE_STATUS_H */
