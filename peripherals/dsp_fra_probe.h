#ifndef SIM_PERIPHERALS_DSP_FRA_PROBE_H
#define SIM_PERIPHERALS_DSP_FRA_PROBE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    DSP_FRA_MODE_COMPLETE_LOOP = 0, /* L(jw) = -DFT(a) / DFT(b) */
    DSP_FRA_MODE_PLANT = 1          /* G(jw) = DFT(y) / DFT(u) */
} DspFraMode;

typedef struct {
    DspFraMode mode;
    double fs_hz;
    double freq_hz;
    double amp;
    uint32_t settle_cycles;
    uint32_t meas_cycles;
} DspFraConfig;

typedef struct {
    DspFraConfig cfg;
    int initialized;
    uint64_t sample_idx;
    uint64_t meas_start_sample;
    uint64_t meas_end_sample;
    uint64_t meas_samples;
    double a_sum;
    double a_cos;
    double a_sin;
    double b_sum;
    double b_cos;
    double b_sin;
    double sum_c;
    double sum_s;
    double sum_cc;
    double sum_cs;
    double sum_ss;
    double a_min;
    double a_max;
    double b_min;
    double b_max;
    uint64_t sat_count;
} DspFraProbe;

typedef struct {
    int valid;
    double freq_hz;
    double resp_re;
    double resp_im;
    double gain_db;
    double phase_deg;
    double exc_mag;
    double resp_mag;
    double a_p2p;
    double b_p2p;
    int saturated;
    uint64_t sat_count;
    uint64_t meas_samples;
} DspFraResult;

DspFraConfig dsp_fra_default_config(void);
int dsp_fra_init(DspFraProbe *probe, const DspFraConfig *cfg);

/* Returns sinusoidal perturbation v_inj(t) = A * sin(2*pi*fm*k/fs) for current sample. */
double dsp_fra_injection(const DspFraProbe *probe);

/* Record synchronous sample pair (a, b):
   - COMPLETE_LOOP: a = pre-injection control signal, b = post-injection plant input
   - PLANT:         a = plant output y,                 b = injected excitation u */
void dsp_fra_record(DspFraProbe *probe, double sig_a, double sig_b, int is_saturated);

int dsp_fra_is_done(const DspFraProbe *probe);
double dsp_fra_required_duration_s(const DspFraProbe *probe);
int dsp_fra_finalize(const DspFraProbe *probe, DspFraResult *out);

#ifdef __cplusplus
}
#endif

#endif
