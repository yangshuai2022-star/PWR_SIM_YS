#ifndef SIM_CONTROL_COMPENSATORS_PI_PIF_PID_H
#define SIM_CONTROL_COMPENSATORS_PI_PIF_PID_H

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    SIM_INT_BACKWARD_EULER = 0,
    SIM_INT_TUSTIN = 1
} SimIntMethod;

typedef struct {
    double kp;
    double ki;
    double kb_aw;
    double u_min;
    double u_max;
    double ts_s;
    SimIntMethod int_method;
} SimPiParams;

typedef struct {
    double integ;
    double prev_err;
    double u_out;
} SimPiState;

typedef struct {
    double prev_err;
    double u_pi;
    double u_out;
} SimIncPiState;

typedef struct {
    double kp;
    double ki;
    double kd;
    double n_filter_rad_s;
    double kb_aw;
    double u_min;
    double u_max;
    double ts_s;
    SimIntMethod int_method;
    int derivative_on_meas;
} SimPidParams;

typedef struct {
    double integ;
    double deriv;
    double prev_err;
    double prev_d_in;
    double u_out;
} SimPidState;

int sim_pi_validate(const SimPiParams *p);
void sim_pi_init(SimPiState *st, double u0);
double sim_pi_step(SimPiState *st, const SimPiParams *p, double ref, double fb);
double sim_pif_step(SimPiState *st,
                    const SimPiParams *p,
                    double ref,
                    double fb,
                    double u_ff);

void sim_inc_pi_init(SimIncPiState *st, double u0);
double sim_inc_pi_step(SimIncPiState *st,
                       const SimPiParams *p,
                       double ref,
                       double fb,
                       double u_ff);

int sim_pid_validate(const SimPidParams *p);
void sim_pid_init(SimPidState *st, double u0, double fb0);
double sim_pid_step(SimPidState *st, const SimPidParams *p, double ref, double fb);

#ifdef __cplusplus
}
#endif

#endif /* SIM_CONTROL_COMPENSATORS_PI_PIF_PID_H */
