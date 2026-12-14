#ifndef SIM_YS_SIL_BRANCH_H
#define SIM_YS_SIL_BRANCH_H
#include "sil_clock.h"

/* In-process branch for explicit, independently copied model state.
 * Map each live event context. No stack frames, static globals, I/O handles or
 * external solver state are copied. The destination is untouched on failure. */
typedef struct { const void *source; void *destination; } SilBinding;
static inline int sil_branch_clock(SilClock *dst,const SilClock *src,
                                   const SilBinding *map,unsigned n)
{
    if (!dst || !src || dst==src || src->dispatch || src->error ||
        src->n>SIL_CAPACITY || (n && !map)) return SIL_INVALID;
    for (unsigned i=0;i<n;i++) {
        if (!map[i].source || !map[i].destination) return SIL_INVALID;
        for (unsigned j=0;j<n;j++) {
            if (map[i].source==map[j].destination ||
                (i!=j && (map[i].source==map[j].source ||
                          map[i].destination==map[j].destination))) return SIL_INVALID;
        }
    }
    SilClock copy={0};
    copy.now=src->now;
    copy.serial=src->serial;
    copy.calls=src->calls;
    copy.n=src->n;
    copy.priority=src->priority;
    for (unsigned i=0;i<src->n;i++) {
        copy.events[i]=src->events[i];
        const void *user=src->events[i].user;
        if (!user) continue;
        unsigned j=0;
        while (j<n && user!=map[j].source) ++j;
        if (j==n) return SIL_INVALID;
        copy.events[i].user=map[j].destination;
    }
    *dst=copy;
    return 0;
}
#endif
