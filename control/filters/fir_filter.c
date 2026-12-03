#include "fir_filter.h"

#include <math.h>
#include <stddef.h>

#define SIM_FIR_PI 3.14159265358979323846

int sim_fir_init(SimFirFilter *f, const double *coeffs, uint32_t num_taps) {
    if (f == NULL || coeffs == NULL || num_taps == 0u || num_taps > SIM_FIR_MAX_TAPS) {
        return -1;
    }
    for (uint32_t i = 0u; i < SIM_FIR_MAX_TAPS; ++i) {
        f->coeffs[i] = 0.0;
        f->buf[i] = 0.0;
    }
    for (uint32_t i = 0u; i < num_taps; ++i) {
        if (!isfinite(coeffs[i])) {
            return -1;
        }
        f->coeffs[i] = coeffs[i];
    }
    f->num_taps = num_taps;
    f->head = 0u;
    return 0;
}

int sim_fir_init_moving_avg(SimFirFilter *f, uint32_t num_taps) {
    if (f == NULL || num_taps == 0u || num_taps > SIM_FIR_MAX_TAPS) {
        return -1;
    }
    double w = 1.0 / (double)num_taps;
    for (uint32_t i = 0u; i < SIM_FIR_MAX_TAPS; ++i) {
        f->coeffs[i] = (i < num_taps) ? w : 0.0;
        f->buf[i] = 0.0;
    }
    f->num_taps = num_taps;
    f->head = 0u;
    return 0;
}

int sim_fir_init_windowed_sinc_lpf(SimFirFilter *f,
                                   uint32_t num_taps,
                                   double fc_hz,
                                   double fs_hz) {
    if (f == NULL || num_taps == 0u || num_taps > SIM_FIR_MAX_TAPS) {
        return -1;
    }
    if (!isfinite(fc_hz) || !isfinite(fs_hz) || fc_hz <= 0.0 ||
        fs_hz <= 0.0 || fc_hz >= 0.5 * fs_hz) {
        return -1;
    }
    double fc_norm = fc_hz / fs_hz;
    double mid = 0.5 * (double)(num_taps - 1u);
    double sum = 0.0;

    for (uint32_t i = 0u; i < SIM_FIR_MAX_TAPS; ++i) {
        f->coeffs[i] = 0.0;
        f->buf[i] = 0.0;
    }

    for (uint32_t i = 0u; i < num_taps; ++i) {
        double d = (double)i - mid;
        double h_ideal;
        if (fabs(d) < 1e-12) {
            h_ideal = 2.0 * fc_norm;
        } else {
            h_ideal = sin(2.0 * SIM_FIR_PI * fc_norm * d) / (SIM_FIR_PI * d);
        }
        double win = (num_taps > 1u)
                         ? (0.54 - 0.46 * cos(2.0 * SIM_FIR_PI * (double)i / (double)(num_taps - 1u)))
                         : 1.0;
        f->coeffs[i] = h_ideal * win;
        sum += f->coeffs[i];
    }

    if (fabs(sum) < 1e-15) {
        return -1;
    }
    for (uint32_t i = 0u; i < num_taps; ++i) {
        f->coeffs[i] /= sum;
    }
    f->num_taps = num_taps;
    f->head = 0u;
    return 0;
}

void sim_fir_reset(SimFirFilter *f, double x_dc) {
    if (f == NULL) {
        return;
    }
    for (uint32_t i = 0u; i < f->num_taps; ++i) {
        f->buf[i] = x_dc;
    }
    f->head = 0u;
}

double sim_fir_step(SimFirFilter *f, double x) {
    if (f == NULL || f->num_taps == 0u) {
        return 0.0;
    }
    f->buf[f->head] = x;
    double acc = 0.0;
    uint32_t idx = f->head;
    for (uint32_t k = 0u; k < f->num_taps; ++k) {
        acc += f->coeffs[k] * f->buf[idx];
        idx = (idx == 0u) ? (f->num_taps - 1u) : (idx - 1u);
    }
    f->head = (f->head + 1u) % f->num_taps;
    return acc;
}
