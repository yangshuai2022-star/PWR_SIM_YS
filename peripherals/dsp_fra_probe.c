#include "dsp_fra_probe.h"

#include <float.h>
#include <math.h>
#include <string.h>

#define DSP_FRA_TWO_PI 6.283185307179586476925286766559

DspFraConfig dsp_fra_default_config(void)
{
    DspFraConfig c;
    memset(&c, 0, sizeof(c));
    c.mode = DSP_FRA_MODE_COMPLETE_LOOP;
    c.fs_hz = 100e3;
    c.freq_hz = 1e3;
    c.amp = 0.01;
    c.settle_cycles = 4u;
    c.meas_cycles = 6u;
    return c;
}

int dsp_fra_init(DspFraProbe *probe, const DspFraConfig *cfg)
{
    if (probe == NULL || cfg == NULL ||
        !isfinite(cfg->fs_hz) || cfg->fs_hz <= 0.0 ||
        !isfinite(cfg->freq_hz) || cfg->freq_hz <= 0.0 ||
        cfg->freq_hz >= 0.5 * cfg->fs_hz ||
        !isfinite(cfg->amp) || cfg->amp <= 0.0 ||
        cfg->meas_cycles == 0u) {
        return 0;
    }
    memset(probe, 0, sizeof(*probe));
    probe->cfg = *cfg;
    probe->initialized = 1;

    double spc = cfg->fs_hz / cfg->freq_hz;
    probe->meas_start_sample = (cfg->settle_cycles > 0u)
        ? (uint64_t)llround((double)cfg->settle_cycles * spc) : 0ULL;
    if (cfg->settle_cycles > 0u && probe->meas_start_sample < 16ULL) {
        probe->meas_start_sample = 16ULL;
    }
    uint64_t n_meas = (uint64_t)llround((double)cfg->meas_cycles * spc);
    if (n_meas < 48ULL) {
        uint64_t extra_cycles = (uint64_t)ceil(48.0 / spc);
        n_meas = (uint64_t)llround((double)extra_cycles * spc);
        if (n_meas < 48ULL) {
            n_meas = 48ULL;
        }
    }
    probe->meas_samples = n_meas;
    probe->meas_end_sample = probe->meas_start_sample + n_meas;
    probe->a_min = DBL_MAX;
    probe->a_max = -DBL_MAX;
    probe->b_min = DBL_MAX;
    probe->b_max = -DBL_MAX;
    return 1;
}

double dsp_fra_injection(const DspFraProbe *probe)
{
    if (probe == NULL || !probe->initialized ||
        probe->sample_idx >= probe->meas_end_sample) {
        return 0.0;
    }
    double phase = DSP_FRA_TWO_PI * probe->cfg.freq_hz *
                   ((double)probe->sample_idx / probe->cfg.fs_hz);
    return probe->cfg.amp * sin(phase);
}

void dsp_fra_record(DspFraProbe *probe, double sig_a, double sig_b, int is_saturated)
{
    if (probe == NULL || !probe->initialized) {
        return;
    }
    if (probe->sample_idx >= probe->meas_start_sample &&
        probe->sample_idx < probe->meas_end_sample) {
        double phase = DSP_FRA_TWO_PI * probe->cfg.freq_hz *
                       ((double)probe->sample_idx / probe->cfg.fs_hz);
        double cs = cos(phase);
        double sn = sin(phase);
        probe->a_sum += sig_a;
        probe->a_cos += sig_a * cs;
        probe->a_sin += sig_a * sn;
        probe->b_sum += sig_b;
        probe->b_cos += sig_b * cs;
        probe->b_sin += sig_b * sn;
        probe->sum_c += cs;
        probe->sum_s += sn;
        probe->sum_cc += cs * cs;
        probe->sum_cs += cs * sn;
        probe->sum_ss += sn * sn;
        if (sig_a < probe->a_min) probe->a_min = sig_a;
        if (sig_a > probe->a_max) probe->a_max = sig_a;
        if (sig_b < probe->b_min) probe->b_min = sig_b;
        if (sig_b > probe->b_max) probe->b_max = sig_b;
        if (is_saturated) {
            probe->sat_count++;
        }
    }
    probe->sample_idx++;
}

int dsp_fra_is_done(const DspFraProbe *probe)
{
    if (probe == NULL || !probe->initialized) {
        return 0;
    }
    return probe->sample_idx >= probe->meas_end_sample ? 1 : 0;
}

double dsp_fra_required_duration_s(const DspFraProbe *probe)
{
    if (probe == NULL || !probe->initialized) {
        return 0.0;
    }
    return (double)(probe->meas_end_sample + 2ULL) / probe->cfg.fs_hz;
}

static int solve_3x3(const double mat[3][3], const double rhs[3], double sol[3])
{
    double a[3][4];
    for (int r = 0; r < 3; ++r) {
        for (int c = 0; c < 3; ++c) {
            a[r][c] = mat[r][c];
        }
        a[r][3] = rhs[r];
    }
    for (int col = 0; col < 3; ++col) {
        int piv = col;
        double max_v = fabs(a[col][col]);
        for (int r = col + 1; r < 3; ++r) {
            double v = fabs(a[r][col]);
            if (v > max_v) {
                max_v = v;
                piv = r;
            }
        }
        if (max_v <= 1e-18) {
            return 0;
        }
        if (piv != col) {
            for (int c = col; c < 4; ++c) {
                double tmp = a[col][c];
                a[col][c] = a[piv][c];
                a[piv][c] = tmp;
            }
        }
        double inv = 1.0 / a[col][col];
        for (int r = col + 1; r < 3; ++r) {
            double f = a[r][col] * inv;
            for (int c = col; c < 4; ++c) {
                a[r][c] -= f * a[col][c];
            }
        }
    }
    for (int r = 2; r >= 0; --r) {
        double s = a[r][3];
        for (int c = r + 1; c < 3; ++c) {
            s -= a[r][c] * sol[c];
        }
        sol[r] = s / a[r][r];
    }
    return isfinite(sol[0]) && isfinite(sol[1]) && isfinite(sol[2]);
}

int dsp_fra_finalize(const DspFraProbe *probe, DspFraResult *out)
{
    if (out != NULL) {
        memset(out, 0, sizeof(*out));
    }
    if (probe == NULL || out == NULL || !probe->initialized ||
        probe->sample_idx < probe->meas_end_sample || probe->meas_samples == 0ULL) {
        return 0;
    }

    /* 3x3 [1, cos, sin] least-squares eliminates DC and fractional-cycle leakage. */
    double n = (double)probe->meas_samples;
    double gram[3][3] = {
        {n, probe->sum_c, probe->sum_s},
        {probe->sum_c, probe->sum_cc, probe->sum_cs},
        {probe->sum_s, probe->sum_cs, probe->sum_ss}
    };
    double rhs_a[3] = {probe->a_sum, probe->a_cos, probe->a_sin};
    double rhs_b[3] = {probe->b_sum, probe->b_cos, probe->b_sin};
    double sol_a[3] = {0.0, 0.0, 0.0};
    double sol_b[3] = {0.0, 0.0, 0.0};
    if (!solve_3x3(gram, rhs_a, sol_a) || !solve_3x3(gram, rhs_b, sol_b)) {
        return 0;
    }

    double a_re = sol_a[1];
    double a_im = -sol_a[2];
    double b_re = sol_b[1];
    double b_im = -sol_b[2];

    double denom = b_re * b_re + b_im * b_im;
    if (!isfinite(denom) || denom <= 1e-30) {
        return 0;
    }

    double sign = (probe->cfg.mode == DSP_FRA_MODE_COMPLETE_LOOP) ? -1.0 : 1.0;
    double num_re = sign * (a_re * b_re + a_im * b_im);
    double num_im = sign * (a_im * b_re - a_re * b_im);

    double resp_re = num_re / denom;
    double resp_im = num_im / denom;
    double mag = hypot(resp_re, resp_im);

    out->valid = isfinite(mag) ? 1 : 0;
    out->freq_hz = probe->cfg.freq_hz;
    out->resp_re = resp_re;
    out->resp_im = resp_im;
    out->gain_db = 20.0 * log10(mag > 1e-300 ? mag : 1e-300);
    out->phase_deg = atan2(resp_im, resp_re) * (180.0 / (0.5 * DSP_FRA_TWO_PI));
    out->exc_mag = hypot(b_re, b_im);
    out->resp_mag = hypot(a_re, a_im);
    out->a_p2p = probe->a_max - probe->a_min;
    out->b_p2p = probe->b_max - probe->b_min;
    out->saturated = (probe->sat_count > 0ULL) ? 1 : 0;
    out->sat_count = probe->sat_count;
    out->meas_samples = probe->meas_samples;
    return out->valid;
}
