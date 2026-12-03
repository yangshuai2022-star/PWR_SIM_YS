#include "iir_biquad.h"

#include <math.h>
#include <stddef.h>

#define SIM_FILT_PI 3.14159265358979323846

int sim_biquad_validate(const SimBiquadCoeffs *c) {
    if (c == NULL) {
        return -1;
    }
    if (!isfinite(c->b0) || !isfinite(c->b1) || !isfinite(c->b2) ||
        !isfinite(c->a1) || !isfinite(c->a2)) {
        return -1;
    }
    return 0;
}

int sim_biquad_is_stable(const SimBiquadCoeffs *c) {
    if (sim_biquad_validate(c) != 0) {
        return 0;
    }
    /* Jury criterion for z^2 + a1*z + a2 = 0 */
    if (fabs(c->a2) >= 1.0) {
        return 0;
    }
    if ((1.0 + c->a1 + c->a2) <= 0.0 || (1.0 - c->a1 + c->a2) <= 0.0) {
        return 0;
    }
    return 1;
}

static int validate_fc_q_fs(double fc_hz, double q_factor, double fs_hz) {
    if (!isfinite(fc_hz) || !isfinite(q_factor) || !isfinite(fs_hz)) {
        return -1;
    }
    if (fc_hz <= 0.0 || fs_hz <= 0.0 || fc_hz >= 0.5 * fs_hz || q_factor <= 0.0) {
        return -1;
    }
    return 0;
}

int sim_biquad_design_lpf2(double fc_hz, double q_factor, double fs_hz, SimBiquadCoeffs *out) {
    if (out == NULL || validate_fc_q_fs(fc_hz, q_factor, fs_hz) != 0) {
        return -1;
    }
    double w0 = 2.0 * SIM_FILT_PI * fc_hz / fs_hz;
    double cw = cos(w0);
    double sw = sin(w0);
    double alpha = sw / (2.0 * q_factor);
    double inv_a0 = 1.0 / (1.0 + alpha);

    out->b0 = 0.5 * (1.0 - cw) * inv_a0;
    out->b1 = (1.0 - cw) * inv_a0;
    out->b2 = out->b0;
    out->a1 = (-2.0 * cw) * inv_a0;
    out->a2 = (1.0 - alpha) * inv_a0;
    return 0;
}

int sim_biquad_design_hpf2(double fc_hz, double q_factor, double fs_hz, SimBiquadCoeffs *out) {
    if (out == NULL || validate_fc_q_fs(fc_hz, q_factor, fs_hz) != 0) {
        return -1;
    }
    double w0 = 2.0 * SIM_FILT_PI * fc_hz / fs_hz;
    double cw = cos(w0);
    double sw = sin(w0);
    double alpha = sw / (2.0 * q_factor);
    double inv_a0 = 1.0 / (1.0 + alpha);

    out->b0 = 0.5 * (1.0 + cw) * inv_a0;
    out->b1 = -(1.0 + cw) * inv_a0;
    out->b2 = out->b0;
    out->a1 = (-2.0 * cw) * inv_a0;
    out->a2 = (1.0 - alpha) * inv_a0;
    return 0;
}

int sim_biquad_design_bpf2(double fc_hz, double q_factor, double fs_hz, SimBiquadCoeffs *out) {
    if (out == NULL || validate_fc_q_fs(fc_hz, q_factor, fs_hz) != 0) {
        return -1;
    }
    double w0 = 2.0 * SIM_FILT_PI * fc_hz / fs_hz;
    double cw = cos(w0);
    double sw = sin(w0);
    double alpha = sw / (2.0 * q_factor);
    double inv_a0 = 1.0 / (1.0 + alpha);

    out->b0 = alpha * inv_a0;
    out->b1 = 0.0;
    out->b2 = -alpha * inv_a0;
    out->a1 = (-2.0 * cw) * inv_a0;
    out->a2 = (1.0 - alpha) * inv_a0;
    return 0;
}

int sim_biquad_init(SimBiquad *f, const SimBiquadCoeffs *c, SimBiquadForm form) {
    if (f == NULL || sim_biquad_validate(c) != 0) {
        return -1;
    }
    f->coeffs = *c;
    f->form = form;
    sim_biquad_reset(f, 0.0, 0.0);
    return 0;
}

void sim_biquad_reset(SimBiquad *f, double x_dc, double y_dc) {
    if (f == NULL) {
        return;
    }
    if (f->form == SIM_BIQUAD_DF1) {
        f->s0 = x_dc;
        f->s1 = x_dc;
        f->s2 = y_dc;
        f->s3 = y_dc;
    } else {
        /* DF2T steady-state: y = b0*x + w1 => w1 = y - b0*x; w2 = b2*x - a2*y */
        f->s0 = y_dc - f->coeffs.b0 * x_dc;
        f->s1 = f->coeffs.b2 * x_dc - f->coeffs.a2 * y_dc;
        f->s2 = 0.0;
        f->s3 = 0.0;
    }
}

double sim_biquad_step(SimBiquad *f, double x) {
    if (f == NULL) {
        return 0.0;
    }
    const SimBiquadCoeffs *c = &f->coeffs;
    if (f->form == SIM_BIQUAD_DF1) {
        double y = c->b0 * x + c->b1 * f->s0 + c->b2 * f->s1 -
                   c->a1 * f->s2 - c->a2 * f->s3;
        f->s1 = f->s0;
        f->s0 = x;
        f->s3 = f->s2;
        f->s2 = y;
        return y;
    } else {
        double y = c->b0 * x + f->s0;
        f->s0 = c->b1 * x - c->a1 * y + f->s1;
        f->s1 = c->b2 * x - c->a2 * y;
        return y;
    }
}

int sim_biquad_cascade_init(SimBiquadCascade *cas,
                            const SimBiquadCoeffs *coeffs_arr,
                            uint32_t num_stages,
                            SimBiquadForm form) {
    if (cas == NULL || coeffs_arr == NULL || num_stages == 0u ||
        num_stages > SIM_BIQUAD_MAX_STAGES) {
        return -1;
    }
    cas->num_stages = num_stages;
    for (uint32_t i = 0u; i < num_stages; ++i) {
        if (sim_biquad_init(&cas->stages[i], &coeffs_arr[i], form) != 0) {
            return -1;
        }
    }
    return 0;
}

void sim_biquad_cascade_reset(SimBiquadCascade *cas) {
    if (cas == NULL) {
        return;
    }
    for (uint32_t i = 0u; i < cas->num_stages; ++i) {
        sim_biquad_reset(&cas->stages[i], 0.0, 0.0);
    }
}

double sim_biquad_cascade_step(SimBiquadCascade *cas, double x) {
    if (cas == NULL) {
        return 0.0;
    }
    double y = x;
    for (uint32_t i = 0u; i < cas->num_stages; ++i) {
        y = sim_biquad_step(&cas->stages[i], y);
    }
    return y;
}
