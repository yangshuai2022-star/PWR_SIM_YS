#include "dsp_circuit_bridge.h"
#include "pi_pif_pid.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    SimPidParams pid_p;
    SimPidState pid_st;
    double vref_target_v;
    double softstart_s;
} DemoBuckCtrl;

static void demo_buck_isr(DspSubsystem *dsp, uint32_t int_id, double t_s, void *ctx)
{
    (void)int_id;
    DemoBuckCtrl *c = (DemoBuckCtrl *)ctx;
    double ramp = (c->softstart_s > 0.0) ? fmin(1.0, t_s / c->softstart_s) : 1.0;
    double vref = c->vref_target_v * ramp;
    double vout = dsp_adc_read_phys(dsp, 0u);
    double duty = sim_pid_step(&c->pid_st, &c->pid_p, vref, vout);
    dsp_pwm_set_pcmd(dsp, 0u, duty);
}

int main(int argc, char **argv)
{
    const char *netlist_path = "configs/buck_mna_netlist.json";
    const char *wfs_out = "build/buck_mna_demo.wfs";
    double t_stop = 0.004;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--netlist") == 0 && i + 1 < argc) {
            netlist_path = argv[++i];
        } else if (strcmp(argv[i], "--wfs-out") == 0 && i + 1 < argc) {
            wfs_out = argv[++i];
        } else if (strcmp(argv[i], "--t-stop") == 0 && i + 1 < argc) {
            t_stop = atof(argv[++i]);
        }
    }

    DspSubsystem dsp;
    dsp_subsystem_init(&dsp, 200e6);

    SimCktSolverConfig ccfg = sim_ys_ckt_default_config();
    ccfg.rtol = 1e-5;
    ccfg.atol_v = 1e-5;
    ccfg.atol_i = 1e-6;
    ccfg.max_step = 2e-6;
    SimCircuit *ckt = sim_ys_ckt_create(&ccfg);
    if (ckt == NULL) return 1;

    DspCircuitBridge br;
    dsp_ckt_bridge_init(&br, &dsp, ckt);

    char err[256] = {0};
    if (!dsp_ckt_load_netlist_json(&br, netlist_path, err, sizeof(err))) {
        fprintf(stderr, "Netlist load failed: %s\n", err);
        sim_ys_ckt_destroy(ckt);
        return 1;
    }

    /* 200 kHz UP-DOWN PWM (500 counts @ 200 MHz), 60 ns RED/FED deadband, SOCA at ZERO */
    DspPwmConfig pwm = dsp_pwm_default_config();
    pwm.count_mode = DSP_COUNT_UP_DOWN;
    pwm.max_pwm_count = 500u;
    pwm.red_counts = 12u;
    pwm.fed_counts = 12u;
    pwm.min_duty = 0.0;
    pwm.max_duty = 0.85;
    pwm.init_pcmd = 0.0;
    pwm.soca.src = DSP_SOC_SRC_ZRO;
    pwm.soca.prescale = 1u;
    dsp_pwm_config(&dsp, 0u, &pwm);

    /* 12-bit ADC on Vout (60 V span) + 1.5 us ISR execution delay */
    DspAdcSocConfig soc0 = dsp_adc_soc_default_config();
    soc0.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    soc0.trig_id = 0u;
    soc0.sig_id = 0u;
    soc0.phys_span = 60.0;
    soc0.input_is_phys = 1;
    soc0.conv_delay_s = 300e-9;
    dsp_adc_config_soc(&dsp, 0u, &soc0);

    DemoBuckCtrl ctrl;
    memset(&ctrl, 0, sizeof(ctrl));
    ctrl.pid_p.kp = 0.045;
    ctrl.pid_p.ki = 180.0;
    ctrl.pid_p.kd = 1.6e-6;
    ctrl.pid_p.n_filter_rad_s = 6.283185e5;
    ctrl.pid_p.kb_aw = 1.0;
    ctrl.pid_p.u_min = 0.0;
    ctrl.pid_p.u_max = 0.85;
    ctrl.pid_p.ts_s = 5e-6;
    ctrl.pid_p.int_method = SIM_INT_TUSTIN;
    ctrl.pid_p.derivative_on_meas = 1;
    sim_pid_init(&ctrl.pid_st, 0.0, 0.0);
    ctrl.vref_target_v = 12.0;
    ctrl.softstart_s = 1.0e-3;
    dsp_adc_bind_int(&dsp, 0u, 0u, 1.5e-6, demo_buck_isr, &ctrl);

    /* Hardware 35 A analog OCP comparator (sig_id 1: 0.0825 V/A -> 40 A FS) -> OST off */
    DspCompConfig cmp_ocp = dsp_comp_default_config();
    cmp_ocp.pos_sig_id = 1u;
    cmp_ocp.neg_src = DSP_COMP_NEG_FIXED;
    cmp_ocp.fixed_v = 35.0 * 0.0825;
    cmp_ocp.v_hyst_v = 0.02;
    cmp_ocp.prop_delay_s = 35e-9;
    dsp_comp_config(&dsp, 0u, &cmp_ocp);
    DspXbarRule r_ocp = {.comp_id = 0u, .mod_id = 0u,
                         .polarity = DSP_XBAR_EDGE_RISING, .action = DSP_ACT_POST_DB_OST_OFF};
    dsp_xbar_bind(&dsp, &r_ocp);

    if (!dsp_ckt_sim_run(&br, 0.0, t_stop, "48V->12V MNA Declarative Sync Buck", wfs_out)) {
        fprintf(stderr, "MNA simulation failed\n");
        sim_ys_ckt_destroy(ckt);
        return 1;
    }

    int n_vout = sim_ys_ckt_find_node(ckt, "vout");
    int e_lf = sim_ys_ckt_find_elem(ckt, "Lf");
    double vout_end = sim_ys_ckt_node_v(ckt, n_vout);
    double il_end = sim_ys_ckt_elem_i(ckt, e_lf);
    SimStats st;
    sim_ys_ckt_stats(ckt, &st);

    printf("Buck MNA Demo PASS: Vout=%.4f V, iL=%.3f A, vars=%zu, steps=%llu "
           "(jac=%llu, lu=%llu), ost=%u, wfs=%s\n",
           vout_end, il_end, sim_ys_ckt_num_vars(ckt),
           (unsigned long long)st.accepted_steps,
           (unsigned long long)st.jac_evals,
           (unsigned long long)st.lu_factors,
           (dsp_tz_get_flags(&dsp, 0u) & DSP_TZ_OST) ? 1u : 0u,
           wfs_out);

    sim_ys_ckt_destroy(ckt);
    return (fabs(vout_end - 12.0) < 0.15 && !(dsp_tz_get_flags(&dsp, 0u) & DSP_TZ_OST)) ? 0 : 1;
}
