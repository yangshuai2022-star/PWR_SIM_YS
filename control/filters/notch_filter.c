#include "notch_filter.h"

#include <math.h>
#include <stddef.h>

#define SIM_NOTCH_PI 3.14159265358979323846

static int compute_notch_coeffs(double f0_hz,
                                double q_factor,
                                double fs_hz,
                                SimBiquadCoeffs *out) {
    if (out == NULL || !isfinite(f0_hz) || !isfinite(q_factor) || !isfinite(fs_hz)) {
        return -1;
    }
    if (f0_hz <= 0.0 || fs_hz <= 0.0 || f0_hz >= 0.5 * fs_hz || q_factor <= 0.0) {
        return -1;
    }
    double w0 = 2.0 * SIM_NOTCH_PI * f0_hz / fs_hz;
    double cw = cos(w0);
    double sw = sin(w0);
    double alpha = sw / (2.0 * q_factor);
    double inv_a0 = 1.0 / (1.0 + alpha);

    out->b0 = inv_a0;
    out->b1 = (-2.0 * cw) * inv_a0;
    out->b2 = inv_a0;
    out->a1 = (-2.0 * cw) * inv_a0;
    out->a2 = (1.0 - alpha) * inv_a0;
    return 0;
}

int sim_notch_init(SimNotchFilter *nf, double f0_hz, double q_factor, double fs_hz) {
    if (nf == NULL) {
        return -1;
    }
    SimBiquadCoeffs c;
    if (compute_notch_coeffs(f0_hz, q_factor, fs_hz, &c) != 0) {
        return -1;
    }
    nf->f0_hz = f0_hz;
    nf->q_factor = q_factor;
    nf->fs_hz = fs_hz;
    return sim_biquad_init(&nf->biquad, &c, SIM_BIQUAD_DF1);
}

int sim_notch_update_freq(SimNotchFilter *nf, double f0_hz, double q_factor) {
    if (nf == NULL) {
        return -1;
    }
    SimBiquadCoeffs c;
    if (compute_notch_coeffs(f0_hz, q_factor, nf->fs_hz, &c) != 0) {
        return -1;
    }
    nf->f0_hz = f0_hz;
    nf->q_factor = q_factor;
    nf->biquad.coeffs = c;
    return 0;
}

void sim_notch_reset(SimNotchFilter *nf, double x_dc) {
    if (nf == NULL) {
        return;
    }
    sim_biquad_reset(&nf->biquad, x_dc, x_dc);
}

double sim_notch_step(SimNotchFilter *nf, double x) {
    if (nf == NULL) {
        return 0.0;
    }
    return sim_biquad_step(&nf->biquad, x);
}
