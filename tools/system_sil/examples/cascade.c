/* Two synchronous buck stages, one physical bus. Ideal switches with loss in L.
 * tick=1/60 MHz. CPU completion is separate from PWM shadow load. */
#include "../sil_cpu.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { HZ=60000000, MS=60000, STOP=22*MS, TRIP=12*MS+137 };
enum { PROTECT=1, MODE=2, ZERO=3, EDGE=4, ADC=5, POLL=6 };
typedef struct Rig Rig;
typedef struct {
    Rig *rig;
    unsigned id, period, gate, active, shadow, samples, writes;
    double error, current, feed, integ;
} Stage;
struct Rig {
    double x[4], load_r;
    Stage a,b;
    SilCpu cpu;
    int mode, switched, pin, latch, state;
    unsigned max_step, overruns;
};

static double ratio(const Stage *p)
{
    if (p->rig->latch) return 0.0;
    return p->rig->switched?(double)p->gate:(double)p->active/p->period;
}

static void log_point(const Rig *m,uint64_t t,const char *why)
{
    printf("%llu,%s,%d,%d,%d,%d,%.10f,%.10f,%.10f,%.10f,%.7f,%.7f,%u,%u,%u,%u\n",
           (unsigned long long)t,why,m->state,m->switched,m->pin,m->latch,
           m->x[0],m->x[1],m->x[2],m->x[3],ratio(&m->a),ratio(&m->b),
           m->a.active,m->b.active,m->a.shadow,m->b.shadow);
}

static void rhs(const Rig *m,const double x[],double f[])
{
    const double a=ratio(&m->a),b=ratio(&m->b);
    f[0]=(48*a-x[1]-0.12*x[0])/220e-6;
    f[1]=(x[0]-b*x[2]-x[1]/120)/470e-6;
    f[2]=(x[1]*b-x[3]-0.09*x[2])/330e-6;
    f[3]=(x[2]-x[3]/m->load_r)/330e-6;
}

/* Explicit midpoint, always stop at the next posted event. */
static int advance(void *user,uint64_t from,uint64_t to)
{
    Rig *m=user;
    while (from<to) {
        uint64_t dt=to-from;
        if (dt>m->max_step) dt=m->max_step;
        double f[4],mid[4],h=(double)dt/HZ;
        rhs(m,m->x,f);
        for (int k=0;k<4;k++) mid[k]=m->x[k]+0.5*h*f[k];
        rhs(m,mid,f);
        for (int k=0;k<4;k++) {
            m->x[k]+=h*f[k];
            if (!isfinite(m->x[k])) return 10;
        }
        /* When tripped, diode freewheel blocks reverse inductor current. */
        if (m->latch) {
            m->x[0]=fmax(0,m->x[0]);
            m->x[2]=fmax(0,m->x[2]);
        }
        from+=dt;
    }
    return 0;
}

static int write_shadow(SilClock *s,void *arg)
{
    Stage *p=arg;
    const double dt=(double)p->period/HZ;
    ++p->writes;
    if (p->rig->latch) {
        p->shadow=0;
        p->integ=0;
    } else {
        p->integ=fmin(0.2,fmax(-0.2,p->integ+dt*15*p->error));
        double u=p->feed+p->integ+0.025*p->error-0.045*p->current;
        p->shadow=(unsigned)lround(p->period*fmin(0.95,fmax(0.0,u)));
    }
    if (s->now>=TRIP-1000 && s->now<TRIP+3000)
        log_point(p->rig,s->now,p->id?"write_B":"write_A");
    return 0;
}

static int eoc(SilClock *s,void *arg)
{
    Stage *p=arg;
    return sil_submit(s,&p->rig->cpu,p->id, p->id?240:120,
                      s->now+p->period-48,write_shadow,p);
}

static int falling(SilClock *s,void *arg)
{
    Stage *p=arg;
    p->gate=0;
    log_point(p->rig,s->now,p->id?"fall_B":"fall_A");
    return 0;
}

static int zero(SilClock *s,void *arg)
{
    Stage *p=arg;
    Rig *m=p->rig;
    if (p->samples!=p->writes) {
        ++m->overruns;
        return 11;
    }
    ++p->samples;
    p->active=m->latch?0:p->shadow;
    p->gate=p->active!=0;
    if (m->switched && p->gate && p->active<p->period &&
        sil_post(s,s->now+p->active,0,EDGE,falling,p)) return s->error;
    /* ADC captures here. EOC 0.8 us later. */
    double target=(p->id?12.0:24.0);
    p->feed=target/fmax(p->id?m->x[1]:48.0,18.0);
    p->error=target-m->x[2*p->id+1];
    p->current=m->x[2*p->id];
    log_point(m,s->now,p->id?"zero_B":"zero_A");
    return sil_post(s,s->now+48,0,ADC,eoc,p);
}

static int change(SilClock *s,void *arg)
{
    Rig *m=arg;
    const char *name="load";
    switch (s->now) {
    case 6*MS:
        m->load_r=4;
        break;
    case 10*MS:
    case 16*MS:
        log_point(m,s->now,"before_model");
        m->switched=m->mode==1 || (m->mode==2 && s->now==10*MS);
        name="model";
        break;
    case TRIP:
        m->pin=m->latch=1;
        m->a.gate=m->b.gate=0;
        name="trip";
        break;
    case TRIP+90:
        m->pin=0;
        name="clear_pin";
        break;
    case 12*MS+6000:
        if (m->pin || m->state!=1) return 12;
        m->latch=0;
        name="reset";
        break;
    default: return 13;
    }
    log_point(m,s->now,name);
    return 0;
}

static int supervisor(SilClock *s,void *arg)
{
    Rig *m=arg;
    m->state=m->latch;
    log_point(m,s->now,"supervisor");
    return 0;
}

static int sample(SilClock *s,void *arg)
{
    log_point(arg,s->now,"sample");
    return 0;
}

int main(int argc,char **argv)
{
    if (argc!=3) return 2;
    Rig m={.x={1.2,24,2,12},.load_r=6,.mode=atoi(argv[1]),
           .max_step=(unsigned)atoi(argv[2])};
    if (m.mode<0 || m.mode>2 || !m.max_step || m.max_step>600) return 2;
    m.switched=m.mode==1;
    m.a=(Stage){.rig=&m,.period=1000,.shadow=500};
    m.b=(Stage){.rig=&m,.id=1,.period=2400,.shadow=1200};
    SilClock s={0};
    sil_task(&s,HZ,60000,0,ZERO,zero,&m.a);
    sil_task(&s,HZ,25000,0,ZERO,zero,&m.b);
    sil_task(&s,HZ,10000,3000,POLL,supervisor,&m);
    sil_task(&s,HZ,200000,0,POLL,sample,&m);
    const uint64_t times[]={6*MS,10*MS,TRIP,TRIP+90,12*MS+6000,16*MS};
    for (unsigned i=0;i<sizeof times/sizeof times[0];i++)
        sil_post(&s,times[i],0,i==1 || i==5?MODE:PROTECT,change,&m);
    puts("tick,event,state,switched,pin,latch,i1,vbus,i2,vout,q1,q2,active1,active2,shadow1,shadow2");
    if (sil_until(&s,STOP-1,advance,&m)) return 3;
    log_point(&m,s.now,"end");
    fprintf(stderr,"{\"a\":%u,\"b\":%u,\"writes\":%llu,\"late\":%llu,\"preemptions\":%llu,\"overrun\":%u}\n",
            m.a.samples,m.b.samples,(unsigned long long)m.cpu.completed,
            (unsigned long long)m.cpu.late,(unsigned long long)m.cpu.preemptions,m.overruns);
    return m.cpu.late || m.cpu.n || ferror(stdout);
}
