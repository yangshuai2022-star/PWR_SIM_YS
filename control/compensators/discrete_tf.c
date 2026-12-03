#include "discrete_tf.h"

#include <math.h>
#include <string.h>

static int valid_bounds(double fs_hz, double u_min, double u_max)
{
    return isfinite(fs_hz) && fs_hz > 0.0 &&
           isfinite(u_min) && isfinite(u_max) && u_min <= u_max;
}

int sim_dtf_init_sos(SimDiscreteTf *tf, const SimDiscreteTfConfig *cfg)
{
    if (tf == NULL || cfg == NULL || !valid_bounds(cfg->fs_hz, cfg->u_min, cfg->u_max) ||
        cfg->num_stages == 0u || cfg->num_stages > SIM_DTF_MAX_STAGES) {
        return -1;
    }
    memset(tf, 0, sizeof(*tf));
    tf->form = SIM_DTF_FORM_SOS;
    tf->fs_hz = cfg->fs_hz;
    tf->u_min = cfg->u_min;
    tf->u_max = cfg->u_max;
    if (sim_biquad_cascade_init(&tf->sos, cfg->stages, cfg->num_stages, SIM_BIQUAD_DF2T) != 0) {
        return -1;
    }
    return 0;
}

int sim_dtf_init_ba(SimDiscreteTf *tf,
                    const double *b, size_t nb,
                    const double *a, size_t na,
                    double fs_hz, double u_min, double u_max)
{
    if (tf == NULL || b == NULL || a == NULL || nb == 0u || na == 0u ||
        nb > SIM_DTF_MAX_ORDER + 1u || na > SIM_DTF_MAX_ORDER + 1u ||
        !valid_bounds(fs_hz, u_min, u_max) || !isfinite(a[0]) || fabs(a[0]) < 1e-30) {
        return -1;
    }
    memset(tf, 0, sizeof(*tf));
    tf->form = SIM_DTF_FORM_DIRECT_BA;
    tf->fs_hz = fs_hz;
    tf->u_min = u_min;
    tf->u_max = u_max;

    size_t max_len = nb > na ? nb : na;
    tf->order = (uint32_t)(max_len > 1u ? max_len - 1u : 1u);
    double inv_a0 = 1.0 / a[0];
    for (size_t i = 0; i < nb; ++i) {
        if (!isfinite(b[i])) {
            return -1;
        }
        tf->b[i] = b[i] * inv_a0;
    }
    tf->a[0] = 1.0;
    for (size_t j = 1; j < na; ++j) {
        if (!isfinite(a[j])) {
            return -1;
        }
        tf->a[j] = a[j] * inv_a0;
    }
    return 0;
}

int sim_dtf_validate_fs(const SimDiscreteTf *tf, double isr_fs_hz, double rel_tol)
{
    if (tf == NULL || !isfinite(tf->fs_hz) || tf->fs_hz <= 0.0 ||
        !isfinite(isr_fs_hz) || isr_fs_hz <= 0.0) {
        return -1;
    }
    double tol = (isfinite(rel_tol) && rel_tol > 0.0) ? rel_tol : 1e-6;
    double diff = fabs(tf->fs_hz - isr_fs_hz) / tf->fs_hz;
    return diff <= tol ? 0 : -1;
}

void sim_dtf_reset(SimDiscreteTf *tf, double y_dc)
{
    if (tf == NULL) {
        return;
    }
    double y0 = y_dc;
    if (y0 < tf->u_min) y0 = tf->u_min;
    if (y0 > tf->u_max) y0 = tf->u_max;

    if (tf->form == SIM_DTF_FORM_SOS) {
        sim_biquad_cascade_reset(&tf->sos);
        int int_idx = -1;
        for (uint32_t i = 0u; i < tf->sos.num_stages; ++i) {
            const SimBiquadCoeffs *c = &tf->sos.stages[i].coeffs;
            if (fabs(1.0 + c->a1 + c->a2) < 1e-6) {
                int_idx = (int)i;
                break;
            }
        }
        if (int_idx >= 0 && y0 != 0.0) {
            double gain_after = 1.0;
            for (uint32_t i = (uint32_t)int_idx + 1u; i < tf->sos.num_stages; ++i) {
                const SimBiquadCoeffs *c = &tf->sos.stages[i].coeffs;
                double den = 1.0 + c->a1 + c->a2;
                double num = c->b0 + c->b1 + c->b2;
                if (fabs(den) > 1e-12) {
                    gain_after *= num / den;
                }
            }
            double y_stage = (fabs(gain_after) > 1e-12) ? (y0 / gain_after) : y0;
            sim_biquad_reset(&tf->sos.stages[int_idx], 0.0, y_stage);
            double x_stage = y_stage;
            for (uint32_t i = (uint32_t)int_idx + 1u; i < tf->sos.num_stages; ++i) {
                const SimBiquadCoeffs *c = &tf->sos.stages[i].coeffs;
                double den = 1.0 + c->a1 + c->a2;
                double num = c->b0 + c->b1 + c->b2;
                double y_next = (fabs(den) > 1e-12) ? x_stage * (num / den) : x_stage;
                sim_biquad_reset(&tf->sos.stages[i], x_stage, y_next);
                x_stage = y_next;
            }
        }
    } else {
        memset(tf->d, 0, sizeof(tf->d));
        double sum_a = 1.0;
        for (uint32_t j = 1u; j <= tf->order; ++j) {
            sum_a += tf->a[j];
        }
        if (fabs(sum_a) < 1e-6 && y0 != 0.0 && tf->order > 0u) {
            double acc = 0.0;
            for (uint32_t k = tf->order; k >= 1u; --k) {
                acc += -tf->a[k] * y0;
                tf->d[k - 1u] = acc;
            }
        }
    }

    tf->y_out = y0;
    tf->y_raw_prev = y0;
    tf->saturated = 0;
}

static double direct_ba_step(SimDiscreteTf *tf, double x)
{
    double y = tf->b[0] * x + tf->d[0];
    for (uint32_t k = 0u; k + 1u < tf->order; ++k) {
        tf->d[k] = tf->b[k + 1u] * x - tf->a[k + 1u] * y + tf->d[k + 1u];
    }
    if (tf->order > 0u) {
        tf->d[tf->order - 1u] = tf->b[tf->order] * x - tf->a[tf->order] * y;
    }
    return y;
}

double sim_dtf_step(SimDiscreteTf *tf, double x, int *saturated_out)
{
    if (saturated_out != NULL) {
        *saturated_out = 0;
    }
    if (tf == NULL || !isfinite(x)) {
        return 0.0;
    }

    SimDiscreteTf trial = *tf;
    double y_raw = (trial.form == SIM_DTF_FORM_SOS)
        ? sim_biquad_cascade_step(&trial.sos, x)
        : direct_ba_step(&trial, x);

    int sat = 0;
    int freeze = 0;
    double y_clamped = y_raw;
    if (y_raw > tf->u_max || y_raw < tf->u_min) {
        double y_next_old = tf->y_raw_prev;
        double y_next_new = y_raw;
        if (tf->form == SIM_DTF_FORM_SOS) {
            SimBiquadCascade tmp_old = tf->sos;
            SimBiquadCascade tmp_new = trial.sos;
            y_next_old = sim_biquad_cascade_step(&tmp_old, 0.0);
            y_next_new = sim_biquad_cascade_step(&tmp_new, 0.0);
        } else {
            SimDiscreteTf tmp_old = *tf;
            SimDiscreteTf tmp_new = trial;
            y_next_old = direct_ba_step(&tmp_old, 0.0);
            y_next_new = direct_ba_step(&tmp_new, 0.0);
        }
        if (y_raw > tf->u_max) {
            y_clamped = tf->u_max;
            sat = 1;
            if (tf->saturated && y_next_new >= y_next_old) {
                freeze = 1;
            }
        } else {
            y_clamped = tf->u_min;
            sat = 1;
            if (tf->saturated && y_next_new <= y_next_old) {
                freeze = 1;
            }
        }
    }

    if (!freeze) {
        *tf = trial;
        tf->y_raw_prev = y_raw;
    }
    tf->y_out = y_clamped;
    tf->saturated = sat;
    if (saturated_out != NULL) {
        *saturated_out = sat;
    }
    return y_clamped;
}
