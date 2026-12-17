#ifndef SIM_YS_SIL_GUARD_H
#define SIM_YS_SIL_GUARD_H
#include "sil_clock.h"
#include <math.h>

/* Offsets are relative to the last accepted continuous state. Predictions must
 * be side-effect free. Zero belongs to high. scan limits one search window. */
typedef double (*SilPredict)(void *,uint64_t);
typedef struct {
    SilPredict predict;
    void *context;
    uint64_t scan;
    unsigned priority;
    SilFn edge;
    void *user;
    int high;
} SilGuard;

/* Inclusive conservative range on [first,last], including interior extrema.
 * Without a range callback every integer tick is examined. */
typedef int (*SilRange)(void *,uint64_t first,uint64_t last,double *low,double *high);
typedef struct { SilGuard *guard; SilRange range; } SilChannel;

static inline int sil_cross(SilClock *s,void *user)
{
    SilGuard *g=user;
    g->high=!g->high;
    return g->edge(s,g->user);
}

/* Return -1 for invalid prediction, 0 for no change, 1 for the earliest change.
 * Left-first subdivision depth is bounded by the width of uint64_t. */
static inline int sil_first(const SilChannel *c,uint64_t a,uint64_t b,uint64_t *hit)
{
    const SilGuard *g=c->guard;
    if (c->range && a<b) {
        double low=NAN,high=NAN;
        if (c->range(g->context,a,b,&low,&high) || !isfinite(low) ||
            !isfinite(high) || low>high) return -1;
        if (g->high ? low>=0 : high<0) return 0;
        uint64_t mid=a+(b-a)/2;
        int rc=sil_first(c,a,mid,hit);
        return rc ? rc : sil_first(c,mid+1,b,hit);
    }
    for (;;) {
        const double value=g->predict(g->context,a);
        if (!isfinite(value)) return -1;
        if ((value>=0)!=g->high) {
            *hit=a;
            return 1;
        }
        if (a==b) return 0;
        ++a;
    }
}

typedef struct {
    SilChannel *channels;
    unsigned n;
    uint64_t hit[SIL_CAPACITY];
    uint64_t first;
    int latched;
} SilBatch;

typedef struct { SilBatch *batch; unsigned index; } SilNotice;

static inline int sil_notify(SilClock *s,void *arg)
{
    SilNotice *notice=arg;
    SilBatch *b=notice->batch;
    /* Simultaneous comparators see the same incoming trajectory. Publish every
     * level before the first comparator handler can change the circuit. */
    if (!b->latched) {
        for (unsigned i=0;i<b->n;i++) {
            if (b->hit[i]!=b->first) continue;
            SilGuard *g=b->channels[i].guard;
            g->high=!g->high;
        }
        b->latched=1;
    }
    SilGuard *g=b->channels[notice->index].guard;
    return g->edge(s,g->user);
}

/* Stop at the first crossing or next posted event, then predict again. At a tie
 * the incoming trajectory determines crossings. Actions use clock priority. */
static inline int sil_watch_many(SilClock *s,SilChannel *channels,unsigned n,
                                 uint64_t end,SilAdvance advance,void *ctx)
{
    if (!advance || !channels || !n || n>SIL_CAPACITY || s->now>end)
        return sil_fail(s,SIL_INVALID);
    for (unsigned i=0;i<n;i++) {
        SilGuard *g=channels[i].guard;
        if (!g || !g->predict || !g->edge || !g->scan) return sil_fail(s,SIL_INVALID);
        for (unsigned j=0;j<i;j++)
            if (g==channels[j].guard) return sil_fail(s,SIL_INVALID);
    }
    if (sil_until(s,s->now,advance,ctx)) return s->error;
    while (1) {
        uint64_t next=end;
        for (unsigned j=0;j<s->n;j++)
            if (s->events[j].at<next) next=s->events[j].at;
        SilBatch batch={.channels=channels,.n=n};
        SilNotice notice[SIL_CAPACITY];
        for (unsigned i=0;i<n;i++) {
            SilGuard *g=channels[i].guard;
            const double value=g->predict(g->context,0);
            if (!isfinite(value) || (value>=0)!=g->high) return sil_fail(s,SIL_INVALID);
            uint64_t limit=next-s->now;
            if (batch.first && limit>batch.first) limit=batch.first;
            for (uint64_t left=0;left<limit;) {
                uint64_t right=limit-left>g->scan ? left+g->scan : limit;
                int rc=sil_first(&channels[i],left+1,right,&batch.hit[i]);
                if (rc<0) return sil_fail(s,SIL_INVALID);
                if (rc) {
                    batch.first=batch.hit[i];
                    break;
                }
                left=right;
            }
        }
        if (s->now==end) return 0;
        if (batch.first) {
            next=s->now+batch.first;
            unsigned count=0;
            for (unsigned i=0;i<n;i++) count+=(batch.hit[i]==batch.first);
            if (count>SIL_CAPACITY-s->n) return sil_fail(s,SIL_FULL);
            if (UINT64_MAX-s->serial<count) return sil_fail(s,SIL_RANGE);
            for (unsigned i=0;i<n;i++) {
                if (batch.hit[i]!=batch.first) continue;
                notice[i]=(SilNotice){&batch,i};
                if (sil_post(s,next,0,channels[i].guard->priority,sil_notify,&notice[i]))
                    return s->error;
            }
        }
        if (sil_until(s,next,advance,ctx)) return s->error;
    }
}

/* Preserve the original single-channel API. No unproven interval skipping. */
static inline int sil_watch(SilClock *s,SilGuard *g,uint64_t end,SilAdvance advance,void *ctx)
{
    SilChannel c={g,NULL};
    return sil_watch_many(s,&c,1,end,advance,ctx);
}
#endif
