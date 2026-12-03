#ifndef SIM_DEVICES_SOURCES_H
#define SIM_DEVICES_SOURCES_H

typedef struct {
    double rms_v;
    double freq_hz;
    double phase_rad;
    double cin_f;
    double cin_tau_s;
} SimAcSourceParams;

typedef struct {
    double voltage_v;
    double r_series_ohm;
} SimDcSourceParams;

typedef struct {
    double t_delay_s;
    double period_s;
    double on_time_s;
    unsigned pulse_count;
} SimPulseSourceParams;

SimAcSourceParams sim_ac_source_default(void);
int sim_ac_source_validate(const SimAcSourceParams *p);
double sim_ac_source_peak_v(const SimAcSourceParams *p);
double sim_ac_source_omega(const SimAcSourceParams *p);
double sim_ac_source_voltage(const SimAcSourceParams *p, double t_s);
double sim_ac_source_dv_dt(const SimAcSourceParams *p, double t_s);
double sim_ac_source_cin_current(const SimAcSourceParams *p, double t_s);

SimDcSourceParams sim_dc_source_default(void);
int sim_dc_source_validate(const SimDcSourceParams *p);

SimPulseSourceParams sim_pulse_source_default(void);
int sim_pulse_source_validate(const SimPulseSourceParams *p);

#endif
