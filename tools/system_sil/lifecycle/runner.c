#include "life_port.h"
#include "lift.h"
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
    int rc=step(&f,&r,a,len);
    flush(&r);
    double ms=(clock()-t0)*1000.0/CLOCKS_PER_SEC;
    if (r.pwm && fclose(r.pwm)) return 1;
    if (rc || r.count!=r.pulses || ferror(stdout)) {
        fprintf(stderr,"simulation failed rc=%d at %.9f ns\n",rc,f.time/NS);
        return 2;
    }
    fprintf(stderr,"{\"cpu_ms\":%.6f,\"tasks\":%"PRIu64",\"loops\":%"PRIu64",\"pulses\":%"PRIu64
        ",\"lifted\":%"PRIu64",\"blocks\":%"PRIu64",\"fallback\":%"PRIu64",\"oc\":%"PRIu64
        ",\"zcd\":%"PRIu64",\"steps\":%"PRIu64"}\n",ms,r.tasks,r.loops,r.pulses,r.lifted,
        r.blocks,r.fallback,r.oc,r.zc,f.stats.accepted_steps);
    return 0;
}
