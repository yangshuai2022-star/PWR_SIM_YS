/* Cycle-averaged two-stage example. Integer scheduling, coupled bus and output. */
#include "../sil_clock.h"
#include "chain_port.h"
#ifdef SIM_YS_TASKS
#include "../sil_cpu.h"
#include "../sil_tasks.h"
#include <generated_tasks.h>
#endif
#include <inttypes.h>
#include <math.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { INPUT,FRAME,SYSTEM,PFC,DAB,COUNT };
enum { PIN,LINE,LOAD,LINK,REQUEST,RESET };
static const char *const label[]={"pin","vac","load","link","request","reset"};
typedef struct { uint64_t ns; int key; double value; } Stimulus;
typedef struct Sim Sim;
typedef struct { Sim *sim; int id; } Job;
#ifdef SIM_YS_TASKS
typedef struct { Sim *sim; unsigned id; } TaskRelease;
typedef struct { Sim *sim; unsigned id; uint64_t released,deadline; int used; } TaskInvocation;
#endif
struct Sim {
    ChainInput in;
    ChainOutput out;
    Job jobs[COUNT];
    uint64_t count[COUNT],first[COUNT],dt;
    uint64_t observe_start,observe_stop;
    int observe;
    int request,reset,link;
    double load;
    Stimulus list[2048];
    size_t len,pos;
#ifdef SIM_YS_TASKS
    SilCpu cpu;
    TaskRelease releases[sizeof(sil_specs)/sizeof(sil_specs[0])];
    TaskInvocation invocations[SIL_CAPACITY];
    SilTaskStats task_stats[sizeof(sil_specs)/sizeof(sil_specs[0])];
    int cpu_mode;
#endif
};
typedef struct { double bus,v; } X;

static X slope(Sim *s,X x,double t)
{
    double w=sin(314.1592653589793*t);
    double pre=s->out.feed?fmax(0,1.4142135623730951*s->in.vac_rms-x.bus)/15:0;
    double pin=s->out.pfc_enable && !s->in.pin && s->in.vac_rms>0 ? 2*s->out.pfc_w*w*w : 0;
    double d=s->out.dab_enable && !s->in.pin ? s->out.shift : 0;
    double k=8.0/9.0*d*(1-d);
    return (X){(pre+pin/fmax(x.bus,1)-k*x.v-x.bus/900)/0.0015,
               (k*x.bus-x.v/s->load)/0.002};
}
static X add(X x,X u,double h) { return (X){x.bus+h*u.bus,x.v+h*u.v}; }
static int advance(void *ctx,uint64_t a,uint64_t b)
{
    Sim *s=ctx;
    X x={s->in.bus_v,s->in.output_v};
    while (a<b) {
        uint64_t ns=b-a<s->dt?b-a:s->dt;
        double t=a*1e-9,h=ns*1e-9;
        X u=slope(s,x,t),v=slope(s,add(x,u,h/2),t+h/2);
        X w=slope(s,add(x,v,h/2),t+h/2),z=slope(s,add(x,w,h),t+h);
        x.bus+=h*(u.bus+2*v.bus+2*w.bus+z.bus)/6;
        x.v+=h*(u.v+2*v.v+2*w.v+z.v)/6;
        if (!isfinite(x.bus) || !isfinite(x.v) || x.bus<0 || x.v<0) return 1;
        a+=ns;
    }
    s->in.bus_v=x.bus;
    s->in.output_v=x.v;
    return 0;
}
static int update(Sim *s,const char *name,int force)
{
    ChainOutput a=s->out,b=chain_read();
    if ((unsigned)b.feed>1 || (unsigned)b.pfc_enable>1 || (unsigned)b.dab_enable>1 ||
        (unsigned)b.latched>1 || !(b.pfc_w>=0 && b.pfc_w<=5000) ||
        !(b.shift>=0 && b.shift<=0.5) || !isfinite(b.reference_v) ||
        !isfinite(b.ctrl_i) || !isfinite(b.ctrl_aux)) return 1;
    s->out=b;
    if (!force && a.system==b.system && a.stage==b.stage && a.fault==b.fault &&
        a.feed==b.feed && a.pfc_enable==b.pfc_enable && a.dab_enable==b.dab_enable &&
        a.latched==b.latched) return 0;
    int pfc=b.pfc_enable && !s->in.pin,dab=b.dab_enable && !s->in.pin;
    printf("%"PRIu64",%s,%.12g,%.12g,%.12g,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%.12g,%.12g,%.12g,%.12g,%.12g,%.12g\n",
        s->in.ns,name,s->in.bus_v,s->in.output_v,b.reference_v,b.system,b.stage,b.fault,b.feed,
        b.pfc_enable,b.dab_enable,pfc,dab,b.latched,s->in.pin,s->request,s->reset,s->link,pfc||dab,
        s->in.vac_rms,s->load,b.pfc_w,b.shift,b.ctrl_i,b.ctrl_aux);
    return 0;
}
#ifdef SIM_YS_TASKS
static int task_call(SilClock *c,TaskInvocation *call)
{
    Sim *s=call->sim;
    const unsigned id=call->id;
    const char *name=sil_specs[id].name;
    SilTaskStats *stats=&s->task_stats[id];
    s->in.ns=c->now;
    if (!strcmp(name,"frame")) {
        if (s->link) chain_receive(c->now,s->request,s->reset);
    } else if (!strcmp(name,"system")) chain_supervise(&s->in);
    else if (!strcmp(name,"pfc")) chain_pfc(&s->in);
    else if (!strcmp(name,"dab")) chain_dab(&s->in);
    else sil_user_task(id,&s->in,s->request,s->reset,s->link);
    if (!stats->calls) stats->first_ns=c->now;
    stats->last_ns=c->now;
    ++stats->calls;
    if (c->now>call->deadline) ++stats->late;
    call->used=0;
    int force=strcmp(name,"pfc") || (s->observe && c->now>=s->observe_start && c->now<=s->observe_stop);
    if (!strcmp(name,"dab"))
        force=(s->observe && c->now>=s->observe_start && c->now<=s->observe_stop) || c->now%100000==0;
    return update(s,!strcmp(name,"frame")&&!s->link?"drop":name,force);
}
static int task_done(SilClock *c,void *ctx) { return task_call(c,ctx); }
static TaskInvocation *invocation(Sim *s,unsigned id,uint64_t now)
{
    for (unsigned i=0;i<SIL_CAPACITY;i++) if (!s->invocations[i].used) {
        uint64_t relative=sil_specs[id].deadline_ns?sil_specs[id].deadline_ns:sil_specs[id].period_ns;
        if (relative>UINT64_MAX-now) return NULL;
        s->invocations[i]=(TaskInvocation){s,id,now,now+relative,1};
        return &s->invocations[i];
    }
    return NULL;
}
static int task_release(SilClock *c,void *ctx)
{
    TaskRelease *release=ctx;
    Sim *s=release->sim;
    const unsigned id=release->id;
    TaskInvocation *call=invocation(s,id,c->now);
    ++s->task_stats[id].releases;
    if (!call) return sil_fail(c,SIL_FULL);
    if (!s->cpu_mode) return task_call(c,call);
    return sil_submit(c,&s->cpu,sil_specs[id].priority,sil_specs[id].cost_ns,
                      call->deadline,task_done,call);
}
static int task_specs_valid(uint64_t end)
{
    (void)end;
    const size_t n=sizeof(sil_specs)/sizeof(sil_specs[0]);
    if (!n || n>SIL_CAPACITY) return 0;
    int cpu=sil_specs[0].cost_ns>0;
    for (size_t i=0;i<n;i++) {
        const SilTaskSpec *t=&sil_specs[i];
        if (!t->name || !*t->name || !t->period_ns || t->phase_ns>=t->period_ns ||
            t->priority>255 || (t->cost_ns>0)!=cpu ||
            (cpu && (!t->deadline_ns || t->cost_ns>t->deadline_ns))) return 0;
        for (size_t j=0;j<i;j++) if (!strcmp(t->name,sil_specs[j].name)) return 0;
    }
    return 1;
}
static void task_report(const Sim *s)
{
    const size_t n=sizeof(sil_specs)/sizeof(sil_specs[0]);
    fputs(",\"task_stats\":{",stderr);
    for (size_t i=0;i<n;i++) {
        const SilTaskStats *x=&s->task_stats[i];
        fprintf(stderr,"%s\"%s\":{\"calls\":%"PRIu64",\"first_ns\":",i?",":"",sil_specs[i].name,x->calls);
        if (x->calls) fprintf(stderr,"%"PRIu64,x->first_ns); else fputs("null",stderr);
        fputs(",\"last_ns\":",stderr);
        if (x->calls) fprintf(stderr,"%"PRIu64,x->last_ns); else fputs("null",stderr);
        fprintf(stderr,",\"releases\":%"PRIu64",\"late\":%"PRIu64"}",x->releases,x->late);
    }
    fprintf(stderr,"},\"preemptions\":%"PRIu64,s->cpu.preemptions);
}
static uint64_t task_value(const Sim *s,const char *name,int first)
{
    for (size_t i=0;i<sizeof(sil_specs)/sizeof(sil_specs[0]);i++)
        if (!strcmp(sil_specs[i].name,name))
            return first ? s->task_stats[i].first_ns : s->task_stats[i].calls;
    return 0;
}
#endif
static int tick(SilClock *c,void *ctx)
{
    Job *j=ctx;
    Sim *s=j->sim;
    s->in.ns=c->now;
    if (s->count[j->id]==0) s->first[j->id]=c->now;
    s->count[j->id]++;
    switch (j->id) {
    case INPUT: {
        Stimulus a=s->list[s->pos++];
        const char *why=label[a.key];
        switch (a.key) {
        case PIN:
            if (a.value && !s->in.pin) { chain_trip(c->now); why="trip"; }
            if (!a.value && s->in.pin) why="clear";
            s->in.pin=(int)a.value;
            break;
        case LINE:s->in.vac_rms=a.value;break;
        case LOAD:s->load=a.value;break;
        case LINK:s->link=(int)a.value;break;
        case REQUEST:s->request=(int)a.value;break;
        case RESET:s->reset=(int)a.value;break;
        }
        if (s->pos<s->len && sil_post(c,s->list[s->pos].ns,0,INPUT,tick,j)) return 1;
        return update(s,why,1);
    }
    case FRAME:
        if (s->link) chain_receive(c->now,s->request,s->reset);
        return update(s,s->link?"frame":"drop",1);
    case SYSTEM:chain_supervise(&s->in);return update(s,"system",1);
    case PFC:chain_pfc(&s->in);return update(s,"pfc",s->observe && c->now>=s->observe_start && c->now<=s->observe_stop);
    case DAB:chain_dab(&s->in);return update(s,"dab",(s->observe && c->now>=s->observe_start && c->now<=s->observe_stop) || c->now%100000==0);
    }
    return 1;
}
int main(void)
{
    Sim s={.in={.vac_rms=220},.load=2.4,.link=1};
    uint64_t end,r[COUNT]={0};
    SilClock clock={0};
    const char *observe_start=getenv("SIM_YS_OBSERVE_START_NS"),*observe_stop=getenv("SIM_YS_OBSERVE_STOP_NS");
    if ((observe_start==NULL)!=(observe_stop==NULL)) return 1;
    if (observe_start!=NULL) {
        char *end_start,*end_stop;
        errno=0;
        s.observe_start=strtoull(observe_start,&end_start,10);
        s.observe_stop=strtoull(observe_stop,&end_stop,10);
        if (errno || *observe_start=='\0' || *observe_stop=='\0' || *end_start || *end_stop ||
            s.observe_start>s.observe_stop || s.observe_stop-s.observe_start>10000000ULL) return 1;
        s.observe=1;
    }
    if (scanf("%"SCNu64"%"SCNu64"%"SCNu64"%"SCNu64"%"SCNu64"%"SCNu64"%zu",
        &end,&s.dt,&r[FRAME],&r[SYSTEM],&r[PFC],&r[DAB],&s.len)!=7 ||
        !end || end>60000000000ULL || !s.dt || s.dt>5000 || s.len>2048) return 1;
    for (size_t i=0;i<s.len;i++) {
        Stimulus *a=&s.list[i];
        if (scanf("%"SCNu64"%d%lf",&a->ns,&a->key,&a->value)!=3 ||
            a->ns>end || a->key<0 || a->key>RESET || !isfinite(a->value) ||
            (i && a->ns<s.list[i-1].ns) || (a->key==LOAD && a->value<0.1)) return 1;
    }
    chain_init();
    puts("ns,event,bus_v,output_v,reference_v,system,stage,fault,feed,pfc_cmd,dab_cmd,pfc_gate,dab_gate,latched,pin,request,reset,link,gate,vac_rms,load_ohm,pfc_w,shift,ctrl_i,ctrl_aux");
    if (update(&s,"init",1)) return 2;
#ifdef SIM_YS_TASKS
    if (!task_specs_valid(end)) return 2;
    s.cpu_mode=sil_specs[0].cost_ns>0;
    s.jobs[INPUT]=(Job){&s,INPUT};
    if (s.len && sil_post(&clock,s.list[0].ns,0,0,tick,&s.jobs[INPUT])) return 2;
    for (unsigned i=0;i<sizeof(sil_specs)/sizeof(sil_specs[0]);i++) {
        s.releases[i]=(TaskRelease){&s,i};
        if (sil_post(&clock,sil_specs[i].phase_ns,sil_specs[i].period_ns,
                     sil_specs[i].priority+1,task_release,&s.releases[i])) return 2;
    }
#else
    for (int i=0;i<COUNT;i++) {
        s.jobs[i]=(Job){&s,i};
        if (i==INPUT && !s.len) continue;
        if (i!=INPUT && !r[i]) return 2;
        if (sil_post(&clock,i==INPUT?s.list[0].ns:0,r[i],i,tick,&s.jobs[i])) return 2;
    }
#endif
    if (sil_until(&clock,end,advance,&s)) return 3;
    s.in.ns=end;
    if (update(&s,"end",1) || ferror(stdout)) return 4;
    fprintf(stderr,"{\"inputs\":%"PRIu64",\"frame\":%"PRIu64",\"system\":%"PRIu64",\"pfc\":%"PRIu64",\"dab\":%"PRIu64
        ",\"first_ns\":[%"PRIu64",%"PRIu64",%"PRIu64",%"PRIu64"]",
#ifdef SIM_YS_TASKS
        s.count[INPUT],task_value(&s,"frame",0),task_value(&s,"system",0),task_value(&s,"pfc",0),task_value(&s,"dab",0),
        task_value(&s,"frame",1),task_value(&s,"system",1),task_value(&s,"pfc",1),task_value(&s,"dab",1));
    task_report(&s);
    fputs("}\n",stderr);
#else
        s.count[0],s.count[1],s.count[2],s.count[3],s.count[4],
        s.first[FRAME],s.first[SYSTEM],s.first[PFC],s.first[DAB]);
    fputs("}\n",stderr);
#endif
    return 0;
}
