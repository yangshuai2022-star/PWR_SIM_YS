#include "driverlib_shim.h"

#include <string.h>

const uint32_t sim_f28004x_pwm_bases[] = {EPWM1_BASE, EPWM2_BASE, EPWM3_BASE, EPWM4_BASE};
const uint32_t sim_f28004x_adc_result_bases[] = {ADCARESULT_BASE, ADCCRESULT_BASE, ADCBRESULT_BASE};
const uint32_t sim_f28004x_cmpss_bases[] = {CMPSS1_BASE, CMPSS2_BASE, CMPSS3_BASE, CMPSS4_BASE};
const uint32_t sim_f28004x_timer_bases[] = {CPUTIMER0_BASE, CPUTIMER1_BASE, CPUTIMER2_BASE};
static const uint32_t adc_bases[] = {ADCA_BASE, ADCC_BASE, ADCB_BASE};
static const int dc_trip_inputs[] = {3, 4, 6, 7, 8, 9, 10, 11};

static SimF28004xContext *bound;

static int fail(SimF28004xContext *ctx, const char *error)
{
    if (ctx != NULL && ctx->error == NULL) {
        ctx->error = error;
    }
    return 0;
}

static int setup_only(void)
{
    return bound != NULL && (!bound->ready || fail(bound, "configuration is already applied"));
}

static int write_room(size_t count)
{
    const DspSubsystem *dsp = bound->dsp;
    int slot = dsp->active_slot_idx;
    return slot < 0 || dsp->commit_pool[slot].count + count <= DSP_MAX_ISR_WRITES ||
           fail(bound, "DSP ISR write capacity exceeded");
}

static int base_index(uint32_t base, const uint32_t *bases, size_t count)
{
    for (size_t i = 0; i < count; ++i) {
        if (base == bases[i]) {
            return (int)i;
        }
    }
    fail(bound, "invalid peripheral base");
    return -1;
}

static int pwm_index(uint32_t base)
{
    return base_index(base, sim_f28004x_pwm_bases, SIM_F28004X_EPWM_COUNT);
}

static int adc_index(uint32_t base)
{
    return base_index(base, adc_bases, SIM_F28004X_ADC_COUNT);
}

static int cmp_index(uint32_t base)
{
    return base_index(base, sim_f28004x_cmpss_bases, SIM_F28004X_CMPSS_COUNT);
}

static int timer_index_ctx(SimF28004xContext *ctx, uint32_t base)
{
    for (size_t i = 0; i < SIM_F28004X_TIMER_COUNT; ++i) {
        if (base == sim_f28004x_timer_bases[i]) {
            return (int)i;
        }
    }
    fail(ctx, "invalid peripheral base");
    return -1;
}

static int timer_index(uint32_t base)
{
    return timer_index_ctx(bound, base);
}

void sim_f28004x_init(SimF28004xContext *ctx, DspSubsystem *dsp)
{
    memset(ctx, 0, sizeof(*ctx));
    ctx->dsp = dsp;
    ctx->map.sysclk_hz = dsp->clk_hz;
    ctx->map.vdda_v = 3.3;
    ctx->map.vdac_v = 3.3;
    memset(ctx->map.soc, SIM_F28004X_UNMAPPED, sizeof(ctx->map.soc));

    for (size_t i = 0; i < SIM_F28004X_EPWM_COUNT; ++i) {
        ctx->map.pwm[i] = (uint8_t)i;
        ctx->pwm[i].count_up_down = 1u;
        ctx->pwm[i].digital_trip = SIM_F28004X_UNMAPPED;
        ctx->pwm[i].soc[EPWM_SOC_A].prescale = 1u;
        ctx->pwm[i].soc[EPWM_SOC_B].prescale = 1u;
    }
    for (size_t i = 0; i < SIM_F28004X_TIMER_COUNT; ++i) {
        ctx->map.timer[i] = (uint8_t)i;
    }
    for (size_t a = 0; a < SIM_F28004X_ADC_COUNT; ++a) {
        for (size_t i = 0; i < SIM_F28004X_SOC_COUNT; ++i) {
            ctx->map.adc_pin[a][i] = dsp_adc_soc_default_config();
            ctx->map.adc_pin[a][i].sig_id = DSP_MAX_SIGNALS;
        }
        for (size_t i = 0; i < SIM_F28004X_ADC_INT_COUNT; ++i) {
            ctx->adc_int[a][i].source = SIM_F28004X_UNMAPPED;
        }
    }
    for (size_t i = 0; i < SIM_F28004X_CMPSS_COUNT; ++i) {
        for (size_t side = 0; side < 2u; ++side) {
            ctx->map.cmp[i][side] = (uint8_t)(2u * i + side);
            ctx->map.dac[i][side] = (uint8_t)(2u * i + side);
            ctx->map.comp_input[i][side] = dsp_comp_default_config();
            ctx->map.comp_input[i][side].pos_sig_id = DSP_MAX_SIGNALS;
        }
    }
    dsp_uart_init(&ctx->scia, NULL);
    ctx->scia_enabled = 0u;
}

SimF28004xContext *sim_f28004x_bind(SimF28004xContext *ctx)
{
    SimF28004xContext *previous = bound;
    bound = ctx;
    if (ctx != NULL && ctx->dsp != NULL) {
        dsp_cpu_bind(ctx->dsp);
    }
    return previous;
}

/* The native variable-period modulator stages both commands at ISR commit. */
static uint32_t native_period(const SimF28004xPwm *pwm)
{
    return (uint32_t)pwm->period + (pwm->count_up_down == 0u ? 1u : 0u);
}

static double period_command(const SimF28004xPwm *pwm)
{
    return ((double)native_period(pwm) - 2.0) / (65536.0 - 2.0);
}

static double duty_command(const SimF28004xPwm *pwm)
{
    uint16_t compare = pwm->compare[pwm->duty_compare];
    if (compare > pwm->period) {
        compare = pwm->period;
    }
    double ratio = (double)compare / (double)native_period(pwm);
    return pwm->count_up_down != 0u ? 1.0 - ratio : ratio;
}

static void write_duty(int index)
{
    double duty = duty_command(&bound->pwm[index]);
    if (bound->map.fixed_period[index] != 0u) {
        dsp_pwm_set_pcmd(bound->dsp, bound->map.pwm[index], duty);
    } else {
        dsp_pfm_set_duty(bound->dsp, bound->map.pwm[index], duty);
    }
}

static uint16_t deadband(const SimF28004xPwm *pwm, EPWM_DeadBandDelayMode mode)
{
    return pwm->deadband_enabled[mode] != 0u ? pwm->delay[mode] : 0u;
}

static void write_deadband(int index)
{
    const SimF28004xPwm *pwm = &bound->pwm[index];
    dsp_mod_set_deadband(bound->dsp, bound->map.pwm[index],
                         deadband(pwm, EPWM_DB_RED), deadband(pwm, EPWM_DB_FED));
}

static int claim(uint32_t *used, unsigned id, unsigned limit)
{
    if (id >= limit || (*used & (UINT32_C(1) << id)) != 0u) {
        return 0;
    }
    *used |= UINT32_C(1) << id;
    return 1;
}

static int configure_pwm(SimF28004xContext *ctx, size_t i)
{
    SimF28004xPwm *pwm = &ctx->pwm[i];
    if (pwm->period == 0u) {
        return 1;
    }

    if (pwm->aq[0] != 0u || pwm->aq[1] != 0u) {
        const uint16_t cmpa_aq = pwm->count_up_down != 0u ? 0x0060u : 0x0012u;
        const uint16_t cmpb_aq = pwm->count_up_down != 0u ? 0x0600u : 0x0102u;
        if (pwm->aq[1] != 0u || (pwm->aq[0] != cmpa_aq && pwm->aq[0] != cmpb_aq)) {
            return fail(ctx, "unsupported AQ pattern for a complementary PWM");
        }
        pwm->duty_compare = (uint8_t)(pwm->aq[0] == cmpb_aq);
    }

    DspPwmConfig cfg = dsp_pwm_default_config();
    cfg.count_mode = pwm->count_up_down != 0u ? DSP_COUNT_UP_DOWN : DSP_COUNT_UP;
    cfg.max_pwm_count = native_period(pwm);
    cfg.min_duty = 0.0;
    cfg.max_duty = 1.0;
    cfg.init_pcmd = duty_command(pwm);
    cfg.red_counts = deadband(pwm, EPWM_DB_RED);
    cfg.fed_counts = deadband(pwm, EPWM_DB_FED);
    cfg.soca = pwm->soc[EPWM_SOC_A];
    cfg.socb = pwm->soc[EPWM_SOC_B];
    if (pwm->soc_enabled[EPWM_SOC_A] == 0u || cfg.soca.prescale == 0u) {
        cfg.soca.src = DSP_SOC_SRC_NONE;
    }
    if (pwm->soc_enabled[EPWM_SOC_B] == 0u || cfg.socb.prescale == 0u) {
        cfg.socb.src = DSP_SOC_SRC_NONE;
    }
    int ok;
    if (ctx->map.fixed_period[i] != 0u) {
        ok = dsp_pwm_config(ctx->dsp, ctx->map.pwm[i], &cfg);
    } else {
        DspPfmConfig variable = dsp_pfm_default_config();
        variable.count_mode = cfg.count_mode;
        variable.min_pwm_count = 2u;
        variable.max_pwm_count = UINT32_C(65536);
        variable.min_duty = cfg.min_duty;
        variable.max_duty = cfg.max_duty;
        variable.init_duty_cmd = cfg.init_pcmd;
        variable.init_pcmd = period_command(pwm);
        variable.red_counts = cfg.red_counts;
        variable.fed_counts = cfg.fed_counts;
        variable.soca = cfg.soca;
        variable.socb = cfg.socb;
        ok = dsp_pfm_config(ctx->dsp, ctx->map.pwm[i], &variable);
    }
    if (!ok) {
        return fail(ctx, "DSP rejected ePWM configuration");
    }
    if (pwm->force_ost != 0u) {
        dsp_tz_force_ost(ctx->dsp, ctx->map.pwm[i]);
    }
    return 1;
}

static double dac_reference(const SimF28004xContext *ctx, size_t i)
{
    return (ctx->cmpss[i].dac_config & CMPSS_DACREF_VDAC) != 0u ? ctx->map.vdac_v : ctx->map.vdda_v;
}

static int uses_ramp(const SimF28004xCmpss *cmp)
{
    return (cmp->dac_config & CMPSS_DACSRC_RAMP) != 0u;
}

static double ramp_initial_v(const SimF28004xContext *ctx, size_t i)
{
    return (double)(ctx->cmpss[i].ramp_max >> 4) * (dac_reference(ctx, i) / 4096.0);
}

static double ramp_slope(const SimF28004xContext *ctx, size_t i)
{
    return (double)ctx->cmpss[i].ramp_dec * (dac_reference(ctx, i) / 65536.0) * ctx->map.sysclk_hz;
}

static int configure_cmpss(SimF28004xContext *ctx, size_t i, size_t side,
                            uint32_t *used_cmp, uint32_t *used_dac)
{
    unsigned cmp = ctx->map.cmp[i][side];
    unsigned dac = ctx->map.dac[i][side];
    const SimF28004xCmpss *regs = &ctx->cmpss[i];
    if (!claim(used_dac, dac, DSP_MAX_DACS) || ctx->dsp->dacs[dac].configured) {
        return fail(ctx, "invalid or occupied CMPSS DAC mapping");
    }
    DspDacConfig dc = dsp_dac_default_config();
    dc.v_ref_v = dac_reference(ctx, i);
    dc.load_mode = DSP_LOAD_IMMEDIATE;
    dc.init_v = (double)regs->dac_code[side] * (dc.v_ref_v / 4096.0);
    if ((regs->dac_config & CMPSS_DACVAL_PWMSYNC) != 0u || (side == 0u && uses_ramp(regs))) {
        /* The native DAC loads ZERO shadows on every configured modulator. */
        unsigned sync = ctx->map.pwm[regs->sync_pwm];
        for (unsigned ch = 0; ch < DSP_MAX_MODULATORS; ++ch) {
            if ((ctx->dsp->mods[ch].configured != 0) != (ch == sync)) {
                return fail(ctx, "CMPSS PWMSYNC requires exactly one configured sync ePWM");
            }
        }
        dc.load_mode = DSP_LOAD_ZERO;
        dc.sync_mod_id = sync;
        if (side == 0u && uses_ramp(regs)) {
            dc.init_v = ramp_initial_v(ctx, i);
            dc.ramp_sync = DSP_DAC_SYNC_MOD_ZRO;
            dc.slope_v_per_s = ramp_slope(ctx, i);
        }
    }
    if (!dsp_dac_config(ctx->dsp, dac, &dc)) {
        return fail(ctx, "DSP rejected CMPSS DAC configuration");
    }

    DspCompConfig cc = ctx->map.comp_input[i][side];
    if (cc.pos_sig_id == DSP_MAX_SIGNALS) {
        return 1;
    }
    if (!claim(used_cmp, cmp, DSP_MAX_COMPS) || ctx->dsp->comps[cmp].configured) {
        return fail(ctx, "invalid or occupied CMPSS comparator mapping");
    }
    cc.neg_src = DSP_COMP_NEG_DAC;
    cc.neg_id = dac;
    cc.invert = regs->invert[side];
    if (!dsp_comp_config(ctx->dsp, cmp, &cc)) {
        return fail(ctx, "DSP rejected CMPSS comparator configuration");
    }
    return 1;
}

static int route_trip(SimF28004xContext *ctx, size_t i)
{
    const SimF28004xPwm *pwm = &ctx->pwm[i];
    if (pwm->trip_signals == 0u) {
        return 1;
    }
    unsigned trip = pwm->digital_trip;
    if (pwm->period == 0u || trip >= SIM_F28004X_XBAR_TRIP_COUNT ||
        pwm->digital_condition != EPWM_TZ_EVENT_DCXH_HIGH || ctx->xbar_enabled[trip] == 0u ||
        (ctx->xbar_enabled[trip] & ~ctx->xbar_configured[trip]) != 0u) {
        return fail(ctx, "DCAEVT1 requires an enabled CMPSS XBAR route and DCXH_HIGH");
    }
    unsigned muxes = ctx->xbar_enabled[trip];
    unsigned comps = muxes | ((muxes & ctx->xbar_or_low[trip]) << 1u);
    for (unsigned j = 0; j < 2u * SIM_F28004X_CMPSS_COUNT; ++j) {
        if ((comps & (1u << j)) != 0u) {
            unsigned cmp = ctx->map.cmp[j / 2u][j % 2u];
            DspXbarRule rule = {cmp, ctx->map.pwm[i], DSP_XBAR_LEVEL_HIGH, DSP_ACT_POST_DB_OST_OFF};
            if (ctx->cmpss[j / 2u].enabled == 0u || cmp >= DSP_MAX_COMPS ||
                ctx->map.comp_input[j / 2u][j % 2u].pos_sig_id == DSP_MAX_SIGNALS ||
                !dsp_xbar_bind(ctx->dsp, &rule)) {
                return fail(ctx, "XBAR route references an unconfigured comparator or exceeds DSP capacity");
            }
        }
    }
    return 1;
}

static void adc_isr(DspSubsystem *dsp, uint32_t id, double time, void *user)
{
    SimF28004xContext *ctx = user;
    SimF28004xAdcInt *irq = id < DSP_MAX_ADC_INTS ? ctx->adc_int_owner[id] : NULL;
    (void)time;
    if (irq == NULL) {
        fail(ctx, "native ADC interrupt has no F28004x owner");
        return;
    }
    if (irq->enabled == 0u || irq->flag != 0u) {
        return;
    }
    irq->flag = 1u;
    if (irq->isr != NULL) {
        if (irq->delay_s > 0.0 && dsp->active_slot_idx < 0) {
            fail(ctx, "no DSP commit slot for ADC ISR delay");
            return;
        }
        SimF28004xContext *previous = sim_f28004x_bind(ctx);
        irq->isr(irq->user);
        sim_f28004x_bind(previous);
    }
}

static void timer_isr(DspSubsystem *dsp, uint32_t id, double time, void *user)
{
    SimF28004xContext *ctx = user;
    SimF28004xTimer *tm = id < DSP_MAX_TIMERS ? ctx->timer_owner[id] : NULL;
    (void)time;
    if (tm == NULL) {
        fail(ctx, "native timer interrupt has no F28004x owner");
        return;
    }
    if (tm->running == 0u) {
        return;
    }
    tm->overflow_flag = 1u;
    if (tm->irq_enabled != 0u && tm->isr != NULL) {
        if (tm->delay_s > 0.0 && dsp->active_slot_idx < 0) {
            fail(ctx, "no DSP commit slot for CPUTimer ISR delay");
            return;
        }
        SimF28004xContext *previous = sim_f28004x_bind(ctx);
        tm->isr(tm->user);
        sim_f28004x_bind(previous);
    }
}

static void tz_isr(DspSubsystem *dsp, uint32_t mod_ch, double time, void *user)
{
    SimF28004xContext *ctx = user;
    (void)dsp;
    (void)time;
    for (size_t i = 0; i < SIM_F28004X_EPWM_COUNT; ++i) {
        if (ctx->map.pwm[i] == mod_ch && ctx->tz_int[i].bound && ctx->tz_int[i].isr != NULL) {
            SimF28004xContext *previous = sim_f28004x_bind(ctx);
            ctx->tz_int[i].isr(ctx->tz_int[i].user);
            sim_f28004x_bind(previous);
            return;
        }
    }
}

int sim_f28004x_apply_config(SimF28004xContext *ctx)
{
    if (ctx == NULL || ctx->error != NULL) {
        return 0;
    }
    if (ctx->ready || ctx->dsp->eq != NULL || !isfinite(ctx->map.sysclk_hz) || ctx->map.sysclk_hz <= 0.0) {
        return fail(ctx, "invalid clock or configuration phase");
    }

    if (ctx->pie_preempt_enabled != 0u) {
        dsp_pie_enable(ctx->dsp, 1, (int)ctx->pie_auto_nest_eint);
    }

    uint32_t used_pwm = 0u;
    for (size_t i = 0; i < SIM_F28004X_EPWM_COUNT; ++i) {
        unsigned ch = ctx->map.pwm[i];
        if (ctx->pwm[i].period != 0u &&
            (!claim(&used_pwm, ch, DSP_MAX_MODULATORS) || ctx->dsp->mods[ch].configured)) {
            return fail(ctx, "invalid or occupied ePWM mapping");
        }
        if (!configure_pwm(ctx, i)) {
            return 0;
        }
        if (ctx->tz_int[i].bound) {
            if (ctx->pwm[i].period == 0u ||
                !dsp_tz_bind_int(ctx->dsp, ch, tz_isr, ctx) ||
                !dsp_tz_set_int_config(ctx->dsp, ch, ctx->tz_int[i].delay_s,
                                       ctx->tz_int[i].priority, ctx->tz_int[i].ier_bit)) {
                return fail(ctx, "invalid TripZone ISR binding");
            }
        }
    }

    uint32_t used_timers = 0u;
    for (size_t t = 0; t < SIM_F28004X_TIMER_COUNT; ++t) {
        SimF28004xTimer *tm = &ctx->timers[t];
        if (tm->period_counts == 0u && tm->isr == NULL && tm->running == 0u) {
            continue;
        }
        unsigned native_tid = ctx->map.timer[t];
        if (tm->period_counts == 0u || !claim(&used_timers, native_tid, DSP_MAX_TIMERS) ||
            ctx->dsp->timers[native_tid].configured) {
            return fail(ctx, "invalid or occupied CPUTimer configuration");
        }
        double total_clks = (double)((uint64_t)tm->period_counts + 1ULL) *
                            (double)((uint64_t)tm->prescaler + 1ULL);
        double period_s = total_clks / ctx->map.sysclk_hz;
        if (!dsp_timer_config(ctx->dsp, native_tid, period_s, tm->delay_s, timer_isr, ctx)) {
            return fail(ctx, "DSP rejected CPUTimer configuration");
        }
        if (tm->has_prio != 0u) {
            (void)dsp_timer_set_priority(ctx->dsp, native_tid, tm->priority, tm->ier_bit);
        }
        ctx->timer_owner[native_tid] = tm;
    }

    uint32_t used_socs = 0u;
    for (size_t a = 0; a < SIM_F28004X_ADC_COUNT; ++a) {
        for (size_t s = 0; s < SIM_F28004X_SOC_COUNT; ++s) {
            unsigned id = ctx->map.soc[a][s];
            if (ctx->soc_sample_window[a][s] == 0u) {
                continue;
            }
            DspAdcSocConfig cfg = ctx->soc[a][s];
            if (cfg.trig_type == DSP_ADC_TRIG_MOD_SOCA || cfg.trig_type == DSP_ADC_TRIG_MOD_SOCB) {
                if (ctx->pwm[cfg.trig_id].period == 0u) {
                    return fail(ctx, "ADC trigger references an unconfigured ePWM");
                }
                cfg.trig_id = ctx->map.pwm[cfg.trig_id];
            } else if (cfg.trig_type == DSP_ADC_TRIG_TIMER) {
                if (cfg.trig_id >= SIM_F28004X_TIMER_COUNT || ctx->timers[cfg.trig_id].period_counts == 0u) {
                    return fail(ctx, "ADC trigger references an unconfigured CPUTimer");
                }
                cfg.trig_id = ctx->map.timer[cfg.trig_id];
            }
            cfg.acq_time_s = (double)ctx->soc_sample_window[a][s] / ctx->map.sysclk_hz;
            if (!claim(&used_socs, id, DSP_MAX_ADC_SOC) || ctx->dsp->adc_socs[id].configured ||
                !dsp_adc_config_soc(ctx->dsp, id, &cfg)) {
                return fail(ctx, "invalid or occupied ADC SOC or analog input mapping");
            }
        }
        for (size_t i = 0; i < SIM_F28004X_ADC_INT_COUNT; ++i) {
            SimF28004xAdcInt *irq = &ctx->adc_int[a][i];
            if (irq->source == SIM_F28004X_UNMAPPED && irq->enabled == 0u && irq->isr == NULL) {
                continue;
            }
            uint32_t id = SIM_F28004X_UNMAPPED;
            if (a == SIM_F28004X_ADC_A) {
                id = (uint32_t)i;
            } else if (a == SIM_F28004X_ADC_C) {
                id = (uint32_t)(SIM_F28004X_ADC_INT_COUNT + i);
            } else {
                for (uint32_t candidate = 0u; candidate < DSP_MAX_ADC_INTS; ++candidate) {
                    if (!ctx->dsp->adc_ints[candidate].bound) {
                        id = candidate;
                        break;
                    }
                }
                if (id == SIM_F28004X_UNMAPPED) {
                    return fail(ctx, "no native ADC interrupt slot available for ADCB");
                }
            }
            if (irq->source >= SIM_F28004X_SOC_COUNT || ctx->soc_sample_window[a][irq->source] == 0u ||
                id >= DSP_MAX_ADC_INTS || ctx->dsp->adc_ints[id].bound) {
                return fail(ctx, "invalid or occupied ADC interrupt or EOC mapping");
            }
            if (!dsp_adc_bind_int(ctx->dsp, id, ctx->map.soc[a][irq->source], irq->delay_s,
                                  adc_isr, ctx)) {
                return fail(ctx, "invalid or occupied ADC interrupt or EOC mapping");
            }
            if (irq->has_prio != 0u) {
                (void)dsp_adc_set_int_priority(ctx->dsp, id, irq->priority, irq->ier_bit);
            }
            ctx->adc_int_owner[id] = irq;
        }
    }

    uint32_t used_cmp = 0u;
    uint32_t used_dac = 0u;
    for (size_t i = 0; i < SIM_F28004X_CMPSS_COUNT; ++i) {
        if (ctx->cmpss[i].enabled != 0u &&
            (!configure_cmpss(ctx, i, 0u, &used_cmp, &used_dac) ||
             !configure_cmpss(ctx, i, 1u, &used_cmp, &used_dac))) {
            return 0;
        }
    }
    for (size_t i = 0; i < SIM_F28004X_EPWM_COUNT; ++i) {
        if (!route_trip(ctx, i)) {
            return 0;
        }
    }
    ctx->ready = 1;
    return 1;
}

static int resolve_adc_ctx(uint32_t base)
{
    if (base == ADCA_BASE) return SIM_F28004X_ADC_A;
    if (base == ADCC_BASE) return SIM_F28004X_ADC_C;
    if (base == ADCB_BASE) return SIM_F28004X_ADC_B;
    return -1;
}

int sim_f28004x_bind_adc_isr(SimF28004xContext *ctx, uint32_t base, ADC_IntNumber interrupt,
                            double delay_s, void (*isr)(void *user), void *user)
{
    int a = resolve_adc_ctx(base);
    if (ctx == NULL || ctx->ready || a < 0 ||
        (unsigned)interrupt >= SIM_F28004X_ADC_INT_COUNT || !isfinite(delay_s) || delay_s < 0.0 || isr == NULL) {
        return fail(ctx, "invalid ADC ISR binding");
    }
    ctx->adc_int[a][interrupt].isr = isr;
    ctx->adc_int[a][interrupt].user = user;
    ctx->adc_int[a][interrupt].delay_s = delay_s;
    return 1;
}

int sim_f28004x_bind_timer_isr(SimF28004xContext *ctx, uint32_t timer_base,
                               double delay_s, void (*isr)(void *user), void *user)
{
    int t = (ctx != NULL) ? timer_index_ctx(ctx, timer_base) : -1;
    if (ctx == NULL || ctx->ready || t < 0 || !isfinite(delay_s) || delay_s < 0.0 || isr == NULL) {
        return fail(ctx, "invalid CPUTimer ISR binding");
    }
    ctx->timers[t].isr = isr;
    ctx->timers[t].user = user;
    ctx->timers[t].delay_s = delay_s;
    return 1;
}

int sim_f28004x_bind_tz_isr(SimF28004xContext *ctx, uint32_t epwm_base,
                            double delay_s, void (*isr)(void *user), void *user)
{
    int p = -1;
    for (size_t i = 0; i < SIM_F28004X_EPWM_COUNT; ++i) {
        if (epwm_base == sim_f28004x_pwm_bases[i]) {
            p = (int)i;
            break;
        }
    }
    if (ctx == NULL || ctx->ready || p < 0 || !isfinite(delay_s) || delay_s < 0.0 || isr == NULL) {
        return fail(ctx, "invalid TripZone ISR binding");
    }
    ctx->tz_int[p].isr = isr;
    ctx->tz_int[p].user = user;
    ctx->tz_int[p].delay_s = delay_s;
    ctx->tz_int[p].priority = (uint8_t)(2 + p);
    ctx->tz_int[p].ier_bit = M_INT2;
    ctx->tz_int[p].bound = 1u;
    return 1;
}

int sim_f28004x_enable_pie_preemption(SimF28004xContext *ctx, int auto_nest_eint)
{
    if (ctx == NULL || ctx->ready) {
        return fail(ctx, "invalid PIE preemption setup phase");
    }
    ctx->pie_preempt_enabled = 1u;
    ctx->pie_auto_nest_eint = auto_nest_eint ? 1u : 0u;
    return 1;
}

int sim_f28004x_set_adc_isr_priority(SimF28004xContext *ctx, uint32_t base,
                                     ADC_IntNumber interrupt, uint8_t priority, uint16_t ier_bit)
{
    int a = resolve_adc_ctx(base);
    if (ctx == NULL || ctx->ready || a < 0 ||
        (unsigned)interrupt >= SIM_F28004X_ADC_INT_COUNT || ier_bit == 0u) {
        return fail(ctx, "invalid ADC ISR priority");
    }
    ctx->adc_int[a][interrupt].has_prio = 1u;
    ctx->adc_int[a][interrupt].priority = priority;
    ctx->adc_int[a][interrupt].ier_bit = ier_bit;
    return 1;
}

int sim_f28004x_set_timer_isr_priority(SimF28004xContext *ctx, uint32_t timer_base,
                                       uint8_t priority, uint16_t ier_bit)
{
    int t = (ctx != NULL) ? timer_index_ctx(ctx, timer_base) : -1;
    if (ctx == NULL || ctx->ready || t < 0 || ier_bit == 0u) {
        return fail(ctx, "invalid CPUTimer ISR priority");
    }
    ctx->timers[t].has_prio = 1u;
    ctx->timers[t].priority = priority;
    ctx->timers[t].ier_bit = ier_bit;
    return 1;
}

static int active_pwm(int i)
{
    if (bound == NULL || i < 0) {
        return 0;
    }
    return !bound->ready || bound->pwm[i].period != 0u || fail(bound, "unconfigured ePWM");
}

void EPWM_setTimeBasePeriod(uint32_t base, uint16_t period)
{
    int i = pwm_index(base);
    if (!active_pwm(i)) {
        return;
    }
    if (period < 2u) {
        fail(bound, "TBPRD must be at least two counts");
        return;
    }
    if (bound->pwm[i].period == period) {
        return;
    }
    if (bound->ready && bound->map.fixed_period[i] != 0u) {
        fail(bound, "TBPRD changes require the variable-period ePWM profile");
        return;
    }
    if (bound->ready && !write_room(2u)) {
        return;
    }
    bound->pwm[i].period = period;
    if (bound->ready) {
        dsp_pfm_set_pcmd(bound->dsp, bound->map.pwm[i], period_command(&bound->pwm[i]));
        write_duty(i);
    }
}

uint16_t EPWM_getTimeBasePeriod(uint32_t base)
{
    int i = pwm_index(base);
    return bound != NULL && i >= 0 ? bound->pwm[i].period : 0u;
}

void EPWM_setTimeBaseCounterMode(uint32_t base, EPWM_TimeBaseCountMode mode)
{
    int i = pwm_index(base);
    if (i >= 0 && setup_only()) {
        if (mode == EPWM_COUNTER_MODE_UP || mode == EPWM_COUNTER_MODE_UP_DOWN) {
            bound->pwm[i].count_up_down = (uint8_t)(mode == EPWM_COUNTER_MODE_UP_DOWN);
        } else {
            fail(bound, "unsupported ePWM count mode");
        }
    }
}

static int compare_index(EPWM_CounterCompareModule module)
{
    switch (module) {
    case EPWM_COUNTER_COMPARE_A: return 0;
    case EPWM_COUNTER_COMPARE_B: return 1;
    default: fail(bound, "unsupported ePWM compare module"); return -1;
    }
}

void EPWM_setCounterCompareValue(uint32_t base, EPWM_CounterCompareModule module, uint16_t value)
{
    int i = pwm_index(base);
    int c = compare_index(module);
    if (c >= 0 && active_pwm(i) && bound->pwm[i].compare[c] != value) {
        int write = bound->ready && bound->pwm[i].duty_compare == c;
        if (write && !write_room(1u)) {
            return;
        }
        bound->pwm[i].compare[c] = value;
        if (write) {
            write_duty(i);
        }
    }
}

uint16_t EPWM_getCounterCompareValue(uint32_t base, EPWM_CounterCompareModule module)
{
    int i = pwm_index(base);
    int c = compare_index(module);
    return bound != NULL && i >= 0 && c >= 0 ? bound->pwm[i].compare[c] : 0u;
}

void EPWM_setCounterCompareShadowLoadMode(uint32_t base, EPWM_CounterCompareModule module,
                                          EPWM_CounterCompareLoadMode mode)
{
    if (pwm_index(base) >= 0 && compare_index(module) >= 0 && setup_only() &&
        mode != EPWM_COMP_LOAD_ON_CNTR_ZERO) {
        fail(bound, "only ZERO compare shadow load is supported");
    }
}

void EPWM_setActionQualifierAction(uint32_t base, EPWM_ActionQualifierOutputModule output,
                                   EPWM_ActionQualifierOutput action, EPWM_ActionQualifierOutputEvent event)
{
    int i = pwm_index(base);
    if (i >= 0 && setup_only()) {
        if ((output != EPWM_AQ_OUTPUT_A && output != EPWM_AQ_OUTPUT_B) ||
            (unsigned)action > 3u || (unsigned)event > 10u || ((unsigned)event & 1u) != 0u) {
            fail(bound, "unsupported ePWM AQ output, event, or action");
            return;
        }
        uint16_t *reg = &bound->pwm[i].aq[(unsigned)output / 2u];
        *reg = (uint16_t)((*reg & ~(3u << (unsigned)event)) | ((unsigned)action << (unsigned)event));
    }
}

void EPWM_setDeadBandDelayMode(uint32_t base, EPWM_DeadBandDelayMode mode, bool enableDelayMode)
{
    int i = pwm_index(base);
    if (active_pwm(i)) {
        if (mode != EPWM_DB_RED && mode != EPWM_DB_FED) {
            fail(bound, "unsupported ePWM deadband mode");
            return;
        }
        if (bound->pwm[i].deadband_enabled[mode] == (uint8_t)enableDelayMode ||
            (bound->ready && !write_room(1u))) {
            return;
        }
        bound->pwm[i].deadband_enabled[mode] = (uint8_t)enableDelayMode;
        if (bound->ready) {
            write_deadband(i);
        }
    }
}

static void set_deadband(uint32_t base, EPWM_DeadBandDelayMode mode, uint16_t count)
{
    int i = pwm_index(base);
    if (active_pwm(i)) {
        if (count > 0x3FFFu) {
            fail(bound, "deadband exceeds the F28004x 14-bit counter");
            return;
        }
        if (bound->pwm[i].delay[mode] == count) {
            return;
        }
        int write = bound->ready && bound->pwm[i].deadband_enabled[mode] != 0u;
        if (write && !write_room(1u)) {
            return;
        }
        bound->pwm[i].delay[mode] = count;
        if (write) {
            write_deadband(i);
        }
    }
}

void EPWM_setRisingEdgeDelayCount(uint32_t base, uint16_t count)
{
    set_deadband(base, EPWM_DB_RED, count);
}

void EPWM_setFallingEdgeDelayCount(uint32_t base, uint16_t count)
{
    set_deadband(base, EPWM_DB_FED, count);
}

static int soc_type_valid(EPWM_ADCStartOfConversionType type)
{
    return type == EPWM_SOC_A || type == EPWM_SOC_B || fail(bound, "invalid ePWM SOC generator");
}

static void enable_soc(uint32_t base, EPWM_ADCStartOfConversionType type, uint8_t enable)
{
    int i = pwm_index(base);
    if (i >= 0 && setup_only() && soc_type_valid(type)) {
        bound->pwm[i].soc_enabled[type] = enable;
    }
}

void EPWM_enableADCTrigger(uint32_t base, EPWM_ADCStartOfConversionType type)
{
    enable_soc(base, type, 1u);
}

void EPWM_disableADCTrigger(uint32_t base, EPWM_ADCStartOfConversionType type)
{
    enable_soc(base, type, 0u);
}

void EPWM_setADCTriggerSource(uint32_t base, EPWM_ADCStartOfConversionType type,
                              EPWM_ADCStartOfConversionSource source)
{
    int i = pwm_index(base);
    if (i >= 0 && setup_only() && soc_type_valid(type)) {
        switch (source) {
        case EPWM_SOC_TBCTR_ZERO: bound->pwm[i].soc[type].src = DSP_SOC_SRC_ZRO; break;
        case EPWM_SOC_TBCTR_PERIOD: bound->pwm[i].soc[type].src = DSP_SOC_SRC_PRD; break;
        default: fail(bound, "unsupported ePWM SOC trigger source"); break;
        }
    }
}

void EPWM_setADCTriggerEventPrescale(uint32_t base, EPWM_ADCStartOfConversionType type, uint16_t count)
{
    int i = pwm_index(base);
    if (i >= 0 && setup_only() && soc_type_valid(type)) {
        if (count > 15u) {
            fail(bound, "ePWM SOC event prescale must be 0..15");
            return;
        }
        bound->pwm[i].soc[type].prescale = count;
    }
}

void EPWM_selectDigitalCompareTripInput(uint32_t base, EPWM_DigitalCompareTripInput source,
                                        EPWM_DigitalCompareType type)
{
    int i = pwm_index(base);
    if (i >= 0 && setup_only()) {
        for (size_t trip = 0; trip < SIM_F28004X_XBAR_TRIP_COUNT; ++trip) {
            if (type == EPWM_DC_TYPE_DCAH && (int)source == dc_trip_inputs[trip]) {
                bound->pwm[i].digital_trip = (uint8_t)trip;
                return;
            }
        }
        fail(bound, "unsupported digital compare input");
    }
}

void EPWM_setTripZoneDigitalCompareEventCondition(uint32_t base, EPWM_TripZoneDigitalCompareOutput type,
                                                 EPWM_TripZoneDigitalCompareOutputEvent condition)
{
    int i = pwm_index(base);
    if (i >= 0 && setup_only()) {
        if (type == EPWM_TZ_DC_OUTPUT_A1 &&
            (condition == EPWM_TZ_EVENT_DCXH_HIGH || condition == EPWM_TZ_EVENT_DC_DISABLED)) {
            bound->pwm[i].digital_condition = (uint8_t)condition;
        } else {
            fail(bound, "unsupported digital compare condition");
        }
    }
}

void EPWM_setTripZoneAction(uint32_t base, EPWM_TripZoneEvent event, EPWM_TripZoneAction action)
{
    if (pwm_index(base) >= 0 && setup_only() &&
        ((event != EPWM_TZ_ACTION_EVENT_TZA && event != EPWM_TZ_ACTION_EVENT_TZB) || action != EPWM_TZ_ACTION_LOW)) {
        fail(bound, "only low/low post-deadband trip action is supported");
    }
}

static void change_trip_signals(uint32_t base, uint16_t signals, int enable)
{
    int i = pwm_index(base);
    if (i >= 0 && setup_only()) {
        if ((signals & ~EPWM_TZ_SIGNAL_DCAEVT1) != 0u) {
            fail(bound, "only DCAEVT1 trip input is supported");
        } else if (enable) {
            bound->pwm[i].trip_signals |= signals;
        } else {
            bound->pwm[i].trip_signals &= (uint16_t)~signals;
        }
    }
}

void EPWM_enableTripZoneSignals(uint32_t base, uint16_t signals)
{
    change_trip_signals(base, signals, 1);
}

void EPWM_disableTripZoneSignals(uint32_t base, uint16_t signals)
{
    change_trip_signals(base, signals, 0);
}

void EPWM_forceTripZoneEvent(uint32_t base, uint16_t event)
{
    int i = pwm_index(base);
    if (active_pwm(i)) {
        if (event != EPWM_TZ_FORCE_EVENT_OST) {
            fail(bound, "only software OST force is supported");
        } else if (!bound->ready) {
            bound->pwm[i].force_ost = 1u;
        } else if (write_room(1u)) {
            dsp_tz_force_ost(bound->dsp, bound->map.pwm[i]);
        }
    }
}

void EPWM_clearTripZoneFlag(uint32_t base, uint16_t flags)
{
    int i = pwm_index(base);
    if (active_pwm(i)) {
        if ((flags & ~(EPWM_TZ_FLAG_OST | EPWM_TZ_INTERRUPT)) != 0u) {
            fail(bound, "only OST and its interrupt acknowledgment are supported");
        } else if ((flags & EPWM_TZ_FLAG_OST) != 0u) {
            if (!bound->ready) {
                bound->pwm[i].force_ost = 0u;
            } else if (write_room(1u)) {
                dsp_tz_clear_ost(bound->dsp, bound->map.pwm[i]);
            }
        }
    }
}

uint16_t EPWM_getTripZoneFlagStatus(uint32_t base)
{
    int i = pwm_index(base);
    if (bound == NULL || i < 0) {
        return 0u;
    }
    if (!bound->ready) {
        return bound->pwm[i].force_ost != 0u ? EPWM_TZ_FLAG_OST : 0u;
    }
    if (bound->pwm[i].period == 0u) {
        return 0u;
    }
    uint32_t flags = dsp_tz_get_flags(bound->dsp, bound->map.pwm[i]);
    return (uint16_t)(((flags & DSP_TZ_OST) != 0u ? EPWM_TZ_FLAG_OST : 0u) |
                      ((flags & (DSP_TZ_CBC_PRE | DSP_TZ_CBC_POST)) != 0u ? EPWM_TZ_FLAG_CBC : 0u));
}

void EPWM_clearEventTriggerInterruptFlag(uint32_t base)
{
    if (pwm_index(base) >= 0) {
        fail(bound, "ePWM event-trigger interrupts are unsupported");
    }
}

void ADC_setupSOC(uint32_t base, ADC_SOCNumber socNumber, ADC_Trigger trigger,
                  ADC_Channel channel, uint32_t sampleWindow)
{
    int a = adc_index(base);
    if (a >= 0 && setup_only()) {
        int epwm_trig = ((unsigned)trigger >= ADC_TRIGGER_EPWM1_SOCA &&
                         (unsigned)trigger <= ADC_TRIGGER_EPWM4_SOCB);
        int timer_trig = ((unsigned)trigger >= ADC_TRIGGER_CPU1_TINT0 &&
                          (unsigned)trigger <= ADC_TRIGGER_CPU1_TINT2);
        if ((unsigned)socNumber >= SIM_F28004X_SOC_COUNT || (unsigned)channel >= SIM_F28004X_SOC_COUNT ||
            sampleWindow < 1u || sampleWindow > 512u || (!epwm_trig && !timer_trig)) {
            fail(bound, "unsupported ADC SOC, trigger, channel, or sample window");
            return;
        }
        DspAdcSocConfig cfg = bound->map.adc_pin[a][channel];
        cfg.adc_bits = 12;
        if (epwm_trig) {
            unsigned src = (unsigned)trigger - ADC_TRIGGER_EPWM1_SOCA;
            cfg.trig_type = (src & 1u) != 0u ? DSP_ADC_TRIG_MOD_SOCB : DSP_ADC_TRIG_MOD_SOCA;
            cfg.trig_id = src / 2u;
        } else {
            cfg.trig_type = DSP_ADC_TRIG_TIMER;
            cfg.trig_id = (unsigned)trigger - ADC_TRIGGER_CPU1_TINT0;
        }
        bound->soc[a][socNumber] = cfg;
        bound->soc_sample_window[a][socNumber] = (uint16_t)sampleWindow;
    }
}

uint16_t ADC_readResult(uint32_t resultBase, ADC_SOCNumber socNumber)
{
    int a = base_index(resultBase, sim_f28004x_adc_result_bases, SIM_F28004X_ADC_COUNT);
    if ((unsigned)socNumber >= SIM_F28004X_SOC_COUNT) {
        fail(bound, "invalid ADC result SOC");
        return 0u;
    }
    if (bound == NULL || a < 0) {
        return 0u;
    }
    if (!bound->ready || bound->soc_sample_window[a][socNumber] == 0u) {
        fail(bound, "ADC result requires a configured SOC and applied setup");
        return 0u;
    }
    return dsp_adc_read_raw(bound->dsp, bound->map.soc[a][socNumber]);
}

static SimF28004xAdcInt *get_adc_irq(uint32_t base, ADC_IntNumber interrupt)
{
    int a = adc_index(base);
    if ((unsigned)interrupt >= SIM_F28004X_ADC_INT_COUNT) {
        fail(bound, "invalid ADC interrupt");
        return NULL;
    }
    return bound != NULL && a >= 0 ? &bound->adc_int[a][interrupt] : NULL;
}

void ADC_setInterruptSource(uint32_t base, ADC_IntNumber interrupt, uint16_t socNumber)
{
    SimF28004xAdcInt *irq = get_adc_irq(base, interrupt);
    if (irq != NULL && setup_only()) {
        if (socNumber >= SIM_F28004X_SOC_COUNT) {
            fail(bound, "invalid ADC interrupt source");
            return;
        }
        irq->source = (uint8_t)socNumber;
    }
}

void ADC_enableInterrupt(uint32_t base, ADC_IntNumber interrupt)
{
    SimF28004xAdcInt *irq = get_adc_irq(base, interrupt);
    if (irq != NULL) {
        if (bound->ready && irq->source == SIM_F28004X_UNMAPPED) {
            fail(bound, "unconfigured ADC interrupt source");
            return;
        }
        irq->enabled = 1u;
    }
}

void ADC_disableInterrupt(uint32_t base, ADC_IntNumber interrupt)
{
    SimF28004xAdcInt *irq = get_adc_irq(base, interrupt);
    if (irq != NULL) {
        irq->enabled = 0u;
    }
}

bool ADC_getInterruptStatus(uint32_t base, ADC_IntNumber interrupt)
{
    const SimF28004xAdcInt *irq = get_adc_irq(base, interrupt);
    return irq != NULL && irq->flag != 0u;
}

void ADC_clearInterruptStatus(uint32_t base, ADC_IntNumber interrupt)
{
    SimF28004xAdcInt *irq = get_adc_irq(base, interrupt);
    if (irq != NULL) {
        irq->flag = 0u;
    }
}

void CMPSS_enableModule(uint32_t base)
{
    int i = cmp_index(base);
    if (i >= 0 && setup_only()) {
        bound->cmpss[i].enabled = 1u;
    }
}

static void config_comparator(uint32_t base, size_t side, uint16_t config)
{
    int i = cmp_index(base);
    if (i >= 0 && setup_only()) {
        if ((config & ~CMPSS_INV_INVERTED) != 0u) {
            fail(bound, "only the internal DAC comparator reference is supported");
            return;
        }
        bound->cmpss[i].invert[side] = (uint8_t)((config & CMPSS_INV_INVERTED) != 0u);
    }
}

void CMPSS_configHighComparator(uint32_t base, uint16_t config)
{
    config_comparator(base, 0u, config);
}

void CMPSS_configLowComparator(uint32_t base, uint16_t config)
{
    config_comparator(base, 1u, config);
}

static int active_cmpss(int i)
{
    if (bound == NULL || i < 0) {
        return 0;
    }
    return !bound->ready || bound->cmpss[i].enabled != 0u || fail(bound, "disabled CMPSS module");
}

static void set_dac_code(uint32_t base, size_t side, uint16_t value)
{
    int i = cmp_index(base);
    if (active_cmpss(i)) {
        if (value > 4095u) {
            fail(bound, "CMPSS DAC code exceeds 12 bits");
            return;
        }
        int write = bound->ready && (side == 1u || !uses_ramp(&bound->cmpss[i]));
        if (bound->cmpss[i].dac_code[side] == value || (write && !write_room(1u))) {
            return;
        }
        bound->cmpss[i].dac_code[side] = value;
        if (write) {
            dsp_dac_set_code(bound->dsp, bound->map.dac[i][side], value);
        }
    }
}

void CMPSS_setDACValueHigh(uint32_t base, uint16_t value)
{
    set_dac_code(base, 0u, value);
}

void CMPSS_setDACValueLow(uint32_t base, uint16_t value)
{
    set_dac_code(base, 1u, value);
}

void CMPSS_setMaxRampValue(uint32_t base, uint16_t value)
{
    int i = cmp_index(base);
    if (active_cmpss(i)) {
        int write = bound->ready && uses_ramp(&bound->cmpss[i]);
        if (bound->cmpss[i].ramp_max == value || (write && !write_room(1u))) {
            return;
        }
        bound->cmpss[i].ramp_max = value;
        if (write) {
            dsp_dac_set_v(bound->dsp, bound->map.dac[i][0], ramp_initial_v(bound, (size_t)i));
        }
    }
}

void CMPSS_setRampDecValue(uint32_t base, uint16_t value)
{
    int i = cmp_index(base);
    if (active_cmpss(i)) {
        int write = bound->ready && uses_ramp(&bound->cmpss[i]);
        if (bound->cmpss[i].ramp_dec == value || (write && !write_room(1u))) {
            return;
        }
        bound->cmpss[i].ramp_dec = value;
        if (write) {
            dsp_dac_set_slope(bound->dsp, bound->map.dac[i][0], ramp_slope(bound, (size_t)i));
        }
    }
}

void CMPSS_configDAC(uint32_t base, uint16_t config)
{
    int i = cmp_index(base);
    if (i >= 0 && setup_only()) {
        if ((config & ~(CMPSS_DACVAL_PWMSYNC | CMPSS_DACREF_VDAC | CMPSS_DACSRC_RAMP)) != 0u) {
            fail(bound, "unsupported CMPSS DAC configuration");
            return;
        }
        bound->cmpss[i].dac_config = config;
    }
}

void CMPSS_configRamp(uint32_t base, uint16_t maxRampVal, uint16_t decrementVal,
                      uint16_t delayVal, uint16_t pwmSyncSrc, bool useRampValShdw)
{
    int i = cmp_index(base);
    if (i >= 0 && setup_only()) {
        if (delayVal != 0u || pwmSyncSrc == 0u || pwmSyncSrc > SIM_F28004X_EPWM_COUNT || !useRampValShdw) {
            fail(bound, "CMPSS ramp requires a supported ePWM, zero delay, and shadow reload");
            return;
        }
        bound->cmpss[i].sync_pwm = (uint8_t)(pwmSyncSrc - 1u);
        bound->cmpss[i].ramp_max = maxRampVal;
        bound->cmpss[i].ramp_dec = decrementVal;
    }
}

static int xbar_trip_valid(XBAR_TripNum trip)
{
    return ((unsigned)trip <= XBAR_TRIP12 && ((unsigned)trip & 1u) == 0u) ||
           fail(bound, "unsupported ePWM XBAR trip");
}

void XBAR_setEPWMMuxConfig(XBAR_TripNum trip, XBAR_EPWMMuxConfig muxConfig)
{
    if (setup_only() && xbar_trip_valid(trip)) {
        unsigned mux = (unsigned)muxConfig >> 9u;
        unsigned sel = (unsigned)muxConfig & 0x1FFu;
        if (mux >= 2u * SIM_F28004X_CMPSS_COUNT || (sel != 0u && (sel != 1u || (mux & 1u) != 0u))) {
            fail(bound, "unsupported ePWM XBAR mux source");
            return;
        }
        size_t i = (unsigned)trip / 2u;
        uint8_t mask = (uint8_t)(1u << mux);
        bound->xbar_configured[i] |= mask;
        bound->xbar_or_low[i] &= (uint8_t)~mask;
        if (sel == 1u) {
            bound->xbar_or_low[i] |= mask;
        }
    }
}

static void set_mux_enable(XBAR_TripNum trip, uint32_t muxes, int enable)
{
    if (setup_only() && xbar_trip_valid(trip)) {
        if (muxes > UINT8_MAX) {
            fail(bound, "only ePWM XBAR muxes 0..7 are supported");
            return;
        }
        size_t i = (unsigned)trip / 2u;
        if (enable) {
            bound->xbar_enabled[i] |= (uint8_t)muxes;
        } else {
            bound->xbar_enabled[i] &= (uint8_t)~muxes;
        }
    }
}

void XBAR_enableEPWMMux(XBAR_TripNum trip, uint32_t muxes)
{
    set_mux_enable(trip, muxes, 1);
}

void XBAR_disableEPWMMux(XBAR_TripNum trip, uint32_t muxes)
{
    set_mux_enable(trip, muxes, 0);
}

/* ---- CPUTimer & PIE Master/Group Interrupt DriverLib Shims ---- */

void CPUTimer_setPeriod(uint32_t base, uint32_t periodCount)
{
    int t = timer_index(base);
    if (t >= 0 && setup_only()) {
        if (periodCount == 0u) {
            fail(bound, "CPUTimer periodCount must be >= 1");
            return;
        }
        bound->timers[t].period_counts = periodCount;
    }
}

void CPUTimer_setPreScaler(uint32_t base, uint16_t prescaler)
{
    int t = timer_index(base);
    if (t >= 0 && setup_only()) {
        bound->timers[t].prescaler = prescaler;
    }
}

void CPUTimer_stopTimer(uint32_t base)
{
    int t = timer_index(base);
    if (bound != NULL && t >= 0) {
        bound->timers[t].running = 0u;
    }
}

void CPUTimer_startTimer(uint32_t base)
{
    int t = timer_index(base);
    if (bound != NULL && t >= 0) {
        bound->timers[t].running = 1u;
    }
}

void CPUTimer_reloadTimerCounter(uint32_t base)
{
    (void)timer_index(base);
}

void CPUTimer_enableInterrupt(uint32_t base)
{
    int t = timer_index(base);
    if (bound != NULL && t >= 0) {
        bound->timers[t].irq_enabled = 1u;
    }
}

void CPUTimer_disableInterrupt(uint32_t base)
{
    int t = timer_index(base);
    if (bound != NULL && t >= 0) {
        bound->timers[t].irq_enabled = 0u;
    }
}

bool CPUTimer_getTimerOverflowStatus(uint32_t base)
{
    int t = timer_index(base);
    return bound != NULL && t >= 0 && bound->timers[t].overflow_flag != 0u;
}

void CPUTimer_clearOverflowFlag(uint32_t base)
{
    int t = timer_index(base);
    if (bound != NULL && t >= 0) {
        bound->timers[t].overflow_flag = 0u;
    }
}

bool Interrupt_enableMaster(void)
{
    DspSubsystem *dsp = (bound != NULL) ? bound->dsp : dsp_cpu_current();
    bool prev_disabled = (dsp != NULL) ? (dsp->pie.intm != 0u) : true;
    dsp_cpu_eint(dsp);
    return prev_disabled;
}

bool Interrupt_disableMaster(void)
{
    DspSubsystem *dsp = (bound != NULL) ? bound->dsp : dsp_cpu_current();
    bool prev_disabled = (dsp != NULL) ? (dsp->pie.intm != 0u) : true;
    dsp_cpu_dint(dsp);
    return prev_disabled;
}

void Interrupt_enablePIEGroup(uint16_t groupMask)
{
    dsp_cpu_enable_ier_active(groupMask);
}

void Interrupt_disablePIEGroup(uint16_t groupMask)
{
    dsp_cpu_disable_ier_active(groupMask);
}

static int scia_valid(uint32_t base)
{
    if (bound == NULL) return 0;
    if (base != SCIA_BASE) {
        fail(bound, "unsupported SCI base");
        return 0;
    }
    return 1;
}

void SCI_setConfig(uint32_t base, uint32_t lspclkHz, uint32_t baud, uint32_t config)
{
    (void)lspclkHz;
    (void)config;
    if (!scia_valid(base)) return;
    dsp_uart_set_baud(&bound->scia, (double)(baud > 0u ? baud : 115200u), 10u);
}

void SCI_enableModule(uint32_t base)
{
    if (!scia_valid(base)) return;
    bound->scia_enabled = 1u;
}

void SCI_disableModule(uint32_t base)
{
    if (!scia_valid(base)) return;
    bound->scia_enabled = 0u;
}

void SCI_enableFIFO(uint32_t base)
{
    (void)scia_valid(base);
}

void SCI_resetChannels(uint32_t base)
{
    if (!scia_valid(base)) return;
    DspVirtualUartCfg cfg = bound->scia.cfg;
    dsp_uart_init(&bound->scia, &cfg);
}

uint16_t SCI_getRxFIFOStatus(uint32_t base)
{
    if (!scia_valid(base) || bound->scia_enabled == 0u) return 0u;
    size_t n = dsp_uart_mcu_rx_count(&bound->scia);
    return (n > 16u) ? 16u : (uint16_t)n;
}

uint16_t SCI_getTxFIFOStatus(uint32_t base)
{
    if (!scia_valid(base) || bound->scia_enabled == 0u) return 0u;
    size_t n = bound->scia.tx_wire.count;
    return (n > 16u) ? 16u : (uint16_t)n;
}

uint16_t SCI_readCharNonBlocking(uint32_t base)
{
    if (!scia_valid(base) || bound->scia_enabled == 0u) return 0u;
    uint8_t b = 0u;
    if (!dsp_uart_mcu_read_byte(&bound->scia, &b)) return 0u;
    return (uint16_t)b;
}

void SCI_writeCharNonBlocking(uint32_t base, uint16_t data)
{
    if (!scia_valid(base) || bound->scia_enabled == 0u) return;
    (void)dsp_uart_mcu_write_byte(&bound->scia, (uint8_t)(data & 0xFFu));
}
