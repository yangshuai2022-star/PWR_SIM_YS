#ifndef SIM_YS_SIL_CLOCK_H
#define SIM_YS_SIL_CLOCK_H
/* Discrete host time. Deadlines are absolute. FIFO for equal time/priority. */
#include <stdint.h>
#include <stddef.h>
#ifndef SIL_CAPACITY
#define SIL_CAPACITY 32
#endif

typedef struct SilClock SilClock;
typedef int (*SilFn)(SilClock *, void *);
typedef int (*SilAdvance)(void *,uint64_t,uint64_t);
typedef struct {
    uint64_t at, period, order;
    unsigned priority;
    SilFn fn;
    void *user;
} SilEvent;

struct SilClock {
    uint64_t now, serial, calls;
    SilEvent events[SIL_CAPACITY];
    unsigned n, dispatch, priority;
    int error;
};

enum { SIL_INVALID=-1, SIL_FULL=-2, SIL_RANGE=-3, SIL_LOOP=-4, SIL_REENTRY=-5 };

static inline int sil_fail(SilClock *s,int code)
{
    if (!s->error) s->error=code;
    return s->error;
}

static inline int sil_post(SilClock *s,uint64_t at,uint64_t period,
                           unsigned priority,SilFn fn,void *user)
{
    if (s->error) return s->error;
    if (!fn || at<s->now || s->dispatch>=2 ||
        (s->dispatch && at==s->now && priority<s->priority))
        return sil_fail(s,SIL_INVALID);
    if (s->n==SIL_CAPACITY) return sil_fail(s,SIL_FULL);
    if (s->serial==UINT64_MAX) return sil_fail(s,SIL_RANGE);
    s->events[s->n++]=(SilEvent){at,period,s->serial++,priority,fn,user};
    return 0;
}

static inline int sil_task(SilClock *s,uint64_t ticks_per_s,uint64_t hz,
                           uint64_t phase,unsigned priority,SilFn fn,void *user)
{
    if (!hz || !ticks_per_s || ticks_per_s%hz) return sil_fail(s,SIL_INVALID);
    return sil_post(s,phase,ticks_per_s/hz,priority,fn,user);
}

static inline int sil_before(SilEvent a,SilEvent b)
{
    if (a.at!=b.at) return a.at<b.at;
    if (a.priority!=b.priority) return a.priority<b.priority;
    return a.order<b.order;
}

/* Advance [now,end) with old outputs, dispatch events at end inclusively. */
static inline int sil_until(SilClock *s,uint64_t end,SilAdvance advance,void *context)
{
    unsigned same=0;
    if (s->dispatch) return sil_fail(s,SIL_REENTRY);
    if (end<s->now) return sil_fail(s,SIL_INVALID);
    while (!s->error) {
        unsigned k=0;
        for (unsigned i=1;i<s->n;i++)
            if (sil_before(s->events[i],s->events[k])) k=i;
        const int due=s->n && s->events[k].at<=end;
        const uint64_t t=due?s->events[k].at:end;
        if (t>s->now) {
            if (advance) {
                s->dispatch=2;
                int rc=advance(context,s->now,t);
                s->dispatch=0;
                if (rc || s->error) return sil_fail(s,rc);
            }
            s->now=t;
            same=0;
        }
        if (!due) return 0;
        if (++same>4096) return sil_fail(s,SIL_LOOP);
        const SilEvent e=s->events[k];
        if (e.period) {
            if (e.period>UINT64_MAX-t) return sil_fail(s,SIL_RANGE);
            s->events[k].at+=e.period;
        } else {
            --s->n;
            s->events[k]=s->events[s->n];
        }
        s->dispatch=1;
        s->priority=e.priority;
        s->calls++;
        int rc=e.fn(s,e.user);
        s->dispatch=0;
        if (rc) return sil_fail(s,rc);
    }
    return s->error;
}
#endif
