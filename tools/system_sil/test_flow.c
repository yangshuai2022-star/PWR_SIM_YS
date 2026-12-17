#include "sil_flow.h"
#include <assert.h>

typedef struct {
    int reverse,n,bad;
    uint64_t masks[2];
} Test;

static double horizon(void *ctx)
{
    (void)ctx;
    return 1;
}
static int propagate(void *ctx,const double *x,double h,double *y)
{
    Test *m=ctx;
    *y=m->bad ? NAN : *x+(m->reverse ? -h : h);
    return 1;
}
static int margins(void *ctx,double t,const double *x,double *g)
{
    Test *m=ctx;
    (void)t;
    g[0]=m->reverse ? *x-0.125 : *x-0.75;
    g[1]=g[2]=m->reverse ? 1 : *x-0.25;
    return 1;
}
static int handle(SilFlow *s,uint64_t mask,void *ctx)
{
    Test *m=ctx;
    assert(m->n<2);
    m->masks[m->n++]=mask;
    if (mask==6) {
        assert(flow_time(s)==0.25);
        m->reverse=1;
    }
    return 0;
}
int main(void)
{
    Test m={0};
    SilFlow s={.model={.dim=1,.num_guards=3,.user_data=&m,.eval_guards=margins},
               .map=propagate,.horizon=horizon,.dispatch=handle};
    double x=0;
    assert(!flow_init(&s,NULL,&x,1));
    assert(!flow_until(&s,1,1));
    assert(m.n==2 && m.masks[0]==6 && m.masks[1]==1);
    assert(fabs(flow_state(&s)[0]+0.5)<1e-14);
    assert(flow_until(&s,0,1)==SIL_INVALID);
    m.bad=1;
    assert(flow_until(&s,2,1)==SIL_RANGE);
    assert(flow_time(&s)==1);
    return 0;
}
