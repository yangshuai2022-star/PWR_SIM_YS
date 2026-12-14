#ifndef SIL_LIFT_H
#define SIL_LIFT_H
#include "../sil_flow.h"
#include <string.h>

/* Dynamics of the shared bus, inductor and output capacitor. */
#define CIN 0.001
#define LBUCK 0.000220
#define COUT 0.000470
#define RL 0.08
#define PERIOD 20000u
#define NS 1e-9
enum { IDLE, HIGH, FREE };
typedef struct {
    int mode,feed;
    double load,oc;
} Plant;
typedef struct { double a[3][4]; } Affine;
typedef struct {
    unsigned pulse;
    int feed;
    double load;
    Affine on,cycle;
} Entry;

/* The fourth coordinate carries the constant source term. */
static PwlState terms(const void *ctx,PwlState x,int affine)
{
    const Plant *p=ctx;
    (void)affine;
    double v=x.y[0],i=x.y[1],o=x.y[2];
    double g=p->feed==2?4.0:(p->feed==1?1.0/22:0);
    int high=p->mode==HIGH;
    return (PwlState){{((48*x.y[3]-v)*g-v/220-high*i)/CIN,
        p->mode==IDLE ? 0 : (high*v-RL*i-o)/LBUCK,
        (i-o/p->load)/COUT,0,0}};
}
static int advance(const Plant *p,const double *x,double dt,double *y)
{
    PwlState z=sim_ys_pwl_at(terms,p,(PwlState){{x[0],x[1],x[2],1,0}},dt);
    for (int k=0;k<3;k++) y[k]=z.y[k];
    return 1;
}
static void apply_map(const Affine *m,const double *x,double *y)
{
    for (int j=0;j<3;j++) {
        const double *a=m->a[j];
        y[j]=a[0]*x[0]+a[1]*x[1]+a[2]*x[2]+a[3];
    }
}
static Affine compose(const Affine *a,const Affine *b)
{
    Affine c={0};
    for (int i=0;i<3;i++)
        for (int j=0;j<4;j++) {
            c.a[i][j]=j==3?a->a[i][3]:0;
            for (int k=0;k<3;k++) c.a[i][j]+=a->a[i][k]*b->a[k][j];
        }
    return c;
}
static Entry *prepare(Entry *cache,Plant p,unsigned pulse)
{
    Entry *e=cache+(pulse/5)%32;
    if (e->pulse==pulse && e->feed==p.feed && e->load==p.load) return e;
    e->pulse=pulse;
    e->feed=p.feed;
    e->load=p.load;
    for (int j=0;j<4;j++) {
        PwlState col={{0}};
        col.y[j]=1;
        p.mode=HIGH;
        col=sim_ys_pwl_at(terms,&p,col,pulse*NS);
        for (int k=0;k<3;k++) e->on.a[k][j]=col.y[k];
        p.mode=FREE;
        col=sim_ys_pwl_at(terms,&p,col,(PERIOD-pulse)*NS);
        for (int k=0;k<3;k++) e->cycle.a[k][j]=col.y[k];
    }
    return e;
}
static double energy_norm(const double *x)
{
    return sqrt(CIN*x[0]*x[0]+LBUCK*x[1]*x[1]+COUT*x[2]*x[2]);
}
/* With fixed feed and load, differences in trajectories are passive in
 * the energy norm. The same is true for the derivative within each phase.
 * Certify both monotonicity and guard clearance before committing a block. */
static int certify(Plant p,const Entry *e,const double *x,unsigned n,double *result)
{
    double peak[3],next[3],delta[3];
    apply_map(&e->on,x,peak);
    apply_map(&e->cycle,x,next);
    for (int k=0;k<3;k++) delta[k]=next[k]-x[k];
    double drift=(n-1)*energy_norm(delta)+1e-10;
    double di=drift/sqrt(LBUCK);
    if (!(fmin(x[1],next[1])>di && peak[1]+di<p.oc)) return 0;
    p.mode=HIGH;
    PwlState slope=terms(&p,(PwlState){{x[0],x[1],x[2],1,0}},1);
    double r=drift+e->pulse*NS*energy_norm(slope.y);
    if (!(x[0]-r/sqrt(CIN)>x[2]+r/sqrt(COUT)+RL*(x[1]+r/sqrt(LBUCK)))) return 0;
    p.mode=FREE;
    slope=terms(&p,(PwlState){{peak[0],peak[1],peak[2],1,0}},1);
    r=drift+(PERIOD-e->pulse)*NS*energy_norm(slope.y);
    if (!(peak[2]>r/sqrt(COUT))) return 0;
    Affine power=e->cycle;
    memcpy(result,x,3*sizeof(double));
    while (n) {
        if (n&1) {
            apply_map(&power,result,next);
            memcpy(result,next,sizeof(next));
        }
        n>>=1;
        if (n) power=compose(&power,&power);
    }
    return isfinite(result[0]) && result[1]>0 && result[1]<p.oc && result[2]>0;
}
#endif
