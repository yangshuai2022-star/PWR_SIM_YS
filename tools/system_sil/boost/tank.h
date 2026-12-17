#ifndef SIL_TANK_H
#define SIL_TANK_H
/* Primary-referred LLC with resistive AC load and bipolar square excitation.
 * x = resonant current, Cr voltage, magnetizing current. */
#define LR 20e-6
#define CR 100e-9
#define LM 80e-6
#define LOAD 16.0
#define ESR 0.4
static PwlState tank_terms(const void *ctx,PwlState x,int affine)
{
    const Circuit *m=ctx;
    double v=LOAD*(x.y[0]-x.y[2]);
    double u=affine ? m->drive*m->vin : 0;
    return (PwlState){{(u-ESR*x.y[0]-x.y[1]-v)/LR,x.y[0]/CR,v/LM,0,0}};
}
static int tank_rhs(Circuit *m,const double *x,double *f,double *jac)
{
    if (f) {
        PwlState r=tank_terms(m,(PwlState){{x[0],x[1],x[2],0,0}},1);
        for (int k=0;k<3;k++) f[k]=r.y[k];
    }
    if (jac) {
        jac[0]=-(ESR+LOAD)/LR; jac[1]=-1/LR; jac[2]=LOAD/LR;
        jac[3]=1/CR; jac[4]=0; jac[5]=0;
        jac[6]=LOAD/LM; jac[7]=0; jac[8]=-LOAD/LM;
    }
    return 1;
}
static int tank_step(Circuit *m,const double *x,double dt,double *y)
{
    PwlState r=sim_ys_pwl_at(tank_terms,m,(PwlState){{x[0],x[1],x[2],0,0}},dt);
    for (int k=0;k<3;k++) y[k]=r.y[k];
    return 1;
}
#endif
