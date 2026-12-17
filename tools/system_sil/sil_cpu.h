#ifndef SIM_YS_SIL_CPU_H
#define SIM_YS_SIL_CPU_H
#include "sil_clock.h"

/* One core, fixed-priority preemption. A job publishes its result at completion.
 * Reserve event priority 0 for completions. Deadlines are inclusive. */
typedef struct {
    uint64_t remaining, deadline, seq;
    unsigned priority;
    SilFn done;
    void *arg;
} SilJob;
typedef struct {
    SilJob jobs[SIL_CAPACITY];
    uint64_t start, seq, preemptions, late, completed;
    unsigned n;
} SilCpu;

static inline int sil_finish(SilClock *s,void *arg);

static inline int sil_arm(SilClock *s,SilCpu *cpu)
{
    cpu->start=s->now;
    if (cpu->jobs[0].remaining>UINT64_MAX-s->now) return sil_fail(s,SIL_RANGE);
    return sil_post(s,s->now+cpu->jobs[0].remaining,0,0,sil_finish,cpu);
}

static inline int sil_finish(SilClock *s,void *arg)
{
    SilCpu *cpu=arg;
    SilJob job=cpu->jobs[0];
    ++cpu->completed;
    if (s->now>job.deadline) ++cpu->late;
    --cpu->n;
    if (cpu->n) {
        unsigned k=1;
        for (unsigned i=2;i<=cpu->n;i++) {
            SilJob a=cpu->jobs[i],b=cpu->jobs[k];
            if (a.priority<b.priority || (a.priority==b.priority && a.seq<b.seq)) k=i;
        }
        cpu->jobs[0]=cpu->jobs[k];
        cpu->jobs[k]=cpu->jobs[cpu->n];
        if (sil_arm(s,cpu)) return s->error;
    }
    return job.done(s,job.arg);
}

static inline int sil_submit(SilClock *s,SilCpu *cpu,unsigned priority,uint64_t cost,
                             uint64_t deadline,SilFn done,void *arg)
{
    if (s->error) return s->error;
    if (!cost || !done || deadline<s->now) return sil_fail(s,SIL_INVALID);
    if (cpu->n==SIL_CAPACITY) return sil_fail(s,SIL_FULL);
    if (cpu->seq==UINT64_MAX) return sil_fail(s,SIL_RANGE);
    SilJob job={cost,deadline,cpu->seq++,priority,done,arg};
    if (cpu->n && priority>=cpu->jobs[0].priority) {
        cpu->jobs[cpu->n++]=job;
        return 0;
    }
    if (cpu->n) {
        unsigned i=0;
        while (i<s->n && !(s->events[i].fn==sil_finish && s->events[i].user==cpu)) ++i;
        if (i==s->n || s->now-cpu->start>=cpu->jobs[0].remaining) return sil_fail(s,SIL_INVALID);
        s->events[i]=s->events[--s->n];
        cpu->jobs[0].remaining-=s->now-cpu->start;
        cpu->jobs[cpu->n]=cpu->jobs[0];
        ++cpu->preemptions;
    }
    cpu->jobs[0]=job;
    ++cpu->n;
    return sil_arm(s,cpu);
}
#endif
