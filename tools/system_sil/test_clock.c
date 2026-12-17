#include "sil_cpu.h"
#include <assert.h>
#include <stdio.h>

static uint64_t log_at[32];
static unsigned ids[32], used;
static int record(SilClock *s,void *p)
{
    assert(used<32);
    log_at[used]=s->now;
    ids[used++]=*(unsigned *)p;
    return 0;
}
static int repeat(SilClock *s,void *p)
{
    return sil_post(s,s->now,0,1,repeat,p);
}
static int count(SilClock *s,void *p)
{
    (void)s;
    ++*(unsigned *)p;
    return 0;
}
static int integrate(void *p,uint64_t a,uint64_t b)
{
    assert(a==*(uint64_t *)p && b>a);
    *(uint64_t *)p=b;
    return 0;
}
int main(void)
{
    SilClock s={0};
    unsigned a=1,b=2,c=3;
    uint64_t t=0;
    assert(!sil_post(&s,300,0,3,record,&a));
    assert(!sil_post(&s,300,0,2,record,&b));
    assert(!sil_post(&s,300,0,2,record,&c));
    assert(!sil_until(&s,299,integrate,&t) && !used);
    assert(!sil_until(&s,300,integrate,&t) && t==300);
    assert(!sil_until(&s,300,integrate,&t) && used==3);
    assert(ids[0]==2 && ids[1]==3 && ids[2]==1);
    assert(sil_post(&s,299,0,0,record,&a)==SIL_INVALID);
    s=(SilClock){0};
    assert(sil_task(&s,60000000,70000,0,1,count,&a)==SIL_INVALID);
    s=(SilClock){0};
    for (int i=0;i<SIL_CAPACITY;i++) assert(!sil_post(&s,0,0,0,count,&a));
    assert(sil_post(&s,0,0,0,count,&a)==SIL_FULL);
    s=(SilClock){0};
    assert(!sil_post(&s,1,0,1,repeat,NULL));
    assert(sil_until(&s,1,NULL,NULL)==SIL_LOOP);
    s=(SilClock){0};
    assert(!sil_post(&s,UINT64_MAX,10,1,count,&a));
    assert(sil_until(&s,UINT64_MAX,NULL,NULL)==SIL_RANGE);
    s=(SilClock){0};
    SilCpu cpu={0};
    used=0;
    assert(!sil_submit(&s,&cpu,4,100,110,record,&a));
    assert(!sil_until(&s,10,NULL,NULL));
    assert(!sil_submit(&s,&cpu,2,20,40,record,&b));
    assert(!sil_until(&s,15,NULL,NULL));
    assert(!sil_submit(&s,&cpu,1,10,25,record,&c));
    assert(!sil_until(&s,130,NULL,NULL));
    assert(used==3 && ids[0]==3 && ids[1]==2 && ids[2]==1);
    assert(log_at[0]==25 && log_at[1]==40 && log_at[2]==130);
    assert(cpu.preemptions==2 && cpu.late==1 && cpu.completed==3);
    s=(SilClock){0};
    a=b=c=0;
    assert(!sil_task(&s,60000000,60000,0,1,count,&a));
    assert(!sil_task(&s,60000000,25000,9,2,count,&b));
    assert(!sil_task(&s,60000000,200,1,3,count,&c));
    assert(!sil_until(&s,60000000ULL*600-1,NULL,NULL));
    assert(a==36000000 && b==15000000 && c==120000);
    printf("600s, calls=%llu, tasks=%u/%u/%u, preemptions=2, late=1\n",
           (unsigned long long)s.calls,a,b,c);
}
