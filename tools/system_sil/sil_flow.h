#ifndef SIM_YS_SIL_FLOW_H
#define SIM_YS_SIL_FLOW_H
#include "sil_ode.h"

/* Fast propagation is opt-in. Bound every search interval so each active
 * guard crosses at most once. Split external discontinuities before entry.
 * A root at the left boundary belongs to the previous interval. */
typedef struct SilFlow SilFlow;
typedef int (*SilMap)(void *,const double *,double,double *);
typedef int (*SilDispatch)(SilFlow *,uint64_t,void *);
struct SilFlow {
    SimModel model;
    SimSolver *ode;
    SilMap map;
    SilStepLimit horizon;
    SilDispatch dispatch;
    void (*sample)(SilFlow *,void *);
    double time,x[SIM_MAX_STATES];
    SimStats stats;
};
static inline double flow_time(const SilFlow *f)
{
    return f->ode ? sim_ys_solver_time(f->ode) : f->time;
}
static inline double *flow_state(SilFlow *f)
{
    return f->ode ? sim_ys_solver_state_mut(f->ode) : f->x;
}
static inline void flow_invalidate(SilFlow *f)
{
    if (f->ode) sim_ys_solver_invalidate(f->ode,0);
}
static inline int flow_init(SilFlow *f,const SimSolverConfig *cfg,const double *x0,int fast)
{
    if (!f->model.dim || f->model.dim>SIM_MAX_STATES || !f->model.num_guards ||
        f->model.num_guards>SIM_MAX_GUARDS || !f->dispatch || !f->horizon ||
        !f->model.eval_guards || (fast && !f->map)) return SIL_INVALID;
    if (!fast) {
        f->ode=sim_ys_solver_create(&f->model,cfg,0,x0);
        return f->ode ? 0 : SIL_INVALID;
    }
    for (size_t i=0;i<f->model.dim;++i) f->x[i]=x0[i];
    return 0;
}
static inline int flow_relay(SimSolver *s,uint64_t mask,void *ctx)
{
    SilFlow *f=ctx;
    if (s!=f->ode) return SIL_INVALID;
    return f->dispatch(f,mask,f->model.user_data);
}
static inline double flow_limit(void *ctx)
{
    SilFlow *f=ctx;
    return f->horizon(f->model.user_data);
}
static inline int flow_guards(SilFlow *f,double t,double *x,double *g)
{
    if (t>f->time && !f->map(f->model.user_data,f->x,t-f->time,x)) return 0;
    for (size_t i=0;i<f->model.dim;++i) if (!isfinite(x[i])) return 0;
    if (!f->model.eval_guards(f->model.user_data,t,x,g)) return 0;
    for (size_t i=0;i<f->model.num_guards;++i) if (!isfinite(g[i])) return 0;
    return 1;
}
static inline int flow_until(SilFlow *f,double stop,double max_step)
{
    if (f->ode)
        return sil_integrate_to(f->ode,stop,max_step,flow_limit,flow_relay,f);
    if (!isfinite(stop) || stop<f->time || !isfinite(max_step) || max_step<=0)
        return SIL_INVALID;
    while (f->time<stop) {
        double horizon=flow_limit(f);
        if (!isfinite(horizon) || horizon<=0) return SIL_INVALID;
        double end=fmin(stop,f->time+fmin(max_step,horizon)),first=end;
        double a[SIM_MAX_GUARDS],b[SIM_MAX_GUARDS],g[SIM_MAX_GUARDS],x[SIM_MAX_STATES];
        if (!(end>f->time) || !flow_guards(f,f->time,f->x,a) ||
            !flow_guards(f,end,x,b)) return SIL_RANGE;
        uint64_t mask=0;
        for (size_t i=0;i<f->model.num_guards;++i) {
            if (a[i]==0 || (a[i]>0 ? b[i]>0 : b[i]<0)) continue;
            double lo=f->time,hi=end;
            while (hi-lo>1e-16) {
                double mid=lo+0.5*(hi-lo);
                if (mid==lo || mid==hi) break;
                if (!flow_guards(f,mid,x,g)) return SIL_RANGE;
                if (a[i]>0 ? g[i]>0 : g[i]<0) lo=mid;
                else hi=mid;
            }
            if (hi<first) { first=hi; mask=0; }
            if (hi==first) mask|=UINT64_C(1)<<i;
        }
        if (mask && !flow_guards(f,first,x,g)) return SIL_RANGE;
        const double h=first-f->time;
        if (!(h>0)) return SIL_RANGE;
        for (size_t i=0;i<f->model.dim;++i) f->x[i]=x[i];
        f->time=first;
        SimStats *st=&f->stats;
        if (!st->accepted_steps || h<st->min_step_used) st->min_step_used=h;
        if (h>st->max_step_used) st->max_step_used=h;
        ++st->accepted_steps;
        if (f->sample) f->sample(f,f->model.user_data);
        if (mask) {
            ++st->events_located;
            if (f->dispatch(f,mask,f->model.user_data)) return SIL_INVALID;
        }
    }
    return 0;
}
#endif
