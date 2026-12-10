#include "f28004x_buck_isr.h"
#include "mosfet_switch.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum {
    SIG_VOUT, SIG_IL_PIN, SIG_COUNT,
    PWM_CHANNEL = 0, VOUT_SOC = 2, IL_SOC = 5, TBPRD = 500,
    DEAD_COUNTS = 5, INITIAL_CMPA = 490,
    TRACE_SIZE = 8001
};

static const double clock_hz = 100e6;
static const double load_step_s = 5e-3;
static const double sample_period_s = 1e-6;
static const double isr_delay_s = 2e-6;

typedef enum { NATIVE, DRIVERLIB, SHADOW } Route;
typedef enum { REGULATION, SOFTWARE_TRIP, COMPARATOR_TRIP, COMPARATOR_UNROUTED } Scenario;

typedef struct {
    DspSubsystem *dsp;
    SimMosfetParams mosfet;
} BuckPlant;

typedef struct {
    double vout;
    double il;
} Sample;

typedef struct {
    BuckControl control;
    uint16_t compare;
} NativeControl;

typedef struct {
    Sample sample[TRACE_SIZE];
    size_t length;
    unsigned shoot_through;
    unsigned drive_under_ost;
    unsigned high_turn_ons;
    unsigned low_turn_ons;
    int high;
    int low;
    int valid_grid;
    double high_off_s;
    double low_off_s;
    double red_s;
    double fed_s;
    unsigned long long overruns;
} Trace;

#define CHECK(condition) do { \
    if (!(condition)) { \
        fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #condition); \
        return 0; \
    } \
} while (0)

static double load_ohms(double time)
{
    return time >= load_step_s ? 2.0 : 4.0;
}

static double capacitor_current(double time, const double *x)
{
    double load = load_ohms(time);
    return (x[1] - x[2] / load) / (1.0 + 0.025 / load);
}

static int plant_rhs(void *user, double time, const double *x, double *f, double *jac)
{
    const BuckPlant *plant = user;
    const SimMosfetParams *mos = &plant->mosfet;
    const double c_sw = 2.0 * mos->coss_f;
    const double inductance = 22e-6;
    const double capacitance = 220e-6;
    const double v_high = 48.0 - x[0];
    const double v_low = x[0];
    const double g_high = sim_mosfet_channel_g(mos, dsp_mod_get_h(plant->dsp, PWM_CHANNEL));
    const double g_low = sim_mosfet_channel_g(mos, dsp_mod_get_l(plant->dsp, PWM_CHANNEL));
    const double ic = capacitor_current(time, x);

    if (f != NULL) {
        f[0] = (g_high * v_high - sim_mosfet_body_current(mos, v_high) -
                g_low * v_low + sim_mosfet_body_current(mos, v_low) - x[1]) / c_sw;
        f[1] = (v_low - 0.02 * x[1] - (x[2] + 0.025 * ic)) / inductance;
        f[2] = ic / capacitance;
    }
    if (jac != NULL) {
        double load = load_ohms(time);
        double alpha = 1.0 / (1.0 + 0.025 / load);
        double g_body = sim_mosfet_body_conductance(mos, v_high) +
                        sim_mosfet_body_conductance(mos, v_low);
        jac[0] = -(g_high + g_low + g_body) / c_sw;
        jac[1] = -1.0 / c_sw;
        jac[2] = 0.0;
        jac[3] = 1.0 / inductance;
        jac[4] = -(0.02 + alpha * 0.025) / inductance;
        jac[5] = -alpha / inductance;
        jac[6] = 0.0;
        jac[7] = alpha / capacitance;
        jac[8] = -alpha / (load * capacitance);
    }
    return 1;
}

static int plant_guards(void *user, double time, const double *x, double *g)
{
    const BuckPlant *plant = user;
    g[0] = sim_mosfet_body_guard(&plant->mosfet, 48.0 - x[0]);
    g[1] = sim_mosfet_body_guard(&plant->mosfet, x[0]);
    g[2] = time - load_step_s;
    return 1;
}

static uint64_t plant_mode(void *user, double time, const double *x)
{
    double guard[3];
    plant_guards(user, time, x, guard);
    return (guard[0] > 0.0 ? UINT64_C(1) : 0u) |
           (guard[1] > 0.0 ? UINT64_C(2) : 0u) |
           (guard[2] >= 0.0 ? UINT64_C(4) : 0u);
}

static int plant_signals(void *user, double time, const double *x, double *sig, size_t capacity)
{
    (void)user;
    if (capacity < SIG_COUNT) {
        return 0;
    }
    sig[SIG_VOUT] = x[2] + 0.025 * capacitor_current(time, x);
    sig[SIG_IL_PIN] = x[1] * (3.3 / BUCK_IL_SPAN_A);
    return 1;
}

static void log_sample(const DspSubsystem *dsp, double time, const double *x,
                       const double *sig, void *user)
{
    Trace *trace = user;
    int high = dsp_mod_get_h(dsp, PWM_CHANNEL);
    int low = dsp_mod_get_l(dsp, PWM_CHANNEL);
    if (high && low) {
        ++trace->shoot_through;
    }
    if ((high || low) && (dsp_tz_get_flags(dsp, PWM_CHANNEL) & DSP_TZ_OST) != 0u) {
        ++trace->drive_under_ost;
    }
    if (trace->high && !high) {
        trace->high_off_s = time;
    }
    if (trace->low && !low) {
        trace->low_off_s = time;
    }
    if (!trace->high && high) {
        ++trace->high_turn_ons;
        if (trace->low_off_s >= 0.0) {
            trace->red_s = fmin(trace->red_s, time - trace->low_off_s);
        }
    }
    if (!trace->low && low) {
        ++trace->low_turn_ons;
        if (trace->high_off_s >= 0.0) {
            trace->fed_s = fmin(trace->fed_s, time - trace->high_off_s);
        }
    }
    trace->high = high;
    trace->low = low;

    size_t index = (size_t)(time / sample_period_s + 0.5);
    if (index < TRACE_SIZE && fabs(time - (double)index * sample_period_s) < 1e-12) {
        if (index != trace->length) {
            trace->valid_grid = 0;
            return;
        }
        trace->sample[index].vout = sig[SIG_VOUT];
        trace->sample[index].il = x[1];
        ++trace->length;
    }
}

static DspAdcSocConfig soc_config(int signal)
{
    DspAdcSocConfig soc = dsp_adc_soc_default_config();
    soc.sig_id = (uint32_t)signal;
    soc.phys_span = signal == SIG_VOUT ? BUCK_VOUT_SPAN_V : BUCK_IL_SPAN_A;
    soc.input_is_phys = signal == SIG_VOUT;
    soc.conv_delay_s = signal == SIG_VOUT ? 250e-9 : 300e-9;
    return soc;
}

static void native_isr(DspSubsystem *dsp, uint32_t interrupt, double time, void *user)
{
    NativeControl *native = user;
    BuckControl *control = &native->control;
    (void)interrupt;
    (void)time;
    if (buck_current_trip(control, dsp_adc_read_raw(dsp, IL_SOC))) {
        dsp_tz_force_ost(dsp, PWM_CHANNEL);
    } else {
        uint16_t compare = buck_control_compare(control, dsp_adc_read_raw(dsp, VOUT_SOC), TBPRD);
        /* A repeated compare value leaves the shadow unchanged on all three paths. */
        if (native->compare != compare) {
            native->compare = compare;
            dsp_pwm_set_pcmd(dsp, PWM_CHANNEL, 1.0 - (double)compare / TBPRD);
        }
    }
}

static int configure_native(DspSubsystem *dsp, NativeControl *native, uint16_t trip_code)
{
    buck_control_init(&native->control, trip_code);
    native->compare = INITIAL_CMPA;
    DspPwmConfig pwm = dsp_pwm_default_config();
    pwm.max_pwm_count = TBPRD;
    pwm.min_duty = 0.0;
    pwm.max_duty = 1.0;
    pwm.red_counts = DEAD_COUNTS;
    pwm.fed_counts = DEAD_COUNTS;
    pwm.init_pcmd = 1.0 - (double)INITIAL_CMPA / TBPRD;
    pwm.soca.src = DSP_SOC_SRC_ZRO;

    DspAdcSocConfig vout = soc_config(SIG_VOUT);
    DspAdcSocConfig il = soc_config(SIG_IL_PIN);
    vout.acq_time_s = 12.0 / clock_hz;
    il.acq_time_s = vout.acq_time_s;
    return dsp_pwm_config(dsp, PWM_CHANNEL, &pwm) &&
           dsp_adc_config_soc(dsp, VOUT_SOC, &vout) &&
           dsp_adc_config_soc(dsp, IL_SOC, &il) &&
           dsp_adc_bind_int(dsp, 0u, IL_SOC, isr_delay_s, native_isr, native);
}

static void configure_pwm_adc(void)
{
    EPWM_setTimeBasePeriod(EPWM1_BASE, TBPRD);
    EPWM_setTimeBaseCounterMode(EPWM1_BASE, EPWM_COUNTER_MODE_UP_DOWN);
    EPWM_setCounterCompareShadowLoadMode(EPWM1_BASE, EPWM_COUNTER_COMPARE_A, EPWM_COMP_LOAD_ON_CNTR_ZERO);
    EPWM_setDeadBandDelayMode(EPWM1_BASE, EPWM_DB_RED, true);
    EPWM_setDeadBandDelayMode(EPWM1_BASE, EPWM_DB_FED, true);
    EPWM_setADCTriggerSource(EPWM1_BASE, EPWM_SOC_A, EPWM_SOC_TBCTR_ZERO);
    EPWM_setADCTriggerEventPrescale(EPWM1_BASE, EPWM_SOC_A, 1u);
    EPWM_enableADCTrigger(EPWM1_BASE, EPWM_SOC_A);
    EPWM_setTripZoneAction(EPWM1_BASE, EPWM_TZ_ACTION_EVENT_TZA, EPWM_TZ_ACTION_LOW);
    EPWM_setTripZoneAction(EPWM1_BASE, EPWM_TZ_ACTION_EVENT_TZB, EPWM_TZ_ACTION_LOW);
    ADC_setupSOC(ADCA_BASE, ADC_SOC_NUMBER0, ADC_TRIGGER_EPWM1_SOCA, ADC_CH_ADCIN3, 12u);
    ADC_setupSOC(ADCC_BASE, ADC_SOC_NUMBER1, ADC_TRIGGER_EPWM1_SOCA, ADC_CH_ADCIN2, 12u);
    ADC_setInterruptSource(ADCC_BASE, ADC_INT_NUMBER1, ADC_SOC_NUMBER1);
    ADC_enableInterrupt(ADCC_BASE, ADC_INT_NUMBER1);
}

static void configure_cmp_trip(SimF28004xContext *ctx, bool route_enabled)
{
    ctx->map.comp_input[0][0].pos_sig_id = SIG_IL_PIN;
    CMPSS_enableModule(CMPSS1_BASE);
    CMPSS_configHighComparator(CMPSS1_BASE, CMPSS_INSRC_DAC);
    CMPSS_configDAC(CMPSS1_BASE, CMPSS_DACVAL_SYSCLK | CMPSS_DACREF_VDDA | CMPSS_DACSRC_SHDW);
    CMPSS_setDACValueHigh(CMPSS1_BASE, 410u);
    XBAR_setEPWMMuxConfig(XBAR_TRIP4, XBAR_EPWM_MUX00_CMPSS1_CTRIPH);
    EPWM_selectDigitalCompareTripInput(EPWM1_BASE, EPWM_DC_TRIP_TRIPIN4, EPWM_DC_TYPE_DCAH);
    EPWM_setTripZoneDigitalCompareEventCondition(EPWM1_BASE, EPWM_TZ_DC_OUTPUT_A1, EPWM_TZ_EVENT_DCXH_HIGH);
    if (route_enabled) {
        XBAR_enableEPWMMux(XBAR_TRIP4, XBAR_MUX00);
        EPWM_enableTripZoneSignals(EPWM1_BASE, EPWM_TZ_SIGNAL_DCAEVT1);
    }
}

static int configure_adapter(SimF28004xContext *ctx, DspSubsystem *dsp, Route route,
                             Scenario scenario, BuckShadowControl *control)
{
    sim_f28004x_init(ctx, dsp);
    ctx->map.fixed_period[0] = 1u;
    ctx->map.soc[SIM_F28004X_ADC_A][0] = VOUT_SOC;
    ctx->map.soc[SIM_F28004X_ADC_C][1] = IL_SOC;
    ctx->map.adc_pin[SIM_F28004X_ADC_A][3] = soc_config(SIG_VOUT);
    ctx->map.adc_pin[SIM_F28004X_ADC_C][2] = soc_config(SIG_IL_PIN);

    SimF28004xContext *previous = sim_f28004x_bind(ctx);
    configure_pwm_adc();
    if (scenario == COMPARATOR_TRIP || scenario == COMPARATOR_UNROUTED) {
        configure_cmp_trip(ctx, scenario == COMPARATOR_TRIP);
    }
    if (route == SHADOW) {
        sim_f28004x_init_regs(&control->regs, ctx);
        SimF28004xEPwmRegs *pwm = &control->regs.epwm[0];
        pwm->CMPA.bit.CMPA = INITIAL_CMPA;
        pwm->AQCTLA.bit.CAU = EPWM_AQ_OUTPUT_HIGH;
        pwm->AQCTLA.bit.CAD = EPWM_AQ_OUTPUT_LOW;
        pwm->DBRED.bit.DBRED = DEAD_COUNTS;
        pwm->DBFED.bit.DBFED = DEAD_COUNTS;
        sim_f28004x_push_regs_to_dsp(&control->regs);
    } else {
        EPWM_setActionQualifierAction(EPWM1_BASE, EPWM_AQ_OUTPUT_A, EPWM_AQ_OUTPUT_HIGH,
                                       EPWM_AQ_OUTPUT_ON_TIMEBASE_UP_CMPA);
        EPWM_setActionQualifierAction(EPWM1_BASE, EPWM_AQ_OUTPUT_A, EPWM_AQ_OUTPUT_LOW,
                                       EPWM_AQ_OUTPUT_ON_TIMEBASE_DOWN_CMPA);
        EPWM_setCounterCompareValue(EPWM1_BASE, EPWM_COUNTER_COMPARE_A, INITIAL_CMPA);
        EPWM_setRisingEdgeDelayCount(EPWM1_BASE, DEAD_COUNTS);
        EPWM_setFallingEdgeDelayCount(EPWM1_BASE, DEAD_COUNTS);
    }
    sim_f28004x_bind(previous);

    if (!sim_f28004x_bind_adc_isr(ctx, ADCC_BASE, ADC_INT_NUMBER1, isr_delay_s,
                                  route == SHADOW ? buck_shadow_callback : buck_driverlib_callback,
                                  route == SHADOW ? (void *)control : (void *)&control->control) ||
        !sim_f28004x_apply_config(ctx)) {
        fprintf(stderr, "Adapter setup: %s\n", ctx->error != NULL ? ctx->error : "unknown error");
        return 0;
    }
    return 1;
}

static int run_buck(Route route, Scenario scenario, Trace *trace)
{
    static DspSubsystem dsp;
    SimF28004xContext adapter;
    BuckShadowControl control;
    NativeControl native;
    const double x0[3] = {0.0, 0.0, 0.0};
    const uint16_t trip_code = scenario == SOFTWARE_TRIP ? 205u : BUCK_NORMAL_TRIP_CODE;

    dsp_subsystem_init(&dsp, clock_hz);
    if (route == NATIVE) {
        CHECK(configure_native(&dsp, &native, trip_code));
    } else {
        buck_control_init(&control.control, trip_code);
        CHECK(configure_adapter(&adapter, &dsp, route, scenario, &control));
    }

    BuckPlant buck = {&dsp, sim_mosfet_default()};
    buck.mosfet.coss_f = 500e-12;
    buck.mosfet.g_on_s = 50.0;

    const DspPlantInterface plant = {3u, 3u, SIG_COUNT, x0, 0.0, &buck,
                                      plant_rhs, plant_guards, plant_mode, plant_signals};
    SimSolverConfig solver = sim_ys_solver_default_config();
    solver.rtol = 1e-5;
    solver.atol[0] = 1e-4;
    solver.atol_default = 1e-6;
    solver.max_step = 2e-6;

    memset(trace, 0, sizeof(*trace));
    trace->valid_grid = 1;
    trace->high_off_s = -1.0;
    trace->low_off_s = -1.0;
    trace->red_s = INFINITY;
    trace->fed_s = INFINITY;
    const DspSimLogHooks log = {sample_period_s, 1, trace, log_sample, NULL};
    const double duration = scenario == REGULATION ? (TRACE_SIZE - 1) * sample_period_s : 2e-3;
    CHECK(dsp_sim_run(&dsp, &plant, &solver, duration, &log));
    if (route != NATIVE && adapter.error != NULL) {
        fprintf(stderr, "Adapter runtime: %s\n", adapter.error);
        return 0;
    }
    trace->overruns = (unsigned long long)dsp_adc_get_int_overruns(
        &dsp, route == NATIVE ? 0u : SIM_F28004X_ADC_INT_COUNT);
    CHECK(trace->overruns == 0u && trace->shoot_through == 0u && trace->drive_under_ost == 0u);
    CHECK(trace->valid_grid && trace->high_turn_ons > 0u && trace->low_turn_ons > 0u);

    if (scenario == REGULATION) {
        CHECK((dsp_tz_get_flags(&dsp, PWM_CHANNEL) & DSP_TZ_OST) == 0u);
        CHECK(dsp_mod_get_completed_cycle(&dsp, PWM_CHANNEL).period_counts == 2u * TBPRD);
        CHECK(trace->length == TRACE_SIZE);
        CHECK(fabs(trace->red_s - 50e-9) < 1e-11 && fabs(trace->fed_s - 50e-9) < 1e-11);
    } else if (scenario == COMPARATOR_UNROUTED) {
        CHECK((dsp_tz_get_flags(&dsp, PWM_CHANNEL) & DSP_TZ_OST) == 0u);
        CHECK(dsp_get_event_trace(&dsp)->stats.comp_trips > 0u);
        CHECK(dsp_get_event_trace(&dsp)->stats.ost_trips == 0u);
    } else {
        CHECK((dsp_tz_get_flags(&dsp, PWM_CHANNEL) & DSP_TZ_OST) != 0u);
        CHECK(dsp.event_trace.stats.ost_trips == 1u);
        CHECK(dsp.event_trace.stats.comp_trips == (scenario == COMPARATOR_TRIP ? 1u : 0u));
        CHECK(!trace->high && !trace->low);
        if (route == SHADOW) {
            CHECK(control.regs.epwm[0].TZFRC.all == 0u && control.regs.epwm[0].TZFLG.bit.OST == 1u);
        }
    }
    return 1;
}

static int check_regulation(const Trace *trace, double *before_v, double *after_v)
{
    double before_i = 0.0;
    double after_i = 0.0;
    *before_v = 0.0;
    *after_v = 0.0;
    for (size_t i = 0; i < 500u; ++i) {
        *before_v += trace->sample[4500u + i].vout / 500.0;
        *after_v += trace->sample[7500u + i].vout / 500.0;
        before_i += trace->sample[4500u + i].il / 500.0;
        after_i += trace->sample[7500u + i].il / 500.0;
    }
    CHECK(fabs(*before_v - 12.0) < 0.2 && fabs(*after_v - 12.0) < 0.2);
    CHECK(after_i - before_i > 2.5);
    return 1;
}

static int compare_trace(const char *name, const Trace *baseline, const Trace *adapter, Sample *maximum)
{
    CHECK(baseline->length == adapter->length);
    memset(maximum, 0, sizeof(*maximum));
    for (size_t i = 0; i < baseline->length; ++i) {
        const double dv = fabs(baseline->sample[i].vout - adapter->sample[i].vout);
        const double di = fabs(baseline->sample[i].il - adapter->sample[i].il);
        CHECK(isfinite(dv) && isfinite(di));
        maximum->vout = fmax(maximum->vout, dv);
        maximum->il = fmax(maximum->il, di);
    }
    if (maximum->vout >= 1e-4 || maximum->il >= 1e-4) {
        fprintf(stderr, "%s parity error: max |delta Vout|=%.9g V, max |delta IL|=%.9g A\n",
                name, maximum->vout, maximum->il);
    }
    CHECK(maximum->vout < 1e-4 && maximum->il < 1e-4);
    return 1;
}

typedef struct {
    SimF28004xRegBridge regs;
    unsigned calls;
    int passed;
} ShadowProbe;

static int check_shadow_event(ShadowProbe *probe)
{
    const DspSubsystem *dsp = probe->regs.ctx->dsp;
    SimF28004xEPwmRegs *pwm = &probe->regs.epwm[3];
    SimF28004xCmpssRegs *cmp = &probe->regs.cmpss[3];
    CHECK(ADC_getInterruptStatus(ADCC_BASE, ADC_INT_NUMBER4));
    CHECK(probe->regs.adc_result[SIM_F28004X_ADC_C].ADCRESULT[15] == 1024u);
    switch (probe->calls) {
    case 1:
        CHECK(dsp_mod_get_active_period_counts(dsp, 6u) == TBPRD);
        CHECK(dsp_mod_get_active_duty(dsp, 6u) == 0.25);
        pwm->TBPRD = 600u;
        pwm->CMPB.bit.CMPB = 300u;
        pwm->DBRED.bit.DBRED = 7u;
        pwm->DBFED.bit.DBFED = 8u;
        cmp->DACHVALS.bit.DACVAL = 1024u;
        cmp->DACLVALS.bit.DACVAL = 2048u;
        cmp->RAMPMAXREFS = 0xA000u;
        cmp->RAMPDECVALS = 2u;
        break;
    case 2: {
        CHECK(dsp_mod_get_active_period_counts(dsp, 6u) == 600u);
        CHECK(dsp_mod_get_active_duty(dsp, 6u) == 0.5);
        CHECK(dsp->mods[6].leg_a.red_counts == 7u && dsp->mods[6].leg_a.fed_counts == 8u);
        CHECK(fabs(dsp_dac_get_active_v(dsp, 6u) - 2.0625) < 1e-12);
        CHECK(fabs(dsp_dac_get_active_v(dsp, 7u) - 1.65) < 1e-12);
        double expected = 2.0625 - (2.0 * 3.3 / 65536.0 * clock_hz) * (dsp->now_s - 10e-6);
        CHECK(fabs(dsp_dac_get_effective_v(dsp, 6u, dsp->now_s) - expected) < 1e-12);
        pwm->TZFRC.bit.OST = 1u;
        break;
    }
    case 3:
        CHECK(pwm->TZFRC.all == 0u && pwm->TZFLG.bit.OST == 1u);
        CHECK(!dsp_mod_get_h(dsp, 6u) && !dsp_mod_get_l(dsp, 6u));
        pwm->TZCLR.bit.OST = 1u;
        break;
    case 4:
        CHECK(pwm->TZCLR.all == 0u && pwm->TZFLG.bit.OST == 0u);
        break;
    }
    return 1;
}

static void shadow_probe_isr(void *user)
{
    ShadowProbe *probe = user;
    ++probe->calls;
    sim_f28004x_pull_adc_regs(&probe->regs);
    if (probe->passed && !check_shadow_event(probe)) {
        probe->passed = 0;
    }
    sim_f28004x_push_regs_to_dsp(&probe->regs);
    ADC_clearInterruptStatus(ADCC_BASE, ADC_INT_NUMBER4);
}

static int constant_rhs(void *user, double time, const double *x, double *f, double *jac)
{
    (void)user;
    (void)time;
    (void)x;
    if (f != NULL) {
        f[0] = 0.0;
    }
    if (jac != NULL) {
        jac[0] = 0.0;
    }
    return 1;
}

static int constant_pin(void *user, double time, const double *x, double *sig, size_t capacity)
{
    (void)user;
    (void)time;
    (void)capacity;
    sig[0] = x[0];
    return 1;
}

static int check_shadow_registers(void)
{
    static DspSubsystem dsp;
    SimF28004xContext ctx;
    ShadowProbe probe;
    const double x0[] = {3.3 / 4.0};
    const DspPlantInterface plant = {1u, 0u, 1u, x0, 0.0, NULL, constant_rhs, NULL, NULL, constant_pin};
    dsp_subsystem_init(&dsp, clock_hz);
    sim_f28004x_init(&ctx, &dsp);
    ctx.map.pwm[3] = 6u;
    ctx.map.soc[SIM_F28004X_ADC_C][15] = 15u;
    ctx.map.adc_pin[SIM_F28004X_ADC_C][15].sig_id = 0u;
    probe.calls = 0u;
    probe.passed = 1;

    SimF28004xContext *previous = sim_f28004x_bind(&ctx);
    EPWM_setDeadBandDelayMode(EPWM4_BASE, EPWM_DB_RED, true);
    EPWM_setDeadBandDelayMode(EPWM4_BASE, EPWM_DB_FED, true);
    EPWM_setADCTriggerSource(EPWM4_BASE, EPWM_SOC_B, EPWM_SOC_TBCTR_ZERO);
    EPWM_enableADCTrigger(EPWM4_BASE, EPWM_SOC_B);
    ADC_setupSOC(ADCC_BASE, ADC_SOC_NUMBER15, ADC_TRIGGER_EPWM4_SOCB, ADC_CH_ADCIN15, 12u);
    ADC_setInterruptSource(ADCC_BASE, ADC_INT_NUMBER4, ADC_SOC_NUMBER15);
    ADC_enableInterrupt(ADCC_BASE, ADC_INT_NUMBER4);
    CMPSS_enableModule(CMPSS4_BASE);
    CMPSS_configDAC(CMPSS4_BASE, CMPSS_DACSRC_RAMP);
    CMPSS_configRamp(CMPSS4_BASE, 0x8000u, 0u, 0u, CMPSS_PWMSYNC4, true);
    sim_f28004x_init_regs(&probe.regs, &ctx);
    probe.regs.epwm[3].TBPRD = TBPRD;
    probe.regs.epwm[3].CMPB.bit.CMPB = 375u;
    probe.regs.epwm[3].AQCTLA.bit.CBU = EPWM_AQ_OUTPUT_HIGH;
    probe.regs.epwm[3].AQCTLA.bit.CBD = EPWM_AQ_OUTPUT_LOW;
    probe.regs.epwm[3].DBRED.bit.DBRED = DEAD_COUNTS;
    probe.regs.epwm[3].DBFED.bit.DBFED = DEAD_COUNTS;
    sim_f28004x_push_regs_to_dsp(&probe.regs);
    sim_f28004x_bind(previous);

    CHECK(sim_f28004x_bind_adc_isr(&ctx, ADCC_BASE, ADC_INT_NUMBER4, isr_delay_s,
                                   shadow_probe_isr, &probe));
    if (!sim_f28004x_apply_config(&ctx) || !dsp_sim_run(&dsp, &plant, NULL, 36e-6, NULL) ||
        ctx.error != NULL) {
        fprintf(stderr, "Shadow register probe: %s\n", ctx.error != NULL ? ctx.error : "simulation failed");
        return 0;
    }
    CHECK(probe.passed && probe.calls == 4u);
    CHECK(dsp_get_event_trace(&dsp)->stats.ost_trips == 1u);
    return 1;
}

int main(void)
{
    static Trace baseline;
    static Trace driverlib;
    static Trace shadow;
    static Trace fault;
    Sample driverlib_max;
    Sample shadow_max;
    double before_v;
    double after_v;
    if (!run_buck(NATIVE, REGULATION, &baseline) ||
        !run_buck(DRIVERLIB, REGULATION, &driverlib) ||
        !run_buck(SHADOW, REGULATION, &shadow) ||
        !check_regulation(&baseline, &before_v, &after_v) ||
        !compare_trace("DriverLib", &baseline, &driverlib, &driverlib_max) ||
        !compare_trace("Shadow", &baseline, &shadow, &shadow_max) ||
        !run_buck(DRIVERLIB, SOFTWARE_TRIP, &fault) ||
        !run_buck(SHADOW, SOFTWARE_TRIP, &fault) ||
        !run_buck(DRIVERLIB, COMPARATOR_TRIP, &fault) ||
        !run_buck(DRIVERLIB, COMPARATOR_UNROUTED, &fault) ||
        !check_shadow_registers()) {
        return EXIT_FAILURE;
    }

    printf("{\"samples\":%zu,\"native_shoot_through\":%u,\"driverlib_shoot_through\":%u,"
           "\"shadow_shoot_through\":%u,\"driverlib_max_delta_vout_v\":%.17g,"
           "\"driverlib_max_delta_il_a\":%.17g,\"shadow_max_delta_vout_v\":%.17g,"
           "\"shadow_max_delta_il_a\":%.17g,\"before_load_step_v\":%.9g,"
           "\"after_load_step_v\":%.9g,\"red_ns\":%.9g,\"fed_ns\":%.9g,"
           "\"adc_isr_overruns\":%llu,\"software_ost\":true,\"cmpss_xbar_ost\":true,"
           "\"cmpss_unrouted_ost_absent\":true,\"gate_drive_under_ost\":0,"
           "\"shadow_register_updates\":true}\n",
           baseline.length, baseline.shoot_through, driverlib.shoot_through, shadow.shoot_through,
           driverlib_max.vout, driverlib_max.il, shadow_max.vout, shadow_max.il,
           before_v, after_v, baseline.red_s * 1e9, baseline.fed_s * 1e9,
           baseline.overruns + driverlib.overruns + shadow.overruns);
    return EXIT_SUCCESS;
}
