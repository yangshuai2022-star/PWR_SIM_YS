#include "sil_guard.h"
#include "sil_branch.h"
#include <assert.h>
#include <stdio.h>

typedef struct {
    uint64_t t;
    int id[10],n;
    SilGuard *a,*b;
} Test;

static int step(void *ctx,uint64_t t,uint64_t to)
{
    Test *x=ctx;
    assert(x->t==t && to>t);
    x->t=to;
    return 0;
}
static double ramp(void *ctx,uint64_t dt)
{
    return (double)(((Test *)ctx)->t+dt)-40.0;
}
static int first(SilClock *s,void *ctx)
{
    Test *x=ctx;
    assert(x->a->high && x->b->high && s->now==40);
    x->id[x->n++]=1;
    return 0;
}
static int second(SilClock *s,void *ctx)
{
    Test *x=ctx;
    assert(s->now==40);
    x->id[x->n++]=2;
    return 0;
}
static int observe(SilClock *s,void *ctx)
{
    Test *x=ctx;
    assert(s->now==40);
    x->id[x->n++]=3;
    return 0;
}
static int invalid(void *ctx,uint64_t a,uint64_t b,double *lo,double *hi)
{
    (void)ctx; (void)a; (void)b;
    *lo=2; *hi=1;
    return 0;
}
static int count(SilClock *s,void *ctx)
{
    (void)s;
    ++*(int *)ctx;
    return 0;
}
static void simultaneous(void)
{
    Test x={0};
    SilClock s={0};
    SilGuard a={ramp,&x,50,2,second,&x,0};
    SilGuard b={ramp,&x,50,1,first,&x,0};
    x.a=&a; x.b=&b;
    SilChannel ch[]={{&a,NULL},{&b,NULL}};
    assert(!sil_post(&s,40,0,3,observe,&x));
    assert(!sil_watch_many(&s,ch,2,39,step,&x) && !x.n);
    assert(!sil_watch_many(&s,ch,2,40,step,&x));
    assert(!sil_watch_many(&s,ch,2,100,step,&x));
    assert(x.n==3 && x.id[0]==1 && x.id[1]==2 && x.id[2]==3);
    s=(SilClock){0};
    x.t=0; a.high=b.high=0;
    for (int i=0;i<SIL_CAPACITY-1;i++)
        assert(!sil_post(&s,80,0,3,observe,&x));
    assert(sil_watch_many(&s,ch,2,60,step,&x)==SIL_FULL);
    assert(s.n==SIL_CAPACITY-1 && s.now==0 && !a.high && !b.high);
    s=(SilClock){0};
    ch[1].range=invalid;
    assert(sil_watch_many(&s,ch,2,100,step,&x)==SIL_INVALID && !s.now);
    s=(SilClock){0};
    ch[1]=ch[0];
    assert(sil_watch_many(&s,ch,2,100,step,&x)==SIL_INVALID);
}
static void branching(void)
{
    SilClock s={0},d={.now=77};
    int a=0,b=0,c=0;
    SilBinding ok={&a,&b},alias={&a,&a},dup[]={{&a,&b},{&a,&c}};
    assert(!sil_post(&s,2,2,1,count,&a));
    assert(!sil_until(&s,3,NULL,NULL) && a==1);
    assert(sil_branch_clock(&d,&s,NULL,0)==SIL_INVALID && d.now==77);
    assert(sil_branch_clock(&d,&s,&alias,1)==SIL_INVALID && d.now==77);
    assert(sil_branch_clock(&d,&s,dup,2)==SIL_INVALID && d.now==77);
    SilBinding merged[]={{&a,&c},{&b,&c}};
    assert(sil_branch_clock(&d,&s,merged,2)==SIL_INVALID && d.now==77);
    b=a;
    assert(!sil_branch_clock(&d,&s,&ok,1));
    assert(!sil_until(&d,10,NULL,NULL) && b==5 && a==1 && s.now==3);
    assert(!sil_until(&s,6,NULL,NULL) && a==3 && b==5 && d.now==10);
}
int main(void)
{
    simultaneous();
    branching();
    puts("ties, capacity, invalid ranges, duplicate channels, branch isolation: PASS");
    return 0;
}
