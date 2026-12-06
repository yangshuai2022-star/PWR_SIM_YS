#ifndef SIM_PERIPHERALS_DSP_CIRCUIT_BRIDGE_H
#define SIM_PERIPHERALS_DSP_CIRCUIT_BRIDGE_H

#include "dsp_subsystem.h"
#include "sim_ys/sim_ys_circuit.h"
#include "sim_ys/sim_ys_wfs.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    DSP_CKT_MAX_SIG_BINDINGS = 32,
    DSP_CKT_MAX_WFS_PROBES = 32
};

typedef enum {
    DSP_PIN_MOD_A_H = 0,
    DSP_PIN_MOD_A_L = 1,
    DSP_PIN_MOD_B_H = 2,
    DSP_PIN_MOD_B_L = 3
} DspGatePinRole;

typedef enum {
    DSP_SIG_SRC_NODE_DIFF = 0,
    DSP_SIG_SRC_ELEM_CURR = 1
} DspCktSigKind;

typedef struct {
    int used;
    DspCktSigKind kind;
    int id_a;
    int id_b;
    double gain;
    double offset;
    int clamp_enable;
    double clamp_min;
    double clamp_max;
} DspCktSigBinding;

typedef enum {
    DSP_PROBE_NODE_DIFF_V = 0,
    DSP_PROBE_ELEM_I = 1,
    DSP_PROBE_MOD_PIN = 2,
    DSP_PROBE_ADC_PHYS = 3,
    DSP_PROBE_MOD_DUTY = 4
} DspCktProbeKind;

typedef struct {
    DspCktProbeKind kind;
    char id[SIM_CKT_NAME_CAP];
    char label[SIM_CKT_NAME_CAP];
    char unit[12];
    char group[16];
    int arg0;
    int arg1;
    int wfs_ch;
} DspCktProbe;

typedef struct {
    DspSubsystem *dsp;
    SimCircuit *ckt;
    DspCktSigBinding sig_map[DSP_CKT_MAX_SIG_BINDINGS];
    size_t max_sig_id_plus1;

    DspCktProbe probes[DSP_CKT_MAX_WFS_PROBES];
    size_t num_probes;
    double sample_period_s;
    int log_on_edges;

    /* Optional user sample hook alongside automatic WFS recording */
    void (*on_sample)(DspSubsystem *dsp, const SimCircuit *ckt,
                      double time_s, void *user_ctx);
    void *user_ctx;

    /* Probe values in declaration order at the WFS sample times, even without WFS. */
    void (*on_wave_sample)(double time_s, const double *values, size_t count,
                           void *user_ctx);
} DspCircuitBridge;

/* Initialize bridge linking a DspSubsystem and a SimCircuit */
void dsp_ckt_bridge_init(DspCircuitBridge *br, DspSubsystem *dsp, SimCircuit *ckt);

/* Gate helper encoding (mod_ch, DspGatePinRole) for SimCircuit MOSFET stamps */
int dsp_ckt_gate_eval(void *ctx, int encoded_gate_arg, double t_s);
int dsp_ckt_encode_gate(uint32_t mod_ch, DspGatePinRole role);

/* One-line power stage macro helpers directly bound to DspSubsystem modulators */
int dsp_ckt_add_mosfet(SimCircuit *ckt, DspSubsystem *dsp, const char *name,
                       int n_drain, int n_source, const SimCktMosfetParams *params,
                       uint32_t mod_ch, DspGatePinRole role);

int dsp_ckt_add_halfbridge(SimCircuit *ckt, DspSubsystem *dsp, const char *name,
                           int n_dc_pos, int n_sw, int n_dc_neg,
                           const SimCktMosfetParams *hs_params,
                           const SimCktMosfetParams *ls_params,
                           uint32_t mod_ch, int *hs_out, int *ls_out);

int dsp_ckt_add_ps_fullbridge(SimCircuit *ckt, DspSubsystem *dsp, const char *name,
                              int n_dc_pos, int n_sw_a, int n_sw_b, int n_dc_neg,
                              const SimCktMosfetParams *mos_params, uint32_t ps_mod_ch);

/* Bind circuit voltages / currents directly onto dsp->sig_bus[sig_id] (for ADC & COMP) */
int dsp_ckt_bind_sig_node(DspCircuitBridge *br, uint32_t sig_id,
                          int n_pos, int n_neg, double gain, double offset);

int dsp_ckt_bind_sig_elem_i(DspCircuitBridge *br, uint32_t sig_id,
                            int elem_id, double gain, double offset,
                            int clamp_enable, double clamp_min, double clamp_max);

/* One-line WFS waveform probes (SolverDiag channels & Overview/Zoom pages auto-created) */
int dsp_ckt_probe_node_v(DspCircuitBridge *br, const char *id, const char *label,
                         int n_pos, int n_neg);
int dsp_ckt_probe_elem_i(DspCircuitBridge *br, const char *id, const char *label,
                         int elem_id);
int dsp_ckt_probe_gate(DspCircuitBridge *br, const char *id, const char *label,
                       uint32_t mod_ch, DspGatePinRole role);
int dsp_ckt_probe_adc_phys(DspCircuitBridge *br, const char *id, const char *label,
                           const char *unit, uint32_t soc_id);
int dsp_ckt_probe_mod_duty(DspCircuitBridge *br, const char *id, const char *label,
                           uint32_t mod_ch);

/* Compile circuit + comparator guards and run closed-loop hybrid simulation to t_stop.
   Automatically writes .wfs archive (with decoupled Hermite Dense Output) if wfs_out != NULL. */
int dsp_ckt_sim_run(DspCircuitBridge *br, double t0, double t_stop,
                    const char *wfs_title, const char *wfs_out);

/* Assemble a v1 JSON netlist. Optional dsp_bindings configures clock_hz,
   modulators [{kind: pwm/pfm/ps, mod_ch, ...}] and ADC [{soc_id, sig_id, mod_ch, ...}]
   under the "modulators" and "adc" keys. Use Dsp*Config field names for numeric
   settings, count_mode "up" or "up_down", soca/socb trigger objects with src
   "zero", "period", "cmpc", "on_mid" or "none", and ADC trigger "soca" or "socb".
   MOSFET coss_table entries are {v_v, q_c}. Transformer and coupled_inductor
   both use p_pos/p_neg/s_pos/s_neg, signed ratio N2/N1, l_mag and r_mag.
   If assembly fails, discard the partially assembled circuit and bridge. */
int dsp_ckt_load_netlist_json(DspCircuitBridge *br, const char *json_path,
                              char *err_buf, size_t err_cap);

#ifdef __cplusplus
}
#endif

#endif
