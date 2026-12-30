#ifndef SIM_YS_PUBLIC_CIRCUIT_H
#define SIM_YS_PUBLIC_CIRCUIT_H

#include "sim_ys_solver.h"

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    SIM_GND = 0,
    SIM_CKT_MAX_NODES = 2048,
    SIM_CKT_MAX_VARS = 4096,
    SIM_CKT_MAX_ELEMS = 8192,
    SIM_CKT_MAX_GUARDS = 32,
    SIM_CKT_MAX_ABM_INPUTS = 16,
    SIM_CKT_NAME_CAP = 32
};

typedef struct SimCircuit SimCircuit;

/* Gate evaluation callback returning 1 (conducting) or 0 (blocking) at t_s. */
typedef int (*SimGateEvalFn)(void *ctx, int gate_arg, double t_s);

/* Custom state/time guard callback (e.g., analog comparator + DAC slope ramp). */
typedef double (*SimCktGuardCallback)(
    const SimCircuit *ckt, const double *y_vec, double t_s, void *ctx, int arg);

typedef enum {
    SIM_CKT_ABM_DIFF_V = 0,
    SIM_CKT_ABM_BRANCH_I
} SimCktAbmInputKind;

typedef struct {
    SimCktAbmInputKind kind;
    int n_pos;
    int n_neg;
    int elem_id;
} SimCktAbmInput;

/* Set *value and, when partials is non-NULL, every d(value)/d(inputs[i]).
   Return 1 for a finite evaluation or 0 on failure. Evaluate without changing
   model state: Newton trials, rejected steps and probe times can repeat in any order. */
typedef int (*SimCktAbmEvalFn)(
    void *ctx, double t_s, const double *inputs, size_t count,
    double *value, double *partials);

/* PWL diode knee (V) and differential conductances (S).
   Use vf_v >= 0 and g_on_s > g_off_s > 0. NULL selects diode_default. */
typedef struct {
    double vf_v;
    double g_on_s;
    double g_off_s;
} SimCktDiodeParams;

typedef struct {
    double v_v;
    double q_c;
} SimCktChargePoint;

/* Channel plus parallel bleeder: g_on_s > g_off_s > 0 S, bleeder_g_s >= 0 S.
   Body diode conducts source -> drain. Use positive coss_f (F); optionally
   provide 2..32 strictly increasing (Vds in V, charge in C) points, copied
   at addition. Set table length to zero for constant Coss. */
typedef struct {
    double g_on_s;
    double g_off_s;
    double bleeder_g_s;
    double coss_f;
    SimCktDiodeParams body_diode;
    size_t coss_table_len;
    const SimCktChargePoint *coss_table;
} SimCktMosfetParams;

/* Start from sim_ys_ckt_default_config(). Relative tolerance is dimensionless;
   absolute tolerances apply separately to voltages (V) and currents (A).
   Step sizes and event tolerance are in seconds; event_tol_s >= min_step.
   gmin_s is shunt conductance in siemens. Iteration caps and newton_tol
   control nonlinear or mode convergence. */
typedef struct {
    double rtol;
    double atol_v;
    double atol_i;
    double min_step;
    double max_step;
    double initial_step;
    double event_tol_s;
    double gmin_s;
    unsigned max_newton_iters;
    double newton_tol;
    unsigned max_mode_iters;
} SimCktSolverConfig;

/* Lifecycle & configuration */
SIM_YS_API SimCktDiodeParams SIM_YS_CALL sim_ys_ckt_diode_default(void);
SIM_YS_API SimCktMosfetParams SIM_YS_CALL sim_ys_ckt_mosfet_default(void);
SIM_YS_API SimCktSolverConfig SIM_YS_CALL sim_ys_ckt_default_config(void);

SIM_YS_API SimCircuit * SIM_YS_CALL sim_ys_ckt_create(const SimCktSolverConfig *cfg);
SIM_YS_API void SIM_YS_CALL sim_ys_ckt_destroy(SimCircuit *ckt);

/* Named node creation / lookup ("0", "gnd", "GND" map to SIM_GND = 0). */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_node(SimCircuit *ckt, const char *name);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_find_node(const SimCircuit *ckt, const char *name);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_find_elem(const SimCircuit *ckt, const char *name);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_set_node_ic(SimCircuit *ckt, int node_id, double v_init_v);

/* Assemble before compile. Element IDs start at 0; -1 means failure.
   Use distinct nodes for each two-terminal output; SIM_GND is node zero.
   Voltage is V(n_pos)-V(n_neg); positive current flows n_pos -> n_neg.
   Numeric parameters below are finite SI values. A nonnegative source
   series resistance (ohms) of 0 specifies an ideal voltage source. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_vdc(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    double v_dc_v, double r_ser_ohm);

/* v_peak_v * sin(2*pi*freq_hz*t + phase_rad); freq_hz >= 0. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_vac(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    double v_peak_v, double freq_hz, double phase_rad, double r_ser_ohm);

/* Low until t_delay_s >= 0; then high for on_time_s each period_s > 0.
   on_time_s is between zero and the period, inclusive. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_vpulse(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    double v_low_v, double v_high_v, double t_delay_s,
    double period_s, double on_time_s, double r_ser_ohm);

SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_idc(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg, double i_dc_a);

/* r_ohm must be positive. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_resistor(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg, double r_ohm);

/* Both resistances are positive. At absolute time t_step_s switch to r_step_ohm. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_resistor_step(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    double r_init_ohm, double r_step_ohm, double t_step_s);

/* c_f > 0; r_esr_ohm >= 0 in series. v_init_v is the initial storage voltage. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_capacitor(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    double c_f, double r_esr_ohm, double v_init_v);

/* l_h > 0; r_ser_ohm >= 0. i_init_a uses n_pos -> n_neg. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_inductor(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    double l_h, double r_ser_ohm, double i_init_a);

/* l0_h >= l_sat_h > 0, i_sat_a > 0; r_ser_ohm and i_init_a as for L. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_sat_inductor(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    double l0_h, double l_sat_h, double i_sat_a, double r_ser_ohm, double i_init_a);

/* Signed turns ratio N2/N1 (absolute value > 1e-12). A positive l_mag_h
   adds a primary magnetizing branch with series r_mag_ohm >= 0; zero omits it. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_transformer(
    SimCircuit *ckt, const char *name, int p_pos, int p_neg,
    int s_pos, int s_neg, double turns_ratio_n2_n1,
    double l_mag_h, double r_mag_ohm);

SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_diode(
    SimCircuit *ckt, const char *name, int n_anode, int n_cathode,
    const SimCktDiodeParams *params);

/* Adds 4-diode full-bridge rectifier; returns first diode elem_id (>=0) or -1. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_diode_bridge(
    SimCircuit *ckt, const char *name, int n_ac_p, int n_ac_n,
    int n_dc_pos, int n_dc_neg, const SimCktDiodeParams *params);

/* The gate callback reads channel gate_arg at trial time t_s; NULL keeps the
   channel off. Keep gate_ctx alive. A NULL parameter pointer selects defaults. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_mosfet(
    SimCircuit *ckt, const char *name, int n_drain, int n_source,
    const SimCktMosfetParams *params,
    SimGateEvalFn gate_fn, void *gate_ctx, int gate_arg);

/* Adds synchronous half-bridge (HS + LS MOSFETs); writes elem IDs if non-NULL. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_halfbridge(
    SimCircuit *ckt, const char *name, int n_dc_pos, int n_sw, int n_dc_neg,
    const SimCktMosfetParams *hs_params, const SimCktMosfetParams *ls_params,
    SimGateEvalFn gate_fn, void *gate_ctx, int hs_arg, int ls_arg,
    int *hs_elem_out, int *ls_elem_out);

/* Constant-power load with smooth C1 resistive foldback below v_min_foldback_v. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_cpl(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    double power_w, double v_min_foldback_v);

/* Ideal VCVS voltage is gain * V(ctrl_pos,ctrl_neg); r_out_ohm >= 0 is
   series output resistance. gain is a signed voltage ratio. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_vcvs(
    SimCircuit *ckt, const char *name, int out_pos, int out_neg,
    int ctrl_pos, int ctrl_neg, double gain, double r_out_ohm);

/* Inputs are copied and read from the candidate vector. DIFF_V uses n_pos/n_neg.
   BRANCH_I uses elem_id of an existing voltage source, transformer primary or
   inductor, with current positive from that element's positive to negative pin.
   A zero-volt DC source in series with a branch can serve as a current sensor.
   The caller retains ctx for the lifetime of the circuit. Count is 0..16.
   Voltage output obeys V(out_pos,out_neg) = value + r_out_ohm * I(out_pos,out_neg).
   Current output is value, positive from out_pos to out_neg. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_abm_v(
    SimCircuit *ckt, const char *name, int out_pos, int out_neg,
    const SimCktAbmInput *inputs, size_t count,
    SimCktAbmEvalFn cb, void *ctx, double r_out_ohm);

SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_abm_i(
    SimCircuit *ckt, const char *name, int out_pos, int out_neg,
    const SimCktAbmInput *inputs, size_t count,
    SimCktAbmEvalFn cb, void *ctx);

/* I(out_pos,out_neg) = gm_s * V(ctrl_pos,ctrl_neg).
   Signed gm_s is in A/V. The OTA clamps current to finite limits
   [i_min_a, i_max_a] in amperes, with i_min_a <= i_max_a. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_vccs(
    SimCircuit *ckt, const char *name, int out_pos, int out_neg,
    int ctrl_pos, int ctrl_neg, double gm_s);

SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_ota(
    SimCircuit *ckt, const char *name, int out_pos, int out_neg,
    int ctrl_pos, int ctrl_neg, double gm_s, double i_min_a, double i_max_a);

/* ctrl_elem_id is an existing BRANCH_I input as defined above.
   I(out_pos,out_neg) = gain * I_ctrl, with gain in A/A. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_cccs(
    SimCircuit *ckt, const char *name, int out_pos, int out_neg,
    int ctrl_elem_id, double gain);

/* V(out_pos,out_neg) = transresistance_ohm * I_ctrl + r_out_ohm * I(out_pos,out_neg). */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_ccvs(
    SimCircuit *ckt, const char *name, int out_pos, int out_neg,
    int ctrl_elem_id, double transresistance_ohm, double r_out_ohm);

typedef enum {
    SIM_CKT_GUARD_BOTH    = 0, /* Trigger on both rising and falling crossings (default) */
    SIM_CKT_GUARD_RISING  = 1, /* Trigger only on low -> high crossings */
    SIM_CKT_GUARD_FALLING = 2  /* Trigger only on high -> low crossings */
} SimCktGuardDir;

typedef struct {
    double hyst_half_band; /* Half-hysteresis band (>= 0): rising at +h, falling at -h */
    double lockout_s;      /* Minimum dwell/lockout duration after an accepted crossing (>= 0) */
    SimCktGuardDir dir;    /* Edge direction filter */
} SimCktGuardConfig;

SIM_YS_API SimCktGuardConfig SIM_YS_CALL sim_ys_ckt_guard_config_default(void);

/* Register before compile; returns the event mask bit index (>=0) or -1.
   The callback reads trial inputs without committing state. On SIM_STEP_EVENT,
   test that bit, update the discrete state, then invalidate if the law changed. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_custom_guard(
    SimCircuit *ckt, SimCktGuardCallback cb, void *ctx, int arg);

/* Extended custom guard with native hysteresis, edge direction filter, and lockout.
   NULL cfg selects sim_ys_ckt_guard_config_default() (identical to legacy guard). */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_add_custom_guard_ex(
    SimCircuit *ckt, SimCktGuardCallback cb, void *ctx, int arg,
    const SimCktGuardConfig *cfg);

/* Candidate-vector signal readers for custom guard callbacks */
SIM_YS_API double SIM_YS_CALL sim_ys_ckt_vec_node_v(
    const SimCircuit *ckt, const double *y_vec, int node_id);
SIM_YS_API double SIM_YS_CALL sim_ys_ckt_vec_elem_i(
    const SimCircuit *ckt, const double *y_vec, double t_s, int elem_id);

/* Compile netlist, run structural checks, and initialize consistent state at t0. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_compile(SimCircuit *ckt, double t0);

/* Notify a committed gate/parameter transition at the current time. Re-evaluates
   the new equations and restarts stepping with the stored charge/flux.
   ext_tag=0 auto-increments the tag; suggested_step > 0 caps the restart step
   in seconds. Returns 1 on success, 0 on failure. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_invalidate(
    SimCircuit *ckt, uint64_t ext_tag, double suggested_step);

/* Advance DAE from current time towards t_stop, stopping early on guard zero-crossings. */
SIM_YS_API SimStepStatus SIM_YS_CALL sim_ys_ckt_advance(
    SimCircuit *ckt, double t_stop, uint64_t *event_mask_out);

/* State, probe & diagnostics queries */
SIM_YS_API double SIM_YS_CALL sim_ys_ckt_time(const SimCircuit *ckt);
SIM_YS_API size_t SIM_YS_CALL sim_ys_ckt_num_vars(const SimCircuit *ckt);
SIM_YS_API size_t SIM_YS_CALL sim_ys_ckt_num_guards(const SimCircuit *ckt);
SIM_YS_API uint64_t SIM_YS_CALL sim_ys_ckt_mode_mask(const SimCircuit *ckt);
SIM_YS_API double SIM_YS_CALL sim_ys_ckt_next_breakpoint(const SimCircuit *ckt, double after_t);
SIM_YS_API double SIM_YS_CALL sim_ys_ckt_node_v(const SimCircuit *ckt, int node_id);
SIM_YS_API double SIM_YS_CALL sim_ys_ckt_diff_v(const SimCircuit *ckt, int n_pos, int n_neg);
/* A failed behavioral current evaluation returns NaN. */
SIM_YS_API double SIM_YS_CALL sim_ys_ckt_elem_i(const SimCircuit *ckt, int elem_id);
SIM_YS_API double SIM_YS_CALL sim_ys_ckt_elem_q(const SimCircuit *ckt, int elem_id);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_eval_node_v_at(
    const SimCircuit *ckt, int node_id, double t_query, double *v_out);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_eval_elem_i_at(
    const SimCircuit *ckt, int elem_id, double t_query, double *i_out);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_stats(const SimCircuit *ckt, SimStats *out);
/* Energy totals start at compile or successful state restore and sample each
   accepted step. Energy in is signed net source work; energy out is dissipation.
   Zeno source IDs are guard indices, or -1 if unavailable. NULL out is allowed. */
SIM_YS_API void SIM_YS_CALL sim_ys_ckt_get_vv_metrics(const SimCircuit *ckt, SimVvMetrics *out);
SIM_YS_API void SIM_YS_CALL sim_ys_ckt_set_max_step(SimCircuit *ckt, double max_step);
SIM_YS_API void SIM_YS_CALL sim_ys_ckt_set_diag_callback(
    SimCircuit *ckt, SimStepDiagCallback cb, void *ctx);

/* Snapshot / restore full DAE vector for warm-start checkpoints */
SIM_YS_API size_t SIM_YS_CALL sim_ys_ckt_save_state(
    const SimCircuit *ckt, double *y_buf, size_t cap);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_load_state(
    SimCircuit *ckt, double t_now, const double *y_buf, size_t count);

/* Shooting on a compiled circuit with the same phase and return semantics
   as sim_ys_solver_pop_solve. Gate and ABM callbacks must be repeatable over
   period_s. External event queues or mutable controller state are caller-owned. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_pop_solve(
    SimCircuit *ckt, double t0, const SimPopConfig *cfg, SimPopResult *out);

/* Restore into an assembled circuit with the same netlist and parameters.
   Loading also prepares the circuit if it has yet to be compiled.
   The file holds the circuit's integration history and internal device modes.
   The caller supplies equivalent callback functions and restores their context
   separately. Both calls return 1 on success. Failed loads leave ckt unchanged. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_save_checkpoint(const SimCircuit *ckt, const char *path);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_load_checkpoint(SimCircuit *ckt, const char *path);

/* ---- Extended 256-Guard Bitset API (v1-compatible expansion) ---- */
enum {
    SIM_CKT_GUARD_WORDS = 4,
    SIM_CKT_MAX_GUARDS_EX = 256,
    SIM_CKT_MAX_ABM_KNOTS = 32
};

typedef struct {
    uint64_t words[SIM_CKT_GUARD_WORDS];
} SimCktBitset256;

SIM_YS_API SimStepStatus SIM_YS_CALL sim_ys_ckt_advance_ex(
    SimCircuit *ckt, double t_stop, SimCktBitset256 *events_out);
SIM_YS_API void SIM_YS_CALL sim_ys_ckt_mode_bitset(
    const SimCircuit *ckt, SimCktBitset256 *mode_out);

/* ---- ABM Piecewise-Linear Hinge & Regularity Contract ---- */
typedef enum {
    SIM_CKT_ABM_SMOOTH_C1 = 0,
    SIM_CKT_ABM_LINEAR = 1,
    SIM_CKT_ABM_PWL_HINGED = 2
} SimCktAbmRegularity;

typedef struct {
    SimCktAbmRegularity regularity;
    size_t input_port;
    size_t knot_count;
    const double *knots;
} SimCktAbmHingeSpec;

/* Declare linear or piecewise-linear knot structure for an ABM element before compile.
   Enables mode-indexed LU caching, Katzenelson hinge damping, and exact intra-step
   Hermite knot landing without emitting spurious external SIM_STEP_EVENT stops. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_set_abm_hinges(
    SimCircuit *ckt, int elem_id, const SimCktAbmHingeSpec *spec);

/* ---- Compile-Time Topological & DAE Structural Diagnostics ---- */
typedef enum {
    SIM_CKT_DIAG_OK = 0,
    SIM_CKT_DIAG_V_LOOP = 1,
    SIM_CKT_DIAG_CV_LOOP = 2,
    SIM_CKT_DIAG_LI_CUTSET = 3,
    SIM_CKT_DIAG_FLOATING_SUBGRAPH = 4,
    SIM_CKT_DIAG_ABM_ALGEBRAIC_CYCLE = 5,
    SIM_CKT_DIAG_SINGULAR_T0 = 6
} SimCktDiagCode;

typedef struct {
    SimCktDiagCode code;
    int is_fatal;
    int primary_node;
    int primary_elem;
    int secondary_elem;
    char message[160];
} SimCktDiagReport;

/* Inspect assembled netlist for degenerate voltage/capacitor loops, inductor/current
   cutsets, floating subgraphs, and zero-delay ABM cycles. Returns 1 when clean
   (code == SIM_CKT_DIAG_OK), 0 when any diagnostic issue is detected. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_check_topology(
    const SimCircuit *ckt, SimCktDiagReport *report_out);
SIM_YS_API void SIM_YS_CALL sim_ys_ckt_get_last_diag(
    const SimCircuit *ckt, SimCktDiagReport *report_out);

/* ---- Analytic Periodic Small-Signal AC (POP + Monodromy PAC) ---- */
typedef enum {
    SIM_CKT_PAC_PROBE_DIFF_V = 0,
    SIM_CKT_PAC_PROBE_ELEM_I = 1
} SimCktPacProbeKind;

typedef struct {
    double period_s;
    int perturb_elem_id;
    double perturb_eps;
    double state_fd_eps;
    SimCktPacProbeKind probe_kind;
    int obs_pos;
    int obs_neg;
    int obs_elem_id;
} SimCktPacConfig;

typedef struct {
    double real;
    double imag;
} SimCktComplex;

/* Evaluate exact periodic small-signal frequency response H(j*2*pi*f) around the
   compiled circuit's current periodic operating point y*(t0) using the 1-period
   monodromy state-transition operator (e^{j*w*T} I - Phi)^{-1}. Does not mutate ckt. */
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_pop_ac(
    const SimCircuit *ckt, double t0, const SimCktPacConfig *cfg,
    const double *freqs_hz, size_t freq_count, SimCktComplex *resp_out);

/* ---- ABI v2: Piecewise-Linear Matrix-Exponential Propagator & Scale Stats ---- */
typedef struct {
    uint64_t pwl_steps;
    uint64_t trbdf2_steps;
    uint64_t pwl_cache_hits;
    uint64_t pwl_cache_misses;
    uint64_t pwl_guard_bisects;
    uint64_t pwl_fallbacks;
} SimCktPwlStats;

typedef struct {
    size_t num_nodes;
    size_t num_vars;
    size_t num_elems;
    size_t csr_nnz;
    size_t lu_nnz;
    size_t btf_blocks;
    size_t btf_max_block;
    int using_sparse;
} SimCktScaleStats;

SIM_YS_API int SIM_YS_CALL sim_ys_ckt_set_pwl_accel(SimCircuit *ckt, int enable);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_get_pwl_stats(const SimCircuit *ckt, SimCktPwlStats *out);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_get_scale_stats(const SimCircuit *ckt, SimCktScaleStats *out);

/* ---- ABI v2 (Additive): Time-Travel RAM Snapshots, Clone & Class B Mutation ---- */
typedef struct SimCktSnapshot SimCktSnapshot;

typedef enum {
    SIM_CKT_MUTATE_KEEP_STATE = 0,
    SIM_CKT_MUTATE_KEEP_FLUX_CHARGE = 1
} SimCktMutateMode;

SIM_YS_API SimCktSnapshot * SIM_YS_CALL sim_ys_ckt_snapshot_create(const SimCircuit *ckt);
SIM_YS_API void SIM_YS_CALL sim_ys_ckt_snapshot_destroy(SimCktSnapshot *snap);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_snapshot_restore(SimCircuit *ckt, const SimCktSnapshot *snap);
SIM_YS_API double SIM_YS_CALL sim_ys_ckt_snapshot_time(const SimCktSnapshot *snap);
SIM_YS_API SimCircuit * SIM_YS_CALL sim_ys_ckt_clone(const SimCircuit *ckt);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_mutate_elem_param(
    SimCircuit *ckt, int elem_id, int param_slot, double new_val, SimCktMutateMode mode);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_save_checkpoint_ex(const SimCircuit *ckt, const char *path);
SIM_YS_API int SIM_YS_CALL sim_ys_ckt_load_checkpoint_compat(
    SimCircuit *ckt, const char *path, SimCktMutateMode mode);

#ifdef __cplusplus
}
#endif

#endif

