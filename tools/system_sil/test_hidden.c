/* Both ends of a 500 ns window are low. No event is scheduled at the apex. */
#include "sil_guard.h"
#include <stdio.h>
typedef struct {uint64_t now, edge[4]; unsigned n;} Pulse;
static double predict(void *arg,uint64_t dt)
{
    const Pulse *p=arg;
    return 2.0-fabs((double)(p->now+dt)-247.0);
}
static int advance(void *arg,uint64_t from,uint64_t to)
{
    Pulse *p=arg;
    if (p->now!=from) return 1;
    p->now=to;
    return 0;
}
static int edge(SilClock *s,void *arg)
{
    Pulse *p=arg;
    if (p->n==4) return 1;
    p->edge[p->n++]=s->now;
    return 0;
}
int main(void)
{
    Pulse p={0};
    SilClock s={0};
    SilGuard g={predict,&p,500,1,edge,&p,0};
    if (sil_watch(&s,&g,500,advance,&p)) return 2;
    printf("edges=%u rise=%llu fall=%llu\n",p.n,
           (unsigned long long)p.edge[0],(unsigned long long)p.edge[1]);
    return !(p.n==2 && p.edge[0]==245 && p.edge[1]==250);
}
