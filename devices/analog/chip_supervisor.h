#ifndef SIM_DEVICES_ANALOG_CHIP_SUPERVISOR_H
#define SIM_DEVICES_ANALOG_CHIP_SUPERVISOR_H

#ifdef __cplusplus
extern "C" {
#endif

typedef enum { SIM_CHIP_FAULT_IGNORE = 0, SIM_CHIP_FAULT_LATCH, SIM_CHIP_FAULT_HICCUP } SimChipFaultMode;
typedef enum { SIM_CHIP_SUPERVISOR_UVLO = 0, SIM_CHIP_SUPERVISOR_RELEASE_WAIT,
    SIM_CHIP_SUPERVISOR_SOFT_START, SIM_CHIP_SUPERVISOR_RUN,
    SIM_CHIP_SUPERVISOR_LATCHED, SIM_CHIP_SUPERVISOR_HICCUP } SimChipSupervisorMode;
typedef enum { SIM_CHIP_FAULT_NONE = 0, SIM_CHIP_FAULT_OVP, SIM_CHIP_FAULT_OCP } SimChipFaultCause;

typedef struct {
    double uvlo_on_v, uvlo_off_v, uvlo_release_s;
    double ovp_threshold_v, ovp_qualify_s;
    SimChipFaultMode ovp_mode;
    double ocp_threshold_a, ocp_qualify_s, ocp_leb_s;
    SimChipFaultMode ocp_mode;
    double hiccup_off_s, soft_start_s;
} SimChipSupervisorParams;

typedef struct { double vcc_v, ovp_v, ocp_a; } SimChipSupervisorInputs;

typedef struct {
    SimChipSupervisorParams params;
    SimChipSupervisorMode mode;
    SimChipFaultCause fault;
    double time_s, mode_deadline_s, ovp_deadline_s, ocp_deadline_s;
    double ocp_blank_until_s, soft_start_begin_s;
} SimChipSupervisor;

enum { SIM_CHIP_SUPERVISOR_PWM_LEADING_EDGE = 1u, SIM_CHIP_SUPERVISOR_RESET = 2u };
enum { SIM_CHIP_SUPERVISOR_MODE_CHANGED = 1u, SIM_CHIP_SUPERVISOR_FAULT_CHANGED = 2u,
       SIM_CHIP_SUPERVISOR_TIMER_CHANGED = 4u };

SimChipSupervisorParams sim_chip_supervisor_default(void);
int sim_chip_supervisor_validate(const SimChipSupervisorParams *p);
int sim_chip_supervisor_init(SimChipSupervisor *s, const SimChipSupervisorParams *p,
                             double start_s, SimChipSupervisorInputs in);
/* Commit accepted input changes and timer events. Every finite next_event must
   be committed before a later time. Error returns -1 without changing state. */
int sim_chip_supervisor_event(SimChipSupervisor *s, double time_s,
                              SimChipSupervisorInputs in, unsigned event_flags);
double sim_chip_supervisor_next_event(const SimChipSupervisor *s);
double sim_chip_supervisor_soft_start_fraction(const SimChipSupervisor *s, double time_s);
int sim_chip_supervisor_gate_enabled(const SimChipSupervisor *s);
/* Trial-safe guards. Positive requests the next state change. */
double sim_chip_supervisor_uvlo_guard(const SimChipSupervisor *s, double vcc_v);
double sim_chip_supervisor_ovp_guard(const SimChipSupervisor *s, double ovp_v);
double sim_chip_supervisor_ocp_guard(const SimChipSupervisor *s, double ocp_a);

#ifdef __cplusplus
}
#endif
#endif
