#ifndef SIM_DEVICES_ANALOG_ZCD_DETECTOR_H
#define SIM_DEVICES_ANALOG_ZCD_DETECTOR_H

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    double v_th_v;
    double v_hyst_v;
    double blanking_s;
    double valley_delay_s;
    int detect_falling;
} SimZcdParams;

typedef struct {
    int armed;
    int triggered;
    double blank_until_s;
    double zcd_event_t_s;
    double valley_target_t_s;
} SimZcdState;

SimZcdParams sim_zcd_default(void);
int sim_zcd_validate(const SimZcdParams *p);

void sim_zcd_init(SimZcdState *st, double t0);
void sim_zcd_on_turn_off(SimZcdState *st, const SimZcdParams *p, double t_now);

double sim_zcd_guard(const SimZcdParams *p,
                     const SimZcdState *st,
                     double v_aux_v);

int sim_zcd_eval(SimZcdState *st,
                 const SimZcdParams *p,
                 double t_now,
                 double v_aux_v,
                 double *valley_t_out);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_ANALOG_ZCD_DETECTOR_H */
