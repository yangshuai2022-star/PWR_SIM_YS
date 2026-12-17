#include "life_port.h"
#include "lift.h"
#ifdef SIM_YS_TASKS
#include "../sil_cpu.h"
#include "../sil_tasks.h"
#include <generated_tasks.h>
#endif
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
typedef struct { uint64_t ns; int code; double value; } Action;
typedef struct {
    Plant p;
    Entry cache[32];
    uint64_t end,sys_dt,loop_dt,ton,pwm_start,count,blocks,lifted,fallback,zc,oc,tasks,loops;
    unsigned width;
    int pin,request,fast,quiet;
    FILE *pwm;
    uint64_t pulses,first;
    unsigned repeats;
    double high;
#ifdef SIM_YS_TASKS
    SilFlow *flow;
    SilClock clock;
    SilCpu cpu;
    SilTaskStats task_stats[sizeof(sil_specs)/sizeof(sil_specs[0])];
    int cpu_mode;
#endif
} Run;

static void flush(Run *r)
{
    if (r->repeats && r->pwm)
        fprintf(r->pwm,"%"PRIu64",%.9f,%u\n",r->first,r->high,r->repeats);
    r->repeats=0;
}
static void pulses(Run *r,uint64_t t,double high,unsigned count)
{
    if (!(high>0)) return;
    r->pulses+=count;
    if (r->repeats && (t!=r->first+(uint64_t)PERIOD*r->repeats || r->high!=high))
        flush(r);
    if (!r->repeats) { r->first=t; r->high=high; }
    r->repeats+=count;
}
static void off(Run *r,double ns)
{
    if (r->p.mode==HIGH) {
        pulses(r,r->pwm_start,fmin(r->width,ns-r->pwm_start),1);
        r->p.mode=FREE;
    }
}
static int allowed(Run *r,LifeOutput o)
{
    return o.permit && !o.latched && !r->pin;
}
static void log_state(SilFlow *f,Run *r,const char *event)
{
    if (r->quiet) return;
    LifeOutput o=life_read();
    const double *x=f->x;
    printf("%.7f,%s,%.12g,%.12g,%.12g,%.12g,%d,%d,%d,%d,%d,%d,%d,%d,%d,%u,%.8g\n",
        (!strcmp(event,"oc") || !strcmp(event,"zcd")) ? f->time/NS : round(f->time/NS),event,x[0],x[1],x[2],o.reference_v,o.system,o.stage,o.fault,
        o.feed,o.permit,o.latched,r->pin,r->p.mode==HIGH,r->request,o.on_ns,r->p.load);
}
static int propagate(void *ctx,const double *x,double h,double *y)
{
    return advance(&((Run*)ctx)->p,x,h,y);
}
static int guards(void *ctx,double t,const double *x,double *g)
{
    (void)t;
    Plant *p=&((Run*)ctx)->p;
    g[0]=p->mode==FREE?x[1]:1;
    g[1]=p->mode==HIGH?x[1]-p->oc:-1;
    return 1;
}
static double horizon(void *ctx)
{
    return ((Run*)ctx)->p.mode==IDLE ? 100e-6 : PERIOD*NS;
}
static int sync_output(SilFlow *f,Run *r)
{
    LifeOutput o=life_read();
    if (o.feed<0 || o.feed>2 || o.on_ns>18000 || !isfinite(o.reference_v)) return 1;
    r->p.feed=o.feed;
    if (!allowed(r,o)) off(r,f->time/NS);
    return 0;
}
static int root(SilFlow *f,uint64_t mask,void *ctx)
{
    Run *r=ctx;
    if (mask==1 && r->p.mode==FREE && fabs(f->x[1])<1e-6) {
        f->x[1]=0;
        r->p.mode=IDLE;
        ++r->zc;
        log_state(f,r,"zcd");
    } else if (mask==2 && r->p.mode==HIGH && fabs(f->x[1]-r->p.oc)<1e-6) {
        off(r,f->time/NS);
        life_trip(f->time,2);
        if (sync_output(f,r)) return 1;
        ++r->oc;
        log_state(f,r,"oc");
    } else return 1;
    return 0;
}
#ifdef SIM_YS_TASKS
typedef struct { Run *run; unsigned id; } TaskRelease;
typedef struct { Run *run; unsigned id; uint64_t deadline; int used; } TaskInvocation;
typedef struct { Run *run; const Action *actions; size_t len,pos; } InputRelease;
static TaskRelease task_releases[sizeof(sil_specs)/sizeof(sil_specs[0])];
static TaskInvocation task_invocations[SIL_CAPACITY];

static int task_sync(SilClock *clock,TaskInvocation *call)
{
    Run *r=call->run;
    const unsigned id=call->id;
    const char *name=sil_specs[id].name;
    LifeInput in={clock->now,r->flow->x[0],r->flow->x[1],r->flow->x[2],r->request,r->pin};
    SilTaskStats *stats=&r->task_stats[id];
    if (!strcmp(name,"system")) { life_supervise(&in); ++r->tasks; }
    else if (!strcmp(name,"control")) { life_control(&in); ++r->loops; }
    else sil_user_task(id,&in,r->request,r->pin);
    if (!stats->calls) stats->first_ns=clock->now;
    stats->last_ns=clock->now;
    ++stats->calls;
    if (clock->now>call->deadline) ++stats->late;
    call->used=0;
    if (sync_output(r->flow,r)) return sil_fail(clock,SIL_INVALID);
    log_state(r->flow,r,name);
    return 0;
}
static int task_done(SilClock *clock,void *ctx) { return task_sync(clock,ctx); }
static TaskInvocation *task_invocation(Run *r,unsigned id,uint64_t now)
{
    for (unsigned i=0;i<SIL_CAPACITY;i++) if (!task_invocations[i].used) {
        uint64_t relative=sil_specs[id].deadline_ns?sil_specs[id].deadline_ns:sil_specs[id].period_ns;
        if (relative>UINT64_MAX-now) return NULL;
        task_invocations[i]=(TaskInvocation){r,id,now+relative,1};
        return &task_invocations[i];
    }
    return NULL;
}
static int task_release(SilClock *clock,void *ctx)
{
    TaskRelease *release=ctx;
    Run *r=release->run;
    TaskInvocation *call=task_invocation(r,release->id,clock->now);
    ++r->task_stats[release->id].releases;
    if (!call) return sil_fail(clock,SIL_FULL);
    if (!r->cpu_mode) return task_sync(clock,call);
    return sil_submit(clock,&r->cpu,sil_specs[release->id].priority,
                      sil_specs[release->id].cost_ns,call->deadline,task_done,call);
}
static int input_release(SilClock *clock,void *ctx)
{
    InputRelease *input=ctx;
    Run *r=input->run;
    do {
        const Action u=input->actions[input->pos++];
        const char *why;
        if (u.code==0) {
            int rising=!r->pin && u.value!=0;
            r->pin=(int)u.value;
            if (rising) {
                off(r,clock->now);
                life_trip(clock->now*NS,1);
            }
            why=r->pin?"trip":"clear";
        } else if (u.code==1) {
            r->p.load=u.value;
            why="load";
        } else {
            r->request=(int)u.value;
            why="request";
        }
        if (sync_output(r->flow,r)) return sil_fail(clock,SIL_INVALID);
        log_state(r->flow,r,why);
    } while (input->pos<input->len && input->actions[input->pos].ns==clock->now);
    if (input->pos<input->len)
        return sil_post(clock,input->actions[input->pos].ns,0,0,input_release,input);
    return 0;
}
static int task_advance(void *ctx,uint64_t from,uint64_t to)
{
    Run *r=ctx;
    if (fabs(r->flow->time-from*NS)>0.5e-9 || flow_until(r->flow,to*NS,100e-6)) return 1;
    if (r->p.mode==HIGH && to==r->ton) off(r,to);
    if (r->flow->x[1]<-1e-7 || r->flow->x[0]<-1e-7 || r->flow->x[2]<-1e-7 ||
        (r->p.mode==HIGH && r->flow->x[1]>r->p.oc+1e-6)) return 1;
    return 0;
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
static int step_tasks(SilFlow *flow,Run *r,const Action *actions,size_t len)
{
    InputRelease input={r,actions,len,0};
    r->flow=flow;
    r->cpu_mode=sil_specs[0].cost_ns>0;
    if (!task_specs_valid(r->end)) return 1;
    if (len && sil_post(&r->clock,actions[0].ns,0,0,input_release,&input)) return 1;
    for (unsigned i=0;i<sizeof(sil_specs)/sizeof(sil_specs[0]);i++) {
        task_releases[i]=(TaskRelease){r,i};
        if (sil_post(&r->clock,sil_specs[i].phase_ns,sil_specs[i].period_ns,
                     sil_specs[i].priority+1,task_release,&task_releases[i])) return 1;
    }
    uint64_t t=0;
    if (sil_until(&r->clock,0,task_advance,r)) return 2;
    for (;;) {
        if (r->p.mode==HIGH && t==r->ton) off(r,t);
        LifeOutput output=life_read();
        if (allowed(r,output) && output.on_ns && t%PERIOD==0) {
            if (flow->x[1]>=r->p.oc) return 3;
            r->width=output.on_ns;
            r->pwm_start=t;
            r->ton=t+output.on_ns;
            r->p.mode=HIGH;
            ++r->count;
        }
        if (t==r->end) {
            off(r,t);
            log_state(flow,r,"end");
            return 0;
        }
        uint64_t next=(t/PERIOD+1)*PERIOD;
        if (r->p.mode==HIGH && r->ton<next) next=r->ton;
        if (next>r->end) next=r->end;
        if (next<=t || sil_until(&r->clock,next,task_advance,r)) return 4;
        t=next;
    }
}
static void task_report(const Run *r)
{
    const size_t n=sizeof(sil_specs)/sizeof(sil_specs[0]);
    fputs(",\"task_stats\":{",stderr);
    for (size_t i=0;i<n;i++) {
        const SilTaskStats *x=&r->task_stats[i];
        fprintf(stderr,"%s\"%s\":{\"calls\":%"PRIu64",\"first_ns\":",i?",":"",sil_specs[i].name,x->calls);
        if (x->calls) fprintf(stderr,"%"PRIu64,x->first_ns); else fputs("null",stderr);
        fputs(",\"last_ns\":",stderr);
        if (x->calls) fprintf(stderr,"%"PRIu64,x->last_ns); else fputs("null",stderr);
        fprintf(stderr,",\"releases\":%"PRIu64",\"late\":%"PRIu64"}",x->releases,x->late);
    }
    fprintf(stderr,"},\"preemptions\":%"PRIu64,r->cpu.preemptions);
}
#endif
static int step(SilFlow *f,Run *r,const Action *a,size_t len)
{
    uint64_t t=0,sys=0,loop=0;
    size_t pos=0;
    for (;;) {
        if (r->p.mode==HIGH && t==r->ton) off(r,t);
        while (pos<len && a[pos].ns==t) {
            const Action u=a[pos++];
            const char *why;
            if (u.code==0) {
                int rising=!r->pin && u.value!=0;
                r->pin=(int)u.value;
                if (rising) {
                    off(r,t);
                    life_trip(f->time,1);
                }
                why=r->pin?"trip":"clear";
            } else if (u.code==1) {
                r->p.load=u.value;
                why="load";
            } else {
                r->request=(int)u.value;
                why="request";
            }
            if (sync_output(f,r)) return 2;
            log_state(f,r,why);
        }
        LifeInput in={t,f->x[0],f->x[1],f->x[2],r->request,r->pin};
        int called=0;
        if (t==sys) {
            life_supervise(&in);
            sys+=r->sys_dt;
            ++r->tasks;
            if (sync_output(f,r)) return 2;
            log_state(f,r,"system");
        }
        if (t==loop) {
            life_control(&in);
            loop+=r->loop_dt;
            ++r->loops;
            if (sync_output(f,r)) return 2;
            called=1;
        }
        if (t==r->end) {
            if (called) log_state(f,r,"control");
            off(r,t);
            log_state(f,r,"end");
            return 0;
        }
        uint64_t next=sys<loop?sys:loop;
        if (pos<len && a[pos].ns<next) next=a[pos].ns;
        if (next>r->end) next=r->end;
        LifeOutput o=life_read();
        int switching=allowed(r,o) && o.on_ns;
        int start=switching && t%PERIOD==0;
        if (start) {
            if (f->x[1]>=r->p.oc) return 3;
            r->width=o.on_ns;
            r->pwm_start=t;
            r->ton=t+o.on_ns;
            r->p.mode=HIGH;
            ++r->count;
        }
        if (called) log_state(f,r,"control");
        unsigned n=(unsigned)((next-t)/PERIOD);
        if (r->fast && start && n>=2) {
            const Entry *e=prepare(r->cache,r->p,o.on_ns);
            double candidate[3];
            if (certify(r->p,e,f->x,n,candidate)) {
                pulses(r,t,o.on_ns,n);
                r->count+=n-1;
                ++r->blocks;
                r->lifted+=n;
                t+=(uint64_t)n*PERIOD;
                f->time=t*NS;
                memcpy(f->x,candidate,sizeof(candidate));
                r->p.mode=FREE;
                continue;
            }
            ++r->fallback;
        }
        if (switching || r->p.mode==HIGH) {
            uint64_t edge=r->p.mode==HIGH ? r->ton : (t/PERIOD+1)*PERIOD;
            if (edge<next) next=edge;
        }
        if (next<=t || flow_until(f,next*NS,100e-6)) return 4;
        if (f->x[1]<-1e-7 || f->x[0]<-1e-7 || f->x[2]<-1e-7 ||
            (r->p.mode==HIGH && f->x[1]>r->p.oc+1e-6)) return 5;
        t=next;
    }
}
int main(int argc,char **argv)
{
    Run r={.p={.load=6}};
    size_t len;
    if (argc!=3 || (strcmp(argv[1],"cycle") && strcmp(argv[1],"lift"))) return 1;
    r.fast=!strcmp(argv[1],"lift");
    r.quiet=!strcmp(argv[2],"-");
    if (scanf("%"SCNu64"%"SCNu64"%"SCNu64"%lf%zu",&r.end,&r.sys_dt,&r.loop_dt,&r.p.oc,&len)!=5 ||
        !r.end || r.end>60000000000ULL || !r.sys_dt || !r.loop_dt ||
        r.sys_dt%PERIOD || r.loop_dt%PERIOD || !(r.p.oc>0) || len>4096) return 1;
    Action a[4096];
    for (size_t j=0;j<len;j++) {
        if (scanf("%"SCNu64"%d%lf",&a[j].ns,&a[j].code,&a[j].value)!=3 ||
            a[j].ns>r.end || a[j].code<0 || a[j].code>2 || !isfinite(a[j].value) ||
            (j && a[j].ns<a[j-1].ns) ||
            (a[j].code==1 ? a[j].value<1 : (a[j].value!=0 && a[j].value!=1))) return 1;
    }
    if (!r.quiet) {
        r.pwm=fopen(argv[2],"w");
        if (!r.pwm) return 1;
        fprintf(r.pwm,"start_ns,on_ns,count\n");
        puts("ns,event,bus_v,current_a,output_v,reference_v,system,stage,fault,feed,permit,latched,pin,gate,request,on_ns,load_ohm");
    }
    SilFlow f={.model={.dim=3,.num_guards=2,.user_data=&r,.eval_guards=guards},
        .map=propagate,.dispatch=root,.horizon=horizon};
    const double x0[3]={0};
    if (flow_init(&f,NULL,x0,1)) return 1;
    life_init();
    clock_t t0=clock();
#ifdef SIM_YS_TASKS
    r.fast=0;
    int rc=step_tasks(&f,&r,a,len);
#else
    int rc=step(&f,&r,a,len);
#endif
    flush(&r);
    double ms=(clock()-t0)*1000.0/CLOCKS_PER_SEC;
    if (r.pwm && fclose(r.pwm)) return 1;
    if (rc || r.count!=r.pulses || ferror(stdout)) {
        fprintf(stderr,"simulation failed rc=%d at %.9f ns\n",rc,f.time/NS);
        return 2;
    }
    fprintf(stderr,"{\"cpu_ms\":%.6f,\"tasks\":%"PRIu64",\"loops\":%"PRIu64",\"pulses\":%"PRIu64
        ",\"lifted\":%"PRIu64",\"blocks\":%"PRIu64",\"fallback\":%"PRIu64",\"oc\":%"PRIu64
        ",\"zcd\":%"PRIu64",\"steps\":%"PRIu64,ms,r.tasks,r.loops,r.pulses,r.lifted,
        r.blocks,r.fallback,r.oc,r.zc,f.stats.accepted_steps);
#ifdef SIM_YS_TASKS
    task_report(&r);
#endif
    fputs("}\n",stderr);
    return 0;
}
