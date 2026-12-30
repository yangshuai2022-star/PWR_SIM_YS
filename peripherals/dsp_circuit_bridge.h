#ifndef SIM_PERIPHERALS_DSP_CIRCUIT_BRIDGE_H
#define SIM_PERIPHERALS_DSP_CIRCUIT_BRIDGE_H

#include "dsp_board_frontend.h"
#include "dsp_subsystem.h"
#include "sim_ys/sim_ys_circuit.h"
#include "sim_ys/sim_ys_wfs.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    DSP_CKT_MAX_SIG_BINDINGS = 32,
    DSP_CKT_MAX_WFS_PROBES = 32,
    DSP_FLIGHT_MAX_SLOTS = 16,
    DSP_FLIGHT_DEFAULT_FW_CAP = 16384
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
    DSP_PROBE_MOD_DUTY = 4,
    DSP_PROBE_PIE_DEPTH = 5,
    DSP_PROBE_PIE_ACTIVE_VEC = 6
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

    /* Optional hook invoked at discrete event boundaries before sim_ys_ckt_invalidate */
    void (*on_gate_update)(DspSubsystem *dsp, double time_s, void *user_ctx);
} DspCircuitBridge;

/* Rolling Black-Box Flight-Recorder trigger flags */
typedef enum {
    DSP_FLIGHT_TRIG_NONE        = 0u,
    DSP_FLIGHT_TRIG_TZ_OST      = (1u << 0),
    DSP_FLIGHT_TRIG_TZ_CBC      = (1u << 1),
    DSP_FLIGHT_TRIG_COMP_TRIP   = (1u << 2),
    DSP_FLIGHT_TRIG_ISR_OVERRUN = (1u << 3),
    DSP_FLIGHT_TRIG_SHARED_RACE = (1u << 4),
    DSP_FLIGHT_TRIG_ANALOG_NODE = (1u << 5),
    DSP_FLIGHT_TRIG_ANALOG_ELEM = (1u << 6),
    DSP_FLIGHT_TRIG_SOFTWARE    = (1u << 7),
    DSP_FLIGHT_TRIG_ALL_FAULTS  = 0x9Fu
} DspFlightTriggerMask;

typedef struct {
    double snapshot_interval_s;
    size_t ring_slots;
    double pre_trigger_s;
    double post_trigger_s;
    double arm_after_s;
    uint32_t trigger_mask;

    /* Optional analog voltage / branch-current window monitor */
    int analog_id_a;
    int analog_id_b;
    double analog_min;
    double analog_max;

    /* Firmware / MCU adapter RAM state synchronization for bit-exact rewind */
    void *fw_state_ptr;
    size_t fw_state_bytes;
    void *fw_cb_user;
    size_t (*save_fw_ctx)(void *user, void *buf, size_t cap);
    int (*load_fw_ctx)(void *user, const void *buf, size_t len);

    /* Optional temp-file path prefix for rolling SYCKPT1 circuit checkpoints */
    const char *temp_prefix;

    /* If non-zero and no fault triggers by t_stop, replay the final window to WFS */
    int record_tail_on_clean;
} DspFlightRecorderConfig;

typedef struct {
    int triggered;
    uint32_t trigger_hit_mask;
    double trigger_time_s;
    double trigger_value;
    char trigger_tag[DSP_EVENT_TAG_CAP];

    double replay_start_s;
    double replay_stop_s;
    double replay_trigger_time_s;
    int replay_verified;
    int wfs_written;

    uint64_t snapshots_saved;
    uint64_t pass1_accepted_steps;
    uint64_t replay_accepted_steps;
    uint64_t pie_preemptions;
    uint64_t shared_races;
} DspFlightRecorderReport;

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

/* Zero-malloc wrapper binding DspBoardGateDriver outputs directly to MNA MOSFET gates */
typedef struct {
    DspBoardGateDriver *driver;
    int mna_h;
    int mna_l;
    int fallback_off;
} DspBoardGateBridge;

int dsp_ckt_driver_gate_eval(void *ctx, int gate_arg, double t_s);
int dsp_ckt_add_halfbridge_with_driver(SimCircuit *ckt, const char *name,
                                       int n_dc_pos, int n_sw, int n_dc_neg,
                                       const SimCktMosfetParams *hs_params,
                                       const SimCktMosfetParams *ls_params,
                                       DspBoardGateBridge *gate_br,
                                       int *hs_out, int *ls_out);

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
int dsp_ckt_probe_pie_depth(DspCircuitBridge *br, const char *id, const char *label);
int dsp_ckt_probe_pie_active_vec(DspCircuitBridge *br, const char *id, const char *label);

/* Compile circuit + comparator guards and run closed-loop hybrid simulation to t_stop.
   Automatically writes .wfs archive (with decoupled Hermite Dense Output) if wfs_out != NULL. */
int dsp_ckt_sim_run(DspCircuitBridge *br, double t0, double t_stop,
                    const char *wfs_title, const char *wfs_out);

/* Rolling Black-Box Flight-Recorder runner:
   Pass 1 runs high-speed silent MNA+DSP simulation while maintaining a rolling ring of
   atomic full-system checkpoints (MNA SYCKPT1 + DspSubsystem + PIE + EventQueue + Firmware).
   Upon fault trigger, rewinds to cover pre_trigger_s and replays [t_snap, t_trig + post_trigger_s]
   at full WFS waveform resolution. */
DspFlightRecorderConfig dsp_ckt_flight_default_config(void);
int dsp_ckt_flight_recorder_run(DspCircuitBridge *br, double t0, double t_stop,
                                const DspFlightRecorderConfig *cfg,
                                const char *wfs_title, const char *wfs_out,
                                DspFlightRecorderReport *report_out);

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

/* ---- Time-Travel Snapshots (SYTT1), Interventions & Zero-I/O RAM Forks ---- */
enum {
    DSP_TT_MAX_ELEM_OVERRIDES = 16,
    DSP_TT_MAX_TIMELINE_ENTRIES = 64
};

typedef struct {
    char elem_name[SIM_CKT_NAME_CAP];
    int param_slot;
    double value;
    SimCktMutateMode mode;
} DspTtElemOverride;

typedef struct {
    int has_exec_delay_s;
    double exec_delay_s;
    int has_deadband;
    uint32_t mod_ch;
    uint32_t red_counts;
    uint32_t fed_counts;
    int has_adc_fault;
    uint32_t adc_soc;
    double adc_offset_v;
    double adc_gain_scale;
    double adc_noise_rms_v;
    int has_adc_filter_tau_s;
    double adc_filter_tau_s;
    int has_driver_delay_s;
    double driver_delay_s;
    int has_freeze_ctrl;
    int freeze_ctrl;
    int has_pcmd_override;
    uint32_t pcmd_mod_ch;
    double pcmd_override;
    int has_fault_config;
    DspFaultConfig fault_config;
    size_t num_elem_overrides;
    DspTtElemOverride elem_overrides[DSP_TT_MAX_ELEM_OVERRIDES];
} DspTtIntervention;

typedef struct {
    double snapshot_interval_s;
    const char *snapshot_dir;
    void *fw_state_ptr;
    size_t fw_state_bytes;
    void *fw_cb_user;
    size_t (*save_fw_ctx)(void *user, void *buf, size_t cap);
    uint64_t prng_seed;
    const void *board_state_ptr;
    size_t board_state_bytes;
} DspTimelineConfig;

typedef struct {
    double time_s;
    uint64_t step_epoch;
    char bundle_path[512];
} DspTimelineEntry;

typedef struct {
    size_t count;
    DspTimelineEntry entries[DSP_TT_MAX_TIMELINE_ENTRIES];
} DspTimelineReport;

typedef struct DspRamSnapshot DspRamSnapshot;

int dsp_ckt_tt_save(const DspCircuitBridge *br, const SimEventQueue *eq,
                    uint64_t step_epoch, const void *fw_state, size_t fw_bytes,
                    const void *board_state, size_t board_bytes,
                    uint64_t prng_state, const char *bundle_path);

int dsp_ckt_tt_load(DspCircuitBridge *br, SimEventQueue **eq_io,
                    uint64_t *step_epoch_out, void *fw_state, size_t fw_bytes,
                    void *board_state, size_t board_bytes,
                    uint64_t *prng_out, SimCktMutateMode mutate_mode,
                    const char *bundle_path);

int dsp_ckt_tt_apply_intervention(DspCircuitBridge *br, const DspTtIntervention *iv);

int dsp_ckt_run_resumed_loop(DspCircuitBridge *br, SimEventQueue *eq,
                             uint64_t step_epoch, double t_start, double t_stop,
                             const char *wfs_title, const char *wfs_out);

int dsp_ckt_sim_run_with_timeline(DspCircuitBridge *br, double t0, double t_stop,
                                  const DspTimelineConfig *tl_cfg,
                                  const char *wfs_title, const char *wfs_out,
                                  DspTimelineReport *rep_out);

int dsp_ckt_sim_resume_from_tt(DspCircuitBridge *br, const char *bundle_path,
                               double t_stop, SimCktMutateMode mutate_mode,
                               void *fw_state, size_t fw_bytes,
                               void *board_state, size_t board_bytes,
                               const DspTtIntervention *iv,
                               const char *wfs_title, const char *wfs_out);

DspRamSnapshot *dsp_ckt_ram_snap_capture(const DspCircuitBridge *br,
                                         const SimEventQueue *eq,
                                         uint64_t step_epoch,
                                         const void *fw_state, size_t fw_bytes,
                                         const void *board_state, size_t board_bytes,
                                         uint64_t prng_state);

int dsp_ckt_ram_snap_restore(DspCircuitBridge *br, const DspRamSnapshot *snap,
                             SimEventQueue **eq_io, uint64_t *step_epoch_out,
                             void *fw_state, size_t fw_bytes,
                             void *board_state, size_t board_bytes,
                             uint64_t *prng_out);

void dsp_ckt_ram_snap_destroy(DspRamSnapshot *snap);

double dsp_ckt_ram_snap_time(const DspRamSnapshot *snap);

int dsp_ckt_sim_run_from_ram_snap(DspCircuitBridge *br, const DspRamSnapshot *snap,
                                  double t_stop, void *fw_state, size_t fw_bytes,
                                  void *board_state, size_t board_bytes,
                                  const DspTtIntervention *iv,
                                  const char *wfs_title, const char *wfs_out);

/* Capture an in-RAM snapshot directly at t_stop after running [t0, t_stop]. */
int dsp_ckt_sim_run_and_capture_ram(DspCircuitBridge *br, double t0, double t_stop,
                                    const void *fw_state, size_t fw_bytes,
                                    const void *board_state, size_t board_bytes,
                                    uint64_t prng_state,
                                    const char *wfs_title, const char *wfs_out,
                                    const char *save_tt_path,
                                    DspRamSnapshot **snap_out);

/* Register DspSubsystem comparator guards onto ckt before loading a SYTT1 bundle cold. */
int dsp_ckt_register_comp_guards(DspCircuitBridge *br);

#ifdef __cplusplus
}
#endif

#endif
