/* Comparator event test. 1 ns clock, 50 kHz periodic ADC, ideal linear ramps. */
#include "../sil_guard.h"
#include <assert.h>
#include <stdio.h>
typedef struct {
    double milliamps, slope;
    uint64_t times[4];
    unsigned edges,samples,observed_high;
    int latch;
} Ramp;

static double predict(void *arg,uint64_t dt)
{
    const Ramp *r=arg;
    return r->milliamps+dt*r->slope-3000.0;
}
static int integrate(void *arg,uint64_t from,uint64_t to)
{
    Ramp *r=arg;
    r->milliamps+=(to-from)*r->slope;
    return 0;
}
static int apex(SilClock *s,void *arg)
{
    (void)s;
    ((Ramp *)arg)->slope=-1;
    return 0;
}
static int edge(SilClock *s,void *arg)
{
    Ramp *r=arg;
    assert(r->edges<4);
    r->times[r->edges++]=s->now;
    if (r->milliamps>=3000.0) r->latch=1;
    return 0;
}
static int sample(SilClock *s,void *arg)
{
    (void)s;
    Ramp *r=arg;
    ++r->samples;
    r->observed_high+=r->milliamps>=3000.0;
    return 0;
}
static int stop(SilClock *s,void *arg)
{
    (void)s;
    ((Ramp *)arg)->slope=0;
    return 0;
}
int main(void)
{
    SilClock s={0};
    Ramp r={.slope=1.0};
    SilGuard g={predict,&r,500,1,edge,&r,0};
    if (sil_task(&s,1000000000,50000,0,3,sample,&r) ||
        sil_post(&s,3750,0,2,apex,&r) || sil_post(&s,7500,0,2,stop,&r) ||
        sil_watch(&s,&g,20000,integrate,&r)) return 2;
    printf("rise_ns=%llu fall_ns=%llu samples=%u adc_high=%u latch=%d\n",
           (unsigned long long)r.times[0],(unsigned long long)r.times[1],
           r.samples,r.observed_high,r.latch);
    return !(r.edges==2 && r.times[0]==3000 && r.times[1]==4501 &&
             r.samples==2 && !r.observed_high && r.latch && !g.high);
}
