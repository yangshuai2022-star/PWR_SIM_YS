#ifndef SIM_YS_PUBLIC_ABM_H
#define SIM_YS_PUBLIC_ABM_H

#include "sim_ys_export.h"

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    SIM_ABM_OK = 0,
    SIM_ABM_INVALID,  /* Invalid pointer, configuration or nonfinite input. */
    SIM_ABM_DOMAIN,   /* Input or requested derivative is outside the domain. */
    SIM_ABM_RANGE,    /* Result or numerical representation is out of range. */
    SIM_ABM_SINGULAR  /* Zero denominator in an equilibrium or response. */
} SimAbmStatus;

typedef enum {
    SIM_ABM_CONST,
    SIM_ABM_SUM,
    SIM_ABM_MULT,
    SIM_ABM_GAIN,
    SIM_ABM_DIFF
} SimAbmBasicOp;

typedef enum {
    SIM_ABM_MATH_ABS,
    SIM_ABM_MATH_SQRT,
    SIM_ABM_MATH_PWR,
    SIM_ABM_MATH_PWRS,
    SIM_ABM_MATH_LOG,
    SIM_ABM_MATH_LOG10,
    SIM_ABM_MATH_EXP,
    SIM_ABM_MATH_SIN,
    SIM_ABM_MATH_COS,
    SIM_ABM_MATH_TAN,
    SIM_ABM_MATH_ATAN,
    SIM_ABM_MATH_ARCTAN = SIM_ABM_MATH_ATAN
} SimAbmMathOp;

typedef struct {
    double x;
    double y;
} SimAbmPoint;

typedef struct {
    const SimAbmPoint *points;
    size_t count;
} SimAbmTable;

typedef struct {
    double real;
    double imag;
} SimAbmComplex;

typedef struct {
    double frequency_hz;
    double first;  /* Amplitude in dB, linear magnitude, or real part. */
    double second; /* Phase in degrees/radians, or imaginary part. */
} SimAbmFreqPoint;

typedef enum {
    SIM_ABM_FREQ_DB_DEG,
    SIM_ABM_FREQ_DB_RAD,
    SIM_ABM_FREQ_MAG_DEG,
    SIM_ABM_FREQ_MAG_RAD,
    SIM_ABM_FREQ_REAL_IMAG
} SimAbmFreqFormat;

typedef struct {
    const SimAbmFreqPoint *points;
    size_t count;
    SimAbmFreqFormat format;
    double delay_s;
} SimAbmFreqTable;

enum {
    SIM_ABM_MAX_LAPLACE_ORDER = 16,
    SIM_ABM_MAX_CHEBYSHEV_SECTIONS = 16
};

typedef struct {
    size_t order;
    double rate_rad_s;
    double input_rate;
    double feedthrough;
    double denominator[SIM_ABM_MAX_LAPLACE_ORDER];
    double numerator[SIM_ABM_MAX_LAPLACE_ORDER + 1];
    double output_coeff[SIM_ABM_MAX_LAPLACE_ORDER];
} SimAbmLaplace;

typedef enum {
    SIM_ABM_CHEBYSHEV_LOPASS,
    SIM_ABM_CHEBYSHEV_HIPASS,
    SIM_ABM_CHEBYSHEV_BANDPASS,
    SIM_ABM_CHEBYSHEV_BANDREJ
} SimAbmChebyshevKind;

typedef struct {
    size_t order;
    size_t section_count;
    SimAbmLaplace sections[SIM_ABM_MAX_CHEBYSHEV_SECTIONS];
} SimAbmChebyshev;

/* Requires output. CONST uses a as its value and ignores b. GAIN uses a as
   input and b as gain. CONST sets both optional partials to zero; GAIN sets
   partial_b to zero because b is a parameter. DIFF computes a - b. */
SimAbmStatus SIM_YS_CALL sim_abm_basic(
    SimAbmBasicOp op, double a, double b, double *output, double *partial_a, double *partial_b);

/* Requires output; slope is optional and gives d(output)/d(input). Angles
   are in radians. LOG is natural log; both logs require input > 0. SQRT
   requires input >= 0, or > 0 if slope is requested. ABS uses slope 0 at zero.
   PWR is |input|^exponent; PWRS preserves the sign for nonzero inputs.
   Both reject zero input with negative exponent. At zero use PWR(0,0)=1,
   PWRS(0,0)=0. Requesting a slope there returns DOMAIN for PWR with exponent
   in (0,1) or PWRS with exponent in [0,1). Other zero-input power slopes
   are zero except PWRS with exponent 1, which gives 1. Other ops ignore exponent. */
SimAbmStatus SIM_YS_CALL sim_abm_math(
    SimAbmMathOp op, double input, double exponent, double *output, double *slope);

/* Finite input, gain and bounds with low <= high. Bounds use output units.
   Hard LIMIT clamps gain * input; slope is zero at and beyond either bound.
   SOFT_LIMIT uses a tanh centered between the bounds. Equal bounds give a
   constant output. Both require output and accept an optional input slope. */
SimAbmStatus SIM_YS_CALL sim_abm_limit(
    double input, double gain, double low, double high, double *output, double *slope);
SimAbmStatus SIM_YS_CALL sim_abm_soft_limit(
    double input, double gain, double low, double high, double *output, double *slope);

/* Supply at least one finite (x, y) point with strictly increasing x and
   input/output units respectively. The table borrows the immutable array.
   Linear evaluation requires output and accepts an optional slope. The slope
   uses the right-hand segment at knots; at the last knot and outside the table
   the value is held and slope is zero. One point gives a constant. */
SimAbmStatus SIM_YS_CALL sim_abm_table_configure(
    SimAbmTable *table, const SimAbmPoint *points, size_t count);
SimAbmStatus SIM_YS_CALL sim_abm_table_eval(
    const SimAbmTable *table, double input, double *output, double *slope);

/* Supply at least one finite row with strictly increasing nonnegative Hz.
   Linear magnitudes and delay_s must be nonnegative. Points remain borrowed
   and immutable. Evaluation interpolates log magnitude and phase over linear
   frequency, or linear amplitude next to a zero magnitude. Polar rows retain
   phase winding; real/imaginary rows use the shortest arc. Outside the band
   the response is zero; negative frequencies give the conjugate response.
   Delay multiplies the response by exp(-j * 2*pi*f * delay_s). */
SimAbmStatus SIM_YS_CALL sim_abm_freq_configure(
    SimAbmFreqTable *table, const SimAbmFreqPoint *points, size_t count,
    SimAbmFreqFormat format, double delay_s);
SimAbmStatus SIM_YS_CALL sim_abm_freq_eval(
    const SimAbmFreqTable *table, double frequency_hz, SimAbmComplex *output);

/* Returns |H(0)| when the first row is at 0 Hz, or zero otherwise.
   Use sim_abm_freq_eval for the signed/complex response. */
SimAbmStatus SIM_YS_CALL sim_abm_freq_dc_gain(
    const SimAbmFreqTable *table, double *gain);

/* Supply nonempty arrays of finite coefficients in ascending powers of s
   (rad/s). Trailing zeros are trimmed. Denominator must be nonzero, with
   order <= 16 and >= numerator order. A finite positive scale_rad_s sets
   the normalization rate; zero selects it automatically. The block stores
   the resulting coefficients by value and serves as immutable configuration. */
SimAbmStatus SIM_YS_CALL sim_abm_laplace_configure(
    SimAbmLaplace *block, const double *numerator, size_t numerator_count,
    const double *denominator, size_t denominator_count, double scale_rad_s);

/* Allocate block->order normalized states per instance. Initialize directly
   (e.g. all zero) or use this helper for equilibrium with a finite constant
   input. A zero constant denominator coefficient returns SINGULAR. */
SimAbmStatus SIM_YS_CALL sim_abm_laplace_init_equilibrium(
    const SimAbmLaplace *block, double input, double *state);

/* Call with the solver's candidate state and input. rhs and output are each
   optional. When supplied, rhs has block->order entries separate from state.
   Order-zero blocks need no state and yield only the feedthrough. */
void SIM_YS_CALL sim_abm_laplace_eval(
    const SimAbmLaplace *block, const double *state, double input, double *rhs, double *output);

/* Optional results. df_dx is order x order row-major, df_du and dy_dx
   each have order entries, and dy_du is the scalar feedthrough. */
void SIM_YS_CALL sim_abm_laplace_derivatives(
    const SimAbmLaplace *block, double *df_dx, double *df_du, double *dy_dx, double *dy_du);

/* Evaluates H(j*2*pi*f) for finite signed Hz. A pole returns SINGULAR. */
SimAbmStatus SIM_YS_CALL sim_abm_laplace_frequency(
    const SimAbmLaplace *block, double frequency_hz, SimAbmComplex *output);

/* H(s) = dc_gain / (1 + s / (2*pi*cutoff_hz)); cutoff_hz is finite and
   positive, and dc_gain is finite and signed. At cutoff |H| = |dc_gain|/sqrt(2).
   state[0] is the low-pass input estimate, before applying dc_gain. */
SimAbmStatus SIM_YS_CALL sim_abm_rc_lowpass_configure(
    SimAbmLaplace *block, double cutoff_hz, double dc_gain);

/* INTEG sets d(output)/dt = gain * input for finite gain. The single state
   holds the output and its initial value. */
SimAbmStatus SIM_YS_CALL sim_abm_integ_configure(SimAbmLaplace *block, double gain);

/* Ideal DIFFER multiplies gain by the analytic input derivative per second. */
double SIM_YS_CALL sim_abm_differ(double gain, double input_rate);

/* H(s) = gain*s/(1+tau_s*s), with finite gain and finite tau_s > 0 in
   seconds. state[0] is the low-pass input estimate, with pole at 1/tau_s rad/s. */
SimAbmStatus SIM_YS_CALL sim_abm_differ_configure(
    SimAbmLaplace *block, double gain, double tau_s);

/* Type-I Chebyshev. LP takes [pass, stop] increasing in Hz; HP takes the
   same pair decreasing. BP takes [stop1, pass1, pass2, stop2] and BR takes
   [pass1, stop1, stop2, pass2], both strictly increasing. All edges are
   finite and positive, as are ripple_db and stop_db with stop_db > ripple_db.
   Setup uses the edge array temporarily and stores the cascade by value.
   Prototype order is at most 16; band filters have twice that state order. */
SimAbmStatus SIM_YS_CALL sim_abm_chebyshev_configure(
    SimAbmChebyshev *filter, SimAbmChebyshevKind kind, const double *edges_hz,
    size_t edge_count, double ripple_db, double stop_db);

/* Allocate filter->order states arranged in sections[] order. rhs and
   output are optional; when supplied, rhs is separate from state. */
void SIM_YS_CALL sim_abm_chebyshev_eval(
    const SimAbmChebyshev *filter, const double *state, double input, double *rhs, double *output);

/* Returns the cascade response at signed frequency_hz. */
SimAbmStatus SIM_YS_CALL sim_abm_chebyshev_frequency(
    const SimAbmChebyshev *filter, double frequency_hz, SimAbmComplex *output);

#ifdef __cplusplus
}
#endif

#endif
