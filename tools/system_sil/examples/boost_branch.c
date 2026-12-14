/* Peak-current Boost into a stiff 24 V bus. One tick = 1 ns.
 * State explicitly owned by each instance, no process or OS snapshot APIs. */
#include "../sil_branch.h"
#include "../sil_guard.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { PERIOD=10000, LIMIT=2600*40, TRIP=3400*40, END=700000, CUT=202000 };
typedef struct {
    uint64_t time,center,reset,points,ranges;
    int current,vin,gate,latched,state,peak,fast;
    unsigned adc_hits,rows,trips;
    uint64_t rise,fall;
    struct Record {
        uint64_t t;
        const char *kind;
        int current,sense,gate,peak,fast,latch,state;
    } records[384];
} Plant;

static int current(const Plant *p,uint64_t dt)
{
    /* In 1/40 mA units, L=40 uH. Between PWM events dt never exceeds PERIOD. */
    int i=p->current+(int)dt*(p->vin-(p->gate?0:24));
    return i>0?i:0;
}

static int spike(const Plant *p,uint64_t dt)
{
    uint64_t t=p->time+dt;
    uint64_t d=p->center>t?p->center-t:t-p->center;
    return d<8 ? (8-(int)d)*20000 : 0;
}

static double peak(void *arg,uint64_t dt)
{
    Plant *p=arg;
    ++p->points;
    return current(p,dt)-LIMIT;
}
static double fast(void *arg,uint64_t dt)
{
    Plant *p=arg;
    ++p->points;
    return current(p,dt)+spike(p,dt)-TRIP;
}
static int envelope(Plant *p,uint64_t a,uint64_t b,int sense,double *lo,double *hi)
{
    ++p->ranges;
    int ia=current(p,a),ib=current(p,b);
    int offset=sense?TRIP:LIMIT;
    *lo=(ia<ib?ia:ib)-offset;
    *hi=(ia>ib?ia:ib)-offset;
    if (sense) {
        int x=spike(p,a),y=spike(p,b);
        *lo+=x<y?x:y;
        *hi+=(p->time+a<=p->center && p->center<=p->time+b)?160000:(x>y?x:y);
    }
    return 0;
}
static int peak_range(void *p,uint64_t a,uint64_t b,double *lo,double *hi)
{
    return envelope(p,a,b,0,lo,hi);
}
static int fast_range(void *p,uint64_t a,uint64_t b,double *lo,double *hi)
{
    return envelope(p,a,b,1,lo,hi);
}
static int advance(void *arg,uint64_t from,uint64_t to)
{
    Plant *p=arg;
    if (p->time!=from || to-from>PERIOD) return 1;
    p->current=current(p,to-from);
    p->time=to;
    return 0;
}
static void trace(Plant *p,const char *event)
{
    if (p->rows>=sizeof p->records/sizeof p->records[0]) exit(9);
    p->records[p->rows++]=(struct Record){p->time,event,p->current,p->current+spike(p,0),
        p->gate,p->peak,p->fast,p->latched,p->state};
}

static void print_trace(const Plant *p)
{
    puts("ns,event,current_q,sense_q,gate,peak,fast,latch,state");
    for (unsigned j=0;j<p->rows;j++) {
        const struct Record *r=&p->records[j];
        printf("%llu,%s,%d,%d,%d,%d,%d,%d,%d\n",(unsigned long long)r->t,
               r->kind,r->current,r->sense,r->gate,r->peak,r->fast,r->latch,r->state);
    }
}

static int equal(const Plant *a,const Plant *b)
{
    if (a->rows!=b->rows || a->adc_hits!=b->adc_hits) return 0;
    for (unsigned j=0;j<a->rows;j++) {
        const struct Record *x=&a->records[j],*y=&b->records[j];
        if (x->t!=y->t || strcmp(x->kind,y->kind) || x->current!=y->current ||
            x->sense!=y->sense || x->gate!=y->gate || x->peak!=y->peak ||
            x->fast!=y->fast || x->latch!=y->latch || x->state!=y->state) return 0;
    }
    return 1;
}
static int limit_edge(SilClock *s,void *arg)
{
    Plant *p=arg;
    (void)s;
    p->peak=!p->peak;
    if (p->peak) p->gate=0;
    trace(p,p->peak?"limit_on":"limit_off");
    return 0;
}
static int fault_edge(SilClock *s,void *arg)
{
    Plant *p=arg;
    (void)s;
    p->fast=!p->fast;
    if (p->fast) {
        ++p->trips;
        p->rise=s->now;
        p->latched=1;
        p->gate=0;
    } else p->fall=s->now;
    trace(p,p->fast?"trip":"pin_clear");
    return 0;
}
static int zero(SilClock *s,void *arg)
{
    Plant *p=arg;
    if (s->now!=p->time) return 2;
    if (p->current+spike(p,0)>=TRIP) ++p->adc_hits;
    p->gate=!p->latched && !p->state && !p->peak;
    trace(p,"ADC");
    return 0;
}
static int background(SilClock *s,void *arg)
{
    Plant *p=arg;
    if (s->now>=p->reset && !p->fast) p->latched=0;
    p->state=p->latched;
    trace(p,"task");
    return 0;
}

static int run(SilClock *s,Plant *p,uint64_t until,int dense)
{
    SilGuard a={peak,p,PERIOD,2,limit_edge,p,p->peak};
    SilGuard b={fast,p,PERIOD,1,fault_edge,p,p->fast};
    SilChannel ch[]={{&a,dense?NULL:peak_range},{&b,dense?NULL:fast_range}};
    return sil_watch_many(s,ch,2,until,advance,p);
}
static int start(SilClock *s,Plant *p,uint64_t center,uint64_t end,int dense)
{
    *p=(Plant){.center=center,.reset=500000,.vin=12,.current=60000};
    *s=(SilClock){0};
    if (sil_post(s,0,PERIOD,4,zero,p) ||
        sil_post(s,50000,100000,3,background,p)) return 2;
    return run(s,p,end,dense);
}

static int resume(const SilClock *prefix,const Plant *src,Plant *p,uint64_t center,int dense)
{
    SilClock q;
    SilBinding map={src,p};
    if (src==p || sil_branch_clock(&q,prefix,&map,1)) return 4;
    *p=*src;
    p->center=center;
    if (run(&q,p,END,dense)) return 5;
    return (src->time!=CUT || prefix->now!=CUT || src->center!=UINT64_MAX) ? 6 : 0;
}

static int sweep(void)
{
    Plant src,exact,bounded,branch;
    SilClock prefix,s;
    clock_t times[3]={0};
    unsigned long long rows=0;
    if (start(&prefix,&src,UINT64_MAX,CUT,0)) return 2;
    puts("phase_ns,trip_ns,clear_ns,adc_hits,rows");
    for (unsigned j=0;j<PERIOD;j++) {
        uint64_t center=310000U+j;
        clock_t t=clock();
        if (start(&s,&exact,center,END,1)) return 3;
        clock_t u=clock();
        if (start(&s,&bounded,center,END,0)) return 4;
        clock_t v=clock();
        if (resume(&prefix,&src,&branch,center,0)) return 5;
        clock_t w=clock();
        times[0]+=u-t;
        times[1]+=v-u;
        times[2]+=w-v;
        if (!equal(&exact,&bounded) || !equal(&exact,&branch) || exact.trips!=1 ||
            exact.rise>center || exact.fall<=center || exact.state || exact.latched) {
            fprintf(stderr,"mismatch at phase %u\n",j);
            return 7;
        }
        rows+=exact.rows;
        printf("%u,%llu,%llu,%u,%u\n",j,(unsigned long long)exact.rise,
               (unsigned long long)exact.fall,exact.adc_hits,exact.rows);
    }
    fprintf(stderr,"{\"phases\":%u,\"rows\":%llu,\"dense_cpu_s\":%.6f,"
            "\"bound_cpu_s\":%.6f,\"resume_cpu_s\":%.6f}\n",
            (unsigned)PERIOD,rows,(double)times[0]/CLOCKS_PER_SEC,
            (double)times[1]/CLOCKS_PER_SEC,(double)times[2]/CLOCKS_PER_SEC);
    return fflush(stdout) || ferror(stdout);
}

int main(int argc,char **argv)
{
    if (argc==2 && !strcmp(argv[1],"sweep")) return sweep();
    if (argc!=4 || (strcmp(argv[1],"clone") && strcmp(argv[1],"cold")) ||
        (strcmp(argv[2],"dense") && strcmp(argv[2],"bound"))) return 1;
    const int dense=!strcmp(argv[2],"dense");
    char *end;
    long phase=strtol(argv[3],&end,10);
    if (!*argv[3] || *end || phase<0 || phase>=PERIOD) return 1;
    Plant p,src;
    SilClock clock;
    uint64_t center=310000U+(unsigned)phase;
    if (!strcmp(argv[1],"clone")) {
        if (start(&clock,&src,UINT64_MAX,CUT,dense) ||
            resume(&clock,&src,&p,center,dense)) return 2;
    } else if (start(&clock,&p,center,END,dense)) return 3;
    print_trace(&p);
    fprintf(stderr,"{\"adc_hits\":%u,\"points\":%llu,\"ranges\":%llu}\n",
            p.adc_hits,(unsigned long long)p.points,(unsigned long long)p.ranges);
    return (p.state || p.latched || fflush(stdout) || ferror(stdout)) ? 8 : 0;
}
