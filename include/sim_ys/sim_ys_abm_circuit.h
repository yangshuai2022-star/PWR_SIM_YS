#ifndef SIM_YS_ABM_CIRCUIT_H
#define SIM_YS_ABM_CIRCUIT_H

#include "sim_ys_abm.h"
#include "sim_ys_circuit.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    SIM_ABM_SOURCE_BASIC, SIM_ABM_SOURCE_MATH, SIM_ABM_SOURCE_LIMIT,
    SIM_ABM_SOURCE_SOFT_LIMIT, SIM_ABM_SOURCE_TABLE
} SimAbmSourceKind;

typedef struct {
    SimAbmSourceKind kind;
    union {
        struct { SimAbmBasicOp op; double parameter; } basic;
        struct { SimAbmMathOp op; double exponent; } math;
        struct { double gain, low, high; } limit;
        SimAbmTable table;
    } config;
} SimAbmSource;

/* Bind to an ABM voltage or current source with a caller-owned SimAbmSource
   as ctx. Keep the source and any table points alive and immutable. CONST
   takes zero ports and reads basic.parameter as the output; GAIN takes one
   and uses it as gain. SUM/DIFF/MULT take two ordered ports. MATH, LIMIT,
   SOFT_LIMIT and TABLE each take one port. Configure the TABLE member with
   sim_abm_table_configure. Time in seconds is unused. Returns 1 on success,
   with optional partials[count] in port order, or 0 on evaluation failure. */
int sim_abm_source_eval(void *source, double t_s, const double *inputs,
                        size_t count, double *value, double *partials);

/* n_pos and n_neg must be distinct existing circuit nodes; optional name is copied.
   Points are (V(n_pos,n_neg) in volts, I(n_pos,n_neg) in amperes).
   Use at least two finite points with strictly increasing voltage and finite
   segment slopes. Current holds the end values outside the table. The slope
   at each knot is the right-hand slope, zero at the last knot.
   On success, initializes source and returns the element ID. Keep source and
   points unchanged until circuit destruction. On failure, returns -1 and
   leaves source untouched. */
int SIM_YS_CALL sim_abm_circuit_add_iv_resistor(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    SimAbmSource *source, const SimAbmPoint *points, size_t count);

typedef struct {
    size_t count;
    double weight[SIM_CKT_MAX_ABM_INPUTS];
} SimAbmCircuitRow;

/* Convert a configured block of order n < SIM_CKT_MAX_ABM_INPUTS into n+1
   rows, with caller capacity >= n+1. Each uses ports (input, x[0], ..., x[n-1]).
   Rows 0..n-1 drive 1 F state capacitors from ground to state nodes; row n
   drives the voltage or current output. Returns 1 on success or 0 on invalid
   arguments. Keep the configured rows alive and immutable while bound. */
int sim_abm_circuit_rows(const SimAbmLaplace *block, SimAbmCircuitRow *rows, size_t capacity);

/* Bind a single row as ctx. Requires value and exactly row->count inputs.
   Optional partials receive the port weights. t_s is unused. Returns 1 on
   success, or 0 for invalid arguments or a nonfinite result. */
int sim_abm_circuit_row_eval(void *row, double t_s, const double *inputs,
                             size_t count, double *value, double *partials);

#ifdef __cplusplus
}
#endif
#endif
