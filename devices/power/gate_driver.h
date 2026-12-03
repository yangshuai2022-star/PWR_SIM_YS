#ifndef SIM_DEVICES_GATE_DRIVER_H
#define SIM_DEVICES_GATE_DRIVER_H

typedef struct {
    double tau_s;
    double v_threshold;
} SimGateDriverParams;

SimGateDriverParams sim_gate_driver_default(void);
int sim_gate_driver_validate(const SimGateDriverParams *p);

/* Evaluate first-order RC driver voltage after elapsed_s towards logic_target (0 or 1). */
double sim_gate_driver_eval(const SimGateDriverParams *p, double v_start,
                            int logic_target, double elapsed_s);

/* Compute exact analytical threshold-crossing timestamp, or INFINITY if unchanged. */
double sim_gate_driver_crossing_time(const SimGateDriverParams *p, double t_start,
                                     double v_start, int logic_target, int current_channel);

#endif
