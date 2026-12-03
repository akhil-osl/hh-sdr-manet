/* Node status snapshot: formatter and atomic file writer. See node_status.h. */
#include "node_status.h"

#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>

#define PATH_MAX_LEN 256u
#define AIR_MAX      0xEFFFu   /* TODO: shares the unicast range of the address mapping in slot.c */

/* Appends one formatted line at *off. Returns false when it does not fit. */
static bool put(char *buf, size_t cap, size_t *off, const char *fmt, ...) __attribute__((format(printf, 4, 5)));
static bool put(char *buf, size_t cap, size_t *off, const char *fmt, ...)
{
    va_list ap;
    int n;

    va_start(ap, fmt);
    n = vsnprintf(buf + *off, cap - *off, fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= cap - *off) return false;
    *off += (size_t)n;
    return true;
}

/* Writes the snapshot text into buf. Returns its length, or 0 if it does not fit in cap. */
size_t hh_node_status_format(char *buf, size_t cap, const hh_mac_t *mac, hh_node_id_t node,
                             uint16_t net, uint32_t seq)
{
    size_t off = 0;

    if (!buf || !cap || !mac) return 0;
    if (!put(buf, cap, &off, "seq=%lu superframe=%lu node=%lu air=%u net=%u\n", (unsigned long)seq,
             (unsigned long)mac->superframe, (unsigned long)node, (unsigned)(node <= AIR_MAX ? node : 0u),
             (unsigned)net))
        return 0;
    for (int i = 0; i < HH_MAC_NEIGHBOR_CAP; i++) {
        hh_mac_link_report_t r;

        if (!mac->neighbors[i].used) continue;
        if (hh_mac_link_metrics(mac, mac->neighbors[i].id, &r) != HH_MAC_OK) continue;
        if (!put(buf, cap, &off,
                 "neighbour air=%u node=%lu heard_sf=%lu rx=%lu flags=0x%04x rssi_qdb=%d snr_qdb=%d "
                 "per_from=%u per_to=%u crc_fail=%lu\n",
                 (unsigned)(r.neighbor <= AIR_MAX ? r.neighbor : 0u), (unsigned long)r.neighbor,
                 (unsigned long)r.last_heard_superframe, (unsigned long)r.rx_count, (unsigned)r.flags,
                 (int)r.rssi_qdb, (int)r.snr_qdb, (unsigned)r.per_from, (unsigned)r.per_to,
                 (unsigned long)r.crc_fail_count))
            return 0;
    }
    return off;
}

/* Writes text to path through path.tmp and a rename, so a reader never sees half a file. */
hh_status_t hh_node_status_write(const char *path, const char *text, size_t len)
{
    char tmp[PATH_MAX_LEN];
    FILE *f;
    int n;

    if (!path || !text) return HH_ERR_INVAL;
    n = snprintf(tmp, sizeof tmp, "%s.tmp", path);
    if (n < 0 || (size_t)n >= sizeof tmp) return HH_ERR_INVAL;
    f = fopen(tmp, "w");
    if (!f) return HH_ERR_IO;
    if (fwrite(text, 1, len, f) != len) { fclose(f); remove(tmp); return HH_ERR_IO; }
    if (fclose(f) != 0) { remove(tmp); return HH_ERR_IO; }
    if (rename(tmp, path) != 0) { remove(tmp); return HH_ERR_IO; }
    return HH_OK;
}
