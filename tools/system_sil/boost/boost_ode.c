/* Shared host for peak-current stages and a loaded LLC tank. */
#include "../sil_flow.h"
#include "user_port.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <inttypes.h>

#define NS 1e-9
enum Topology { BOOST, BUCK, PFC, LLC };
#define TRIP_A 3.4

enum Mode { ON, CHARGE, DIODE, FALL, RISE };
enum Root { PEAK=1, CLAMP=2, ZERO=4, TURN=8, FAST=16 };
typedef struct {
    double vin,limit,max_ns,amp;
    double source,bus,l,c,r,peak;
    int line;
    enum Topology plant;
    int fast,drive,refined;
    uint64_t center,half,period,reset,stop,restart,end;
    enum Mode mode;
    int pin, raw, started;
    SilFlow *trace;
    unsigned max_newton,adc_hits, roots;
} Circuit;

#include "tank.h"

static const char *const modes[]={"ON","CHARGE","DIODE","FALL","RISE"};

static double noise(const Circuit *m,double t)
{
    return m->amp*fmax(0.0,1.0-fabs(t/NS-(double)m->center)/m->half);
}
static int rhs(void *ctx,double t,const double *x,double *f,double *jac)
{
    (void)t;
    Circuit *m=ctx;
    if (m->plant==LLC) return tank_rhs(m,x,f,jac);
    const int free_node=m->mode!=ON && m->mode!=DIODE;
    if (f) {
        f[0]=(m->source-m->r*x[0]-x[1])/m->l;
        f[1]=free_node?x[0]/m->c:0;
    }
    if (jac) {
        jac[0]=-m->r/m->l; jac[1]=-1.0/m->l;
        jac[2]=free_node?1.0/m->c:0; jac[3]=0;
    }
    return 1;
}

/* Vds is the common coordinate. For Buck, Vds = Vin - Vsw. */
static int propagate(void *ctx,const double *x,double t,double *y)
{
    Circuit *m=ctx;
    if (m->plant==LLC) return tank_step(m,x,t,y);
    double v=x[1]-m->source;
    if (m->mode==ON || m->mode==DIODE) {
        y[0]=x[0]+(x[0]+v/m->r)*expm1(-t*m->r/m->l);
        y[1]=x[1];
    } else {
        double a=m->r/(2*m->l),w=sqrt(1/(m->l*m->c)-a*a);
        double h=sin(w*t)/w,d=exp(-a*t),c=cos(w*t);
        y[0]=d*((c-a*h)*x[0]-v*h/m->l);
        y[1]=m->source+d*((c+a*h)*v+x[0]*h/m->c);
    }
    return 1;
}
static double sense(const Circuit *m,double t,const double *x)
{
    return (m->plant==LLC ? fabs(x[0]) : x[0])+noise(m,t);
}
static int margins(void *ctx,double t,const double *x,double *g)
{
    Circuit *m=ctx;
    g[4]=sense(m,t,x)-TRIP_A;
    if (m->plant==LLC) {
        g[0]=g[1]=g[3]=1;
        g[2]=x[0];
        return 1;
    }
    g[0]=m->mode==ON ? x[0]-m->limit : -1;
    g[1]=m->mode==CHARGE ? x[1]-m->bus : -1;
    g[2]=m->mode==DIODE ? x[0] : 1;
    /* After diode release, dVsw/dt = iL/C. FALL arms the valley, RISE the crest. */
    g[3]=(m->mode==FALL || m->mode==RISE) ? x[0] : 1;
    return 1;
}
static void record(SilFlow *s,Circuit *m,const char *what)
{
    const double *x=flow_state(s);
    double t=flow_time(s);
    UserStatus u=user_read();
    int llc=m->plant==LLC;
    const char *mode=llc?(m->drive>0?"POS":(m->drive<0?"NEG":"OFF")):modes[m->mode];
    printf("%.9f,%s,%s,%.12g,%.12g,%.12g,%d,%d,%d,%d,%d",
           t/NS,what,mode,x[0],x[1],sense(m,t,x),
           llc?m->drive!=0:m->mode==ON,m->pin,u.latched,u.state,u.permit);
    if (llc) printf(",%.12g",x[2]);
    if (m->line) printf(",%.12g,%.12g",m->source,m->limit);
    putchar('\n');
}
static void sample(SilFlow *s,void *ctx) { record(s,ctx,"sample"); }
static void enable(SilFlow *s,Circuit *m)
{
    flow_state(s)[1]=0;
    m->mode=ON;
    record(s,m,"gate_on");
}
static int allowed(const Circuit *m)
{
    UserStatus u=user_read();
    return u.permit && !u.latched && !m->pin;
}

static int on_root(SilFlow *s,uint64_t mask,void *ctx)
{
    Circuit *m=ctx;
    double *x=flow_state(s);
    const enum Mode old=m->mode;
    ++m->roots;
    if (mask&FAST) {
        m->pin=!m->pin;
        if (m->pin) {
            m->drive=0;
            if (m->mode==ON) m->mode=CHARGE;
            user_trip(flow_time(s));
        }
        record(s,m,m->pin?"trip":"pin_clear");
    }
    if (m->plant==LLC) {
        if (mask&ZERO) {
            if (fabs(x[0])>1e-5) return 1;
            x[0]=0;
            record(s,m,"zcd");
        }
        return (mask&~(FAST|ZERO))!=0;
    }
    if (mask&PEAK) {
        if (old!=ON) return 1;
        m->mode=CHARGE;
        record(s,m,"peak");
    }
    if (mask&CLAMP) {
        if (old!=CHARGE) return 1;
        x[1]=m->bus;
        m->mode=DIODE;
        record(s,m,"diode");
    }
    if (mask&ZERO) {
        if (old!=DIODE || fabs(x[0])>1e-5) return 1;
        x[0]=0;
        m->mode=FALL;
        record(s,m,"zcd");
    }
    if (mask&TURN) {
        if (fabs(x[0])>1e-5) return 1;
        x[0]=0;
        if (old==FALL && x[1]<m->source) {
            m->mode=RISE;
            record(s,m,"valley");
            if (allowed(m)) enable(s,m);
        } else if (old==RISE && x[1]>m->source) {
            m->mode=FALL;
            record(s,m,"crest");
        } else return 1;
    }
    return 0;
}
static double step_limit(void *ctx)
{
    const Circuit *m=ctx;
    if (m->plant==LLC) return (m->fast?200.0:2.0)*NS;
    if (m->mode==ON || m->mode==DIODE) {
        if (m->refined) return (m->plant==PFC?5.0:10.0)*NS;
        if (!m->fast && m->line) return 20.0*NS;
        return m->max_ns*NS;
    }
    /* Bound accumulated LC phase drift while preserving long RL steps. */
    double scale=m->line ? 0.001 : 0.0025;
    if (m->refined) scale=m->plant==PFC ? 0.00025 : 0.0005;
    return (m->fast?0.5:scale)*sqrt(m->l*m->c);
}
static void diag(void *ctx,const SimStepDiag *d)
{
    Circuit *m=ctx;
    if (m->trace) record(m->trace,m,"sample");
    if (d->newton_iters_step>m->max_newton) m->max_newton=d->newton_iters_step;
}

/* Bound the support of the injected waveform only. Neither support edge nor
 * the apex is a protection command. FAST depends on the solved current. */
static double support(void *ctx,uint64_t k)
{
    Circuit *m=ctx;
    return (double)m->half-fabs((double)k-(double)m->center);
}
static int bounds(void *ctx,uint64_t a,uint64_t b,double *lo,double *hi)
{
    Circuit *m=ctx;
    const double x=support(ctx,a), y=support(ctx,b);
    *lo=fmin(x,y);
    *hi=(a<=m->center && b>=m->center)?(double)m->half:fmax(x,y);
    return 0;
}
static int run(SilFlow *s,Circuit *m)
{
    uint64_t cuts[3]={0};
    unsigned nc=0;
    if (m->amp>0 && !m->raw) {
        SilGuard g={support,m,m->end,0,NULL,NULL,0};
        SilChannel c={&g,bounds};
        uint64_t begin;
        if (sil_input_boundary(&c,m->end,&begin)!=1) return 2;
        cuts[nc++]=begin;
        cuts[nc++]=m->center;
        cuts[nc++]=m->center+(m->center-begin);
    }
    uint64_t task=0,k=0,edge=m->plant==LLC ? 0 : UINT64_MAX;
    uint64_t line=m->line ? 5000 : UINT64_MAX;
    int reset_sent=0;
    for (;;) {
        if (k==line) {
            /* From the positive mains crest, sample input and current reference
             * every 5 us. An already exceeded new limit trips on the update. */
            double factor=cos(2*acos(-1.0)*50*k*NS);
            m->source=m->vin*factor;
            m->limit=m->peak*factor;
            if (!m->started) flow_state(s)[1]=m->source;
            if (m->mode==ON && flow_state(s)[0]>=m->limit) {
                m->mode=CHARGE;
                record(s,m,"peak_update");
            }
            record(s,m,"line");
            flow_invalidate(s);
            line+=5000;
        }
        if (task==k) {
            const double *x=flow_state(s);
            int reset=!reset_sent && k>=m->reset;
            reset_sent|=reset;
            double switch_v=m->plant==BUCK ? m->vin-x[1] : x[1];
            if (m->plant==LLC) switch_v=m->drive*m->vin;
            UserInputs in={k,x[0],switch_v, k<m->stop || k>=m->restart,reset,m->pin};
            user_task(&in);
            if (m->pin) ++m->adc_hits;
            if (!allowed(m)) {
                if (m->mode==ON) m->mode=CHARGE;
                m->drive=0;
            }
            record(s,m,reset?"reset":"task");
            if (m->plant!=LLC && !m->started && allowed(m)) {
                enable(s,m);
                m->started=1;
            }
            flow_invalidate(s);
            task+=m->period;
        }
        if (edge==k) {
            if (allowed(m)) {
                m->drive=((k/5000)%2)?-1:1;
                record(s,m,"bridge");
                flow_invalidate(s);
            }
            edge+=5000;
        }
        if (k==m->end) break;
        uint64_t next=task<m->end?task:m->end;
        if (line<next) next=line;
        if (edge<next) next=edge;
        for (unsigned j=0;j<nc;j++)
            if (cuts[j]>k && cuts[j]<next) next=cuts[j];
        int rc=flow_until(s,(double)next*NS,m->max_ns*NS);
        if (rc) {
            fprintf(stderr,"integration rc=%d at %.9f ns, mode %s\n",rc,
                    flow_time(s)/NS,modes[m->mode]);
            return 3;
        }
        const double margin=sense(m,flow_time(s),flow_state(s))-TRIP_A;
        if (!m->raw && ((margin>0.0002 && !m->pin) || (margin< -0.0002 && m->pin))) {
            fprintf(stderr,"guard inconsistent at %"PRIu64" ns\n",next);
            return 4;
        }
        k=next;
    }
    record(s,m,"end");
    return 0;
}

int main(int argc,char **argv)
{
    Circuit m={.mode=FALL};
    if (argc<3 || argc>4 || (argc==4 && strcmp(argv[3],"--unbounded"))) return 1;
    m.raw=argc==4;
    m.fast=!strcmp(argv[2],"fast");
    m.refined=!strcmp(argv[2],"refined");
    if (!m.fast && !m.refined && strcmp(argv[2],"ode")) return 1;
    if (scanf("%lf%lf%lf%lf%"SCNu64"%"SCNu64"%"SCNu64"%"SCNu64"%"SCNu64"%"SCNu64"%"SCNu64,
              &m.vin,&m.limit,&m.max_ns,&m.amp,&m.center,&m.half,&m.period,
              &m.reset,&m.stop,&m.restart,&m.end)!=11) return 1;
    m.source=m.vin;
    m.r=0.4;
    if (!strcmp(argv[1],"boost") && m.vin>=16 && m.vin<=22) {
        m.plant=BOOST; m.bus=30; m.l=40e-6; m.c=1e-9;
    } else if (!strcmp(argv[1],"buck") && m.vin>=28 && m.vin<=36) {
        m.plant=BUCK; m.source=m.vin-12; m.bus=m.vin; m.l=22e-6; m.c=680e-12;
    } else if ((!strcmp(argv[1],"pfc") && m.vin>=220 && m.vin<=320) ||
               (!strcmp(argv[1],"pfc_crest") && m.vin>=280 && m.vin<=320 && m.end<=2000000)) {
        m.line=!strcmp(argv[1],"pfc_crest"); m.peak=m.limit;
        m.plant=PFC; m.bus=400; m.l=350e-6; m.c=220e-12;
    } else if (!strcmp(argv[1],"llc") && m.vin>=8 && m.vin<=16) {
        m.plant=LLC; m.source=0;
    } else return 1;
    if (!(m.limit>=1 && m.limit<=3 &&
          m.max_ns>=0.01 && m.max_ns<=100000 && m.amp>=0 && m.amp<=10 &&
          m.end>0 && m.end<=100000000 && m.period>0 && m.period<=m.end &&
          m.center>m.half && m.half>=1 && m.center<m.end && m.half<m.end-m.center))
        return 1;
    if (m.fast && m.amp>0 && m.half>35) return 1;
    user_init();
    const double x0[3]={0,m.source,0};
    SimModel model={.dim=m.plant==LLC?3:2,.num_guards=5,.user_data=&m,.eval_rhs_jac=rhs,.eval_guards=margins};
    SimSolverConfig cfg=sim_ys_solver_default_config();
    cfg.atol[2]=1e-8; cfg.rtol=1e-7; cfg.atol[0]=1e-8; cfg.atol[1]=1e-4;
    cfg.initial_step=10*NS; cfg.max_step=m.max_ns*NS;
    cfg.min_step=1e-15; cfg.event_tol_s=(m.refined || m.line)?1e-15:1e-13;
    SilFlow f={.model=model,.map=propagate,.horizon=step_limit,.dispatch=on_root};
    if (flow_init(&f,&cfg,x0,m.fast)) return 2;
    if (getenv("SIL_WAVE")) { m.trace=&f; f.sample=sample; }
    if (f.ode) sim_ys_solver_set_diag_callback(f.ode,diag,&m);
    printf("ns,event,mode,i_a,vsw_v,sense_a,gate,pin,latch,state,permit%s\n",
           m.plant==LLC?",imag_a":(m.line?",line_v,limit_a":""));
    int rc=run(&f,&m);
    SimStats stats=f.stats;
    SimVvMetrics vv={0};
    if (f.ode) {
        sim_ys_solver_stats(f.ode,&stats);
        sim_ys_solver_get_vv_metrics(f.ode,&vv);
        sim_ys_solver_destroy(f.ode);
    }
    fprintf(stderr,"{\"accepted\":%"PRIu64",\"error_reject\":%"PRIu64",\"newton_reject\":%"PRIu64
            ",\"event_retry\":%"PRIu64",\"events\":%"PRIu64",\"zeno\":%"PRIu64
            ",\"min_ns\":%.12g,\"max_ns\":%.12g,\"newton_max\":%u,\"adc_hits\":%u}\n",
            stats.accepted_steps,stats.rejected_error,stats.rejected_newton,stats.rejected_event,
            stats.events_located,vv.zeno_events,stats.min_step_used/NS,stats.max_step_used/NS,
            m.max_newton,m.adc_hits);
    return rc || ferror(stdout);
}
