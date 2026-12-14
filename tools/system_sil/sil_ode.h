#ifndef SIM_YS_SIL_ODE_H
#define SIM_YS_SIL_ODE_H
#include "sil_guard.h"
#include "sim_ys/sim_ys_solver.h"

/* Bridge integer-time input monitors to the continuous solver. channel must
 * predict from the same origin as offset zero. No solver state may be mutated. */
static inline int sil_input_boundary(const SilChannel *channel,uint64_t span,
                                     uint64_t *offset)
{
    if (!channel || !channel->guard || !channel->guard->predict ||
        !offset || !span) return SIL_INVALID;
    *offset=0;
    return sil_first(channel,1,span,offset);
}

typedef int (*SilRootAction)(SimSolver *,uint64_t,void *);
typedef double (*SilStepLimit)(void *);

/* Integrate up to (and including) the next discrete call. Dispatch all
 * continuous roots first. Re-evaluate guards and Jacobian after each change. */
static inline int sil_integrate_to(SimSolver *solver,double stop,double max_h,
                                    SilStepLimit limit,SilRootAction action,void *ctx)
{
    if (!solver || !action || !isfinite(stop) || !(max_h>0) || !isfinite(max_h) ||
        stop<sim_ys_solver_time(solver)) return SIL_INVALID;
    while (sim_ys_solver_time(solver)<stop) {
        const double before=sim_ys_solver_time(solver);
        const double h=limit ? limit(ctx) : max_h;
        if (!isfinite(h) || h<=0) return SIL_INVALID;
        sim_ys_solver_set_max_step(solver,fmin(max_h,h));
        uint64_t mask=0;
        SimStepStatus rc=sim_ys_solver_advance(solver,stop,&mask);
        const double after=sim_ys_solver_time(solver);
        if (rc==SIM_STEP_FAILED || !(after>before) || after>stop)
            return SIL_RANGE;
        if (rc==SIM_STEP_EVENT) {
            if (!mask || action(solver,mask,ctx)) return SIL_INVALID;
            sim_ys_solver_invalidate(solver,0.0);
        } else if (rc!=SIM_STEP_OK || after!=stop) return SIL_INVALID;
    }
    return 0;
}
#endif
