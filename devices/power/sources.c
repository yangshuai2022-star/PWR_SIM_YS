#include "sources.h"

#include <math.h>
#include <stddef.h>

static const double SIM_PI = 3.14159265358979323846;
static const double SIM_SQRT2 = 1.41421356237309504880;

SimAcSourceParams sim_ac_source_default(void)
{
    return (SimAcSourceParams){
        .rms_v = 220.0,
        .freq_hz = 50.0,
        .phase_rad = 0.0,
        .cin_f = 1e-6,
        .cin_tau_s = 1e-9
    };
}

int sim_ac_source_validate(const SimAcSourceParams *p)
{
    if (p == NULL) {
        return 0;
    }
    return isfinite(p->rms_v) && p->rms_v >= 0.0 &&
           isfinite(p->freq_hz) && p->freq_hz > 0.0 &&
           isfinite(p->phase_rad) &&
           isfinite(p->cin_f) && p->cin_f >= 0.0 &&
           isfinite(p->cin_tau_s) && p->cin_tau_s > 0.0;
}

double sim_ac_source_peak_v(const SimAcSourceParams *p)
{
    return p->rms_v * SIM_SQRT2;
}

double sim_ac_source_omega(const SimAcSourceParams *p)
{
    return 2.0 * SIM_PI * p->freq_hz;
}

double sim_ac_source_voltage(const SimAcSourceParams *p, double t_s)
{
    return sim_ac_source_peak_v(p) * sin(sim_ac_source_omega(p) * t_s + p->phase_rad);
}

double sim_ac_source_dv_dt(const SimAcSourceParams *p, double t_s)
{
    double peak = sim_ac_source_peak_v(p);
    double omega = sim_ac_source_omega(p);
    return peak * omega * cos(omega * t_s + p->phase_rad);
}

double sim_ac_source_cin_current(const SimAcSourceParams *p, double t_s)
{
    if (p->cin_f <= 0.0) {
        return 0.0;
    }
    double peak = sim_ac_source_peak_v(p);
    double omega = sim_ac_source_omega(p);
    double phase = omega * t_s + p->phase_rad;
    double k = omega * p->cin_tau_s;
    return p->cin_f * peak * omega / (1.0 + k * k) *
           (cos(phase) + k * sin(phase) - exp(-t_s / p->cin_tau_s));
}

SimDcSourceParams sim_dc_source_default(void)
{
    return (SimDcSourceParams){
        .voltage_v = 400.0,
        .r_series_ohm = 0.0
    };
}

int sim_dc_source_validate(const SimDcSourceParams *p)
{
    if (p == NULL) {
        return 0;
    }
    return isfinite(p->voltage_v) && isfinite(p->r_series_ohm) && p->r_series_ohm >= 0.0;
}

SimPulseSourceParams sim_pulse_source_default(void)
{
    return (SimPulseSourceParams){
        .t_delay_s = 100.1763e-3,
        .period_s = 25e-6,
        .on_time_s = 1.2e-6,
        .pulse_count = 5
    };
}

int sim_pulse_source_validate(const SimPulseSourceParams *p)
{
    if (p == NULL) {
        return 0;
    }
    return isfinite(p->t_delay_s) && p->t_delay_s >= 0.0 &&
           isfinite(p->period_s) && p->period_s > 0.0 &&
           isfinite(p->on_time_s) && p->on_time_s > 0.0 &&
           p->on_time_s < p->period_s;
}
