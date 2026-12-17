#include "sim_ys/sim_ys_abm_circuit.h"

#include <math.h>
#include <string.h>

int sim_abm_source_eval(void *ctx, double t_s, const double *x,
                        size_t count, double *value, double *partials)
{
    (void)t_s;
    const SimAbmSource *source = ctx;
    if (!source || !value || (count && !x)) return 0;
    if (source->kind == SIM_ABM_SOURCE_BASIC) {
        SimAbmBasicOp op = source->config.basic.op;
        double parameter = source->config.basic.parameter;
        if (op == SIM_ABM_CONST)
            return count == 0 && sim_abm_basic(op, parameter, 0, value, NULL, NULL) == SIM_ABM_OK;
        if (op == SIM_ABM_GAIN)
            return count == 1 && sim_abm_basic(op, x[0], parameter, value, partials, NULL) == SIM_ABM_OK;
        return count == 2 && sim_abm_basic(op, x[0], x[1], value, partials,
                                            partials ? partials+1 : NULL) == SIM_ABM_OK;
    }
    if (count != 1) return 0;
    switch (source->kind) {
    case SIM_ABM_SOURCE_MATH:
        return sim_abm_math(source->config.math.op, x[0], source->config.math.exponent,
                            value, partials) == SIM_ABM_OK;
    case SIM_ABM_SOURCE_LIMIT:
        return sim_abm_limit(x[0], source->config.limit.gain, source->config.limit.low,
                             source->config.limit.high, value, partials) == SIM_ABM_OK;
    case SIM_ABM_SOURCE_SOFT_LIMIT:
        return sim_abm_soft_limit(x[0], source->config.limit.gain, source->config.limit.low,
                                  source->config.limit.high, value, partials) == SIM_ABM_OK;
    case SIM_ABM_SOURCE_TABLE:
        return sim_abm_table_eval(&source->config.table, x[0], value, partials) == SIM_ABM_OK;
    default:
        return 0;
    }
}

int SIM_YS_CALL sim_abm_circuit_add_iv_resistor(
    SimCircuit *ckt, const char *name, int n_pos, int n_neg,
    SimAbmSource *source, const SimAbmPoint *points, size_t count)
{
    SimAbmSource configured = {.kind = SIM_ABM_SOURCE_TABLE};
    if (source == NULL || count < 2U ||
        sim_abm_table_configure(&configured.config.table, points, count) != SIM_ABM_OK) {
        return -1;
    }
    for (size_t i = 0; i < count - 1U; ++i) {
        const SimAbmTable segment = {.points = &points[i], .count = 2U};
        double current;
        double slope;
        if (sim_abm_table_eval(&segment, points[i].x, &current, &slope) != SIM_ABM_OK) {
            return -1;
        }
    }

    const SimCktAbmInput control = {.kind = SIM_CKT_ABM_DIFF_V, .n_pos = n_pos, .n_neg = n_neg};
    int elem = sim_ys_ckt_add_abm_i(ckt, name, n_pos, n_neg, &control, 1U,
                                  sim_abm_source_eval, source);
    if (elem >= 0) {
        *source = configured;
        double knots[SIM_CKT_MAX_ABM_KNOTS];
        size_t kcnt = count <= SIM_CKT_MAX_ABM_KNOTS ? count : 0u;
        for (size_t i = 0; i < kcnt; ++i) {
            knots[i] = points[i].x;
        }
        if (kcnt >= 2u) {
            SimCktAbmHingeSpec hspec = {
                .regularity = SIM_CKT_ABM_PWL_HINGED,
                .input_port = 0u,
                .knot_count = kcnt,
                .knots = knots
            };
            (void)sim_ys_ckt_set_abm_hinges(ckt, elem, &hspec);
        }
    }
    return elem;
}

int sim_abm_circuit_rows(const SimAbmLaplace *block, SimAbmCircuitRow *rows, size_t capacity)
{
    if (!block || !rows || block->order >= SIM_CKT_MAX_ABM_INPUTS ||
        capacity <= block->order) return 0;
    const size_t n = block->order;
    double a[SIM_CKT_MAX_ABM_INPUTS * SIM_CKT_MAX_ABM_INPUTS];
    double b[SIM_CKT_MAX_ABM_INPUTS], c[SIM_CKT_MAX_ABM_INPUTS], d;
    sim_abm_laplace_derivatives(block, a, b, c, &d);
    for (size_t i = 0; i <= n; ++i) {
        rows[i].count = n + 1;
        rows[i].weight[0] = i < n ? b[i] : d;
        memcpy(rows[i].weight + 1, i < n ? a + i*n : c, n * sizeof(double));
    }
    return 1;
}

int sim_abm_circuit_row_eval(void *ctx, double t_s, const double *inputs,
                             size_t count, double *value, double *partials)
{
    (void)t_s;
    const SimAbmCircuitRow *row = ctx;
    if (!row || !inputs || !value || count != row->count || count > SIM_CKT_MAX_ABM_INPUTS)
        return 0;
    double sum = 0.0;
    for (size_t i = 0; i < count; ++i) sum += inputs[i] * row->weight[i];
    if (!isfinite(sum)) return 0;
    *value = sum;
    if (partials) memcpy(partials, row->weight, count * sizeof(double));
    return 1;
}
