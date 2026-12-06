#ifndef SIM_YS_PUBLIC_SOLVER_H
#define SIM_YS_PUBLIC_SOLVER_H

#include "sim_ys_export.h"

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifndef SIM_CORE_SIM_MODEL_H
enum {
    SIM_MAX_STATES = 32,
    SIM_MAX_GUARDS = 32
};

typedef struct {
    size_t dim;
    size_t num_guards;
    void *user_data;
    int (*eval_rhs_jac)(void *user_data, double t, const double *x,
                        double *f_out, double *jac_out);
    int (*eval_guards)(void *user_data, double t, const double *x,
                       double *g_out);
    uint64_t (*eval_mode)(void *user_data, double t, const double *x);
} SimModel;

typedef struct {
    int64_t ticks;
    double tick_s;
} SimClock;

static inline double sim_clock_seconds(SimClock c)
{
    return (double)c.ticks * c.tick_s;
}

static inline void sim_clock_advance(SimClock *c, int64_t delta_ticks)
{
    c->ticks += delta_ticks;
}

static inline double sim_clock_next_tick_time(int64_t next_tick, double tick_s)
{
    return (double)next_tick * tick_s;
}
#endif

#ifndef SIM_CORE_TRBDF2_SOLVER_H
typedef struct {
    double rtol;
    double atol[SIM_MAX_STATES];
    double atol_default;
    double min_step;
    double max_step;
    double initial_step;
    double event_tol_s;
    unsigned max_newton_iters;
    double newton_tol;
    int enforce_mode_lock;
} SimSolverConfig;

typedef struct {
    uint64_t accepted_steps;
    uint64_t rejected_error;
    uint64_t rejected_newton;
    uint64_t rejected_event;
    uint64_t newton_iters;
    uint64_t rhs_evals;
    uint64_t jac_evals;
    uint64_t lu_factors;
    uint64_t guard_evals;
    uint64_t events_located;
    double min_step_used;
    double max_step_used;
} SimStats;

typedef enum {
    SIM_STEP_FAILED = -1,
    SIM_STEP_OK = 0,
    SIM_STEP_EVENT = 1
} SimStepStatus;

typedef struct {
    double time_s;
    double step_h_s;
    uint32_t newton_iters_step;
    uint32_t rejected_before_step;
    uint8_t lu_refreshed;
    uint8_t is_event;
    uint64_t mode_mask;
} SimStepDiag;

typedef void (*SimStepDiagCallback)(void *ctx, const SimStepDiag *diag);
#ifndef SIM_YS_SOLVER_TYPEDEF_DEFINED
#define SIM_YS_SOLVER_TYPEDEF_DEFINED
typedef struct SimSolver SimSolver;
#endif
#endif

typedef struct {
    uint64_t zeno_events;
    uint64_t energy_samples;
    double energy_in_j;
    double energy_out_j;
    double energy_stored_init_j;
    double energy_stored_final_j;
    double energy_residual_pct;
    double last_zeno_t_s;
    int32_t last_zeno_source_id;
    int32_t reserved;
} SimVvMetrics;

typedef struct {
    double period_s;
    unsigned max_iters;
    double rel_tol;
    double abs_tol;
    double fd_eps;
    unsigned warmup_periods;
} SimPopConfig;

typedef struct {
    int converged;
    unsigned iterations;
    double residual_norm;
    double initial_residual_norm;
    uint64_t eval_periods;
} SimPopResult;

#ifndef SIM_CORE_EVENT_SCHEDULER_H
enum {
    SIM_EVENT_QUEUE_CAP = 256
};

enum {
    SIM_PRIO_PLANT_SWITCH = 10,
    SIM_PRIO_ADC_SAMPLE   = 20,
    SIM_PRIO_CMP_QUAL     = 30,
    SIM_PRIO_CTRL_ISR     = 40,
    SIM_PRIO_DAC_SHADOW   = 50,
    SIM_PRIO_PWM_EDGE     = 60,
    SIM_PRIO_SAMPLE_LOG   = 90
};

typedef struct {
    int64_t tick;
    double time_s;
    int64_t period_ticks;
    int priority;
    uint32_t kind;
    uint32_t seq;
    int32_t arg;
    void *user_ctx;
} SimEvent;

#ifndef SIM_YS_EQ_TYPEDEF_DEFINED
#define SIM_YS_EQ_TYPEDEF_DEFINED
typedef struct SimEventQueue SimEventQueue;
#endif

typedef struct {
    int (*on_discrete_event)(SimSolver *solver, SimEventQueue *q,
                             const SimEvent *ev, void *ctx);
    int (*on_state_event)(SimSolver *solver, SimEventQueue *q,
                          uint64_t guard_mask, void *ctx);
    double (*select_max_step)(const SimSolver *solver, const SimEventQueue *q,
                              double next_t, void *ctx);
} SimHybridHooks;
#endif

#ifndef NATIVE_PWL_ENGINE_H
typedef struct {
    double y[5];
} PwlState;

typedef PwlState (*PwlTerms)(const void *context, PwlState state, int affine);
typedef double (*PwlGuard)(const void *context, PwlState state);
#endif

/* Opaque ODE Solver API */
SIM_YS_API SimSolverConfig SIM_YS_CALL sim_ys_solver_default_config(void);
SIM_YS_API SimSolver * SIM_YS_CALL sim_ys_solver_create(
    const SimModel *model, const SimSolverConfig *cfg, double t0, const double *x0);
SIM_YS_API void SIM_YS_CALL sim_ys_solver_destroy(SimSolver *s);
SIM_YS_API double SIM_YS_CALL sim_ys_solver_time(const SimSolver *s);
SIM_YS_API const double * SIM_YS_CALL sim_ys_solver_state(const SimSolver *s);
SIM_YS_API double * SIM_YS_CALL sim_ys_solver_state_mut(SimSolver *s);
SIM_YS_API int SIM_YS_CALL sim_ys_solver_stats(const SimSolver *s, SimStats *out);
/* Zeno source IDs are zero-based guard indices; -1 means unavailable.
   Energy fields are zero for a generic ODE. NULL out is allowed. */
SIM_YS_API void SIM_YS_CALL sim_ys_solver_get_vv_metrics(const SimSolver *s, SimVvMetrics *out);
SIM_YS_API void SIM_YS_CALL sim_ys_solver_set_max_step(SimSolver *s, double max_step);
SIM_YS_API void SIM_YS_CALL sim_ys_solver_set_event_tol(SimSolver *s, double event_tol_s);
SIM_YS_API void SIM_YS_CALL sim_ys_solver_set_diag_callback(
    SimSolver *s, SimStepDiagCallback cb, void *ctx);
SIM_YS_API void SIM_YS_CALL sim_ys_solver_invalidate(SimSolver *s, double suggested_step);
SIM_YS_API void SIM_YS_CALL sim_ys_solver_invalidate_with_tag(
    SimSolver *s, uint64_t ext_tag, double suggested_step);
SIM_YS_API SimStepStatus SIM_YS_CALL sim_ys_solver_advance(
    SimSolver *s, double t_stop, uint64_t *event_mask_out);
SIM_YS_API void SIM_YS_CALL sim_ys_solver_eval_hermite(
    size_t n, double h, const double *x0, const double *f0,
    const double *x1, const double *f1, double theta, double *x_out);
SIM_YS_API int SIM_YS_CALL sim_ys_solver_eval_at(
    const SimSolver *s, double t_query, double *x_out);

SIM_YS_API SimPopConfig SIM_YS_CALL sim_ys_pop_default_config(double period_s);
/* The current state is the initial guess at phase t0. The model must repeat at
   period_s, with callbacks that can evaluate repeated trials independently.
   Success returns 1 and installs the periodic state at t0. Failure returns 0
   and leaves the solver unchanged. Residual norms are unscaled infinity norms
   before Newton (after warmup) and after the last accepted Newton step. */
SIM_YS_API int SIM_YS_CALL sim_ys_solver_pop_solve(
    SimSolver *s, double t0, const SimPopConfig *cfg, SimPopResult *out);

/* Opaque Superdense-Time Event Queue & Hybrid Runner API */
SIM_YS_API SimEventQueue * SIM_YS_CALL sim_ys_eq_create(double tick_s);
SIM_YS_API void SIM_YS_CALL sim_ys_eq_destroy(SimEventQueue *q);
SIM_YS_API double SIM_YS_CALL sim_ys_eq_tick_s(const SimEventQueue *q);
SIM_YS_API int SIM_YS_CALL sim_ys_eq_push_tick(
    SimEventQueue *q, int64_t tick, int64_t period_ticks,
    int priority, uint32_t kind, int32_t arg, void *user_ctx);
SIM_YS_API int SIM_YS_CALL sim_ys_eq_push_time(
    SimEventQueue *q, double time_s, int priority,
    uint32_t kind, int32_t arg, void *user_ctx);
SIM_YS_API int SIM_YS_CALL sim_ys_eq_peek(const SimEventQueue *q, SimEvent *out);
SIM_YS_API int SIM_YS_CALL sim_ys_eq_pop(SimEventQueue *q, SimEvent *out);
SIM_YS_API int SIM_YS_CALL sim_ys_eq_cancel_kind(SimEventQueue *q, uint32_t kind);
SIM_YS_API size_t SIM_YS_CALL sim_ys_eq_count(const SimEventQueue *q);
SIM_YS_API size_t SIM_YS_CALL sim_ys_eq_snapshot(
    const SimEventQueue *q, SimEvent *out_buf, size_t cap);
SIM_YS_API int SIM_YS_CALL sim_ys_hybrid_run(
    SimSolver *solver, SimEventQueue *q, double t_stop,
    const SimHybridHooks *hooks, void *ctx);

/* Piecewise-Linear Affine Matrix-Exponential API */
SIM_YS_API PwlState SIM_YS_CALL sim_ys_pwl_at(
    PwlTerms terms, const void *context, PwlState initial, double elapsed);
SIM_YS_API double SIM_YS_CALL sim_ys_pwl_root(
    PwlTerms terms, const void *flow, PwlGuard guard,
    const void *condition, PwlState initial, double width, int falling);

#ifdef __cplusplus
}
#endif

#endif
