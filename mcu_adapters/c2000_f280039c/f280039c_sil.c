#include "f280039c_sil.h"

#include <math.h>
#include <string.h>

static int fail(SimF280039cContext *ctx, SimF280039cError error)
{
    if (ctx != NULL && ctx->error == SIM_F280039C_OK) {
        ctx->error = error;
    }
    return 0;
}

static int pwm_index(uint32_t base, uint32_t *index)
{
    if (base < SIM_F280039C_EPWM1_BASE || base > SIM_F280039C_EPWM8_BASE ||
        ((base - SIM_F280039C_EPWM1_BASE) & 0xffu) != 0u) {
        return 0;
    }
    *index = (base - SIM_F280039C_EPWM1_BASE) >> 8u;
    return 1;
}

static int adc_index(uint32_t base, uint32_t *index)
{
    static const uint32_t bases[] = {
        SIM_F280039C_ADCA_BASE, SIM_F280039C_ADCB_BASE, SIM_F280039C_ADCC_BASE
    };
    for (uint32_t i = 0u; i < 3u; ++i) {
        if (base == bases[i]) {
            *index = i;
            return 1;
        }
    }
    return 0;
}

static int result_index(uint32_t base, uint32_t *index)
{
    static const uint32_t bases[] = {
        SIM_F280039C_ADCARESULT_BASE, SIM_F280039C_ADCBRESULT_BASE,
        SIM_F280039C_ADCCRESULT_BASE
    };
    for (uint32_t i = 0u; i < 3u; ++i) {
        if (base == bases[i]) {
            *index = i;
            return 1;
        }
    }
    return 0;
}

static int timer_index(uint32_t base, uint32_t *index)
{
    static const uint32_t bases[] = {
        SIM_F280039C_CPUTIMER0_BASE,
        SIM_F280039C_CPUTIMER1_BASE,
        SIM_F280039C_CPUTIMER2_BASE
    };
    for (uint32_t i = 0u; i < 3u; ++i) {
        if (base == bases[i]) {
            *index = i;
            return 1;
        }
    }
    return 0;
}

static uint32_t epwm_soca_trigger(uint32_t pwm_index_value)
{
    return 5u + 2u * pwm_index_value;
}

static double compare_to_duty(const SimF280039cContext *ctx, uint32_t compare)
{
    return 1.0 - (double)compare / (double)ctx->route.period_counts;
}

static int resources_available(const SimF280039cContext *ctx)
{
    return !ctx->dsp->mods[ctx->native_pwm].configured &&
           !ctx->dsp->adc_socs[ctx->native_soc].configured &&
           !ctx->dsp->adc_ints[ctx->native_int].bound;
}

static void adc_isr(DspSubsystem *dsp, uint32_t int_id, double time_s, void *user)
{
    SimF280039cContext *ctx = user;
    (void)time_s;
    if (int_id != ctx->native_int || ctx->irq_flag != 0u) {
        return;
    }
    ctx->irq_flag = 1u;
    if (ctx->route.isr_exec_delay_s > 0.0 && dsp->active_slot_idx < 0) {
        fail(ctx, SIM_F280039C_ERROR_NATIVE_CONFIG);
        return;
    }
    ctx->isr(ctx->isr_user);
}

static void timer_isr_entry(DspSubsystem *dsp, uint32_t timer_id, double time_s, void *user)
{
    SimF280039cContext *ctx = user;
    (void)dsp;
    (void)time_s;
    if (ctx == NULL || timer_id >= 3u || ctx->timer_isr[timer_id] == NULL) {
        return;
    }
    ctx->timer_isr[timer_id](ctx->timer_user[timer_id]);
}

void sim_f280039c_init(SimF280039cContext *ctx, DspSubsystem *dsp)
{
    if (ctx == NULL) {
        return;
    }
    memset(ctx, 0, sizeof(*ctx));
    ctx->dsp = dsp;
    ctx->sysclk_hz = 120e6;
}

SimF280039cPwmAdcRoute sim_f280039c_default_epwm5_adcb_route(void)
{
    SimF280039cPwmAdcRoute route;
    memset(&route, 0, sizeof(route));
    route.pwm_base = SIM_F280039C_EPWM5_BASE;
    route.adc_base = SIM_F280039C_ADCB_BASE;
    route.result_base = SIM_F280039C_ADCBRESULT_BASE;
    route.trigger = SIM_F280039C_TRIGGER_EPWM5_SOCA;
    route.period_counts = 500u;
    route.compare_a_counts = 375u;
    route.adc_soc = 0u;
    route.adc_channel = 0u;
    route.adc_int = SIM_F280039C_ADCINT1;
    route.sample_window_cycles = 12u;
    route.signal_id = 0u;
    route.conversion_delay_s = 250e-9;
    route.adc_vref_v = 3.3;
    return route;
}

int sim_f280039c_configure_route(SimF280039cContext *ctx,
                                 const SimF280039cPwmAdcRoute *route,
                                 SimF280039cIsr isr, void *isr_user)
{
    uint32_t pwm;
    uint32_t adc;
    uint32_t result;
    if (ctx == NULL || route == NULL || isr == NULL || ctx->dsp == NULL) {
        return fail(ctx, SIM_F280039C_ERROR_ARGUMENT);
    }
    if (ctx->configured != 0u || ctx->ready != 0u || ctx->dsp->eq != NULL) {
        return fail(ctx, SIM_F280039C_ERROR_PHASE);
    }
    if (!isfinite(ctx->sysclk_hz) || ctx->sysclk_hz <= 0.0 || ctx->sysclk_hz > 120e6 ||
        !isfinite(ctx->dsp->clk_hz) || ctx->dsp->clk_hz <= 0.0 ||
        ctx->dsp->clk_hz > ctx->sysclk_hz) {
        return fail(ctx, SIM_F280039C_ERROR_CLOCK);
    }
    if (!pwm_index(route->pwm_base, &pwm)) {
        return fail(ctx, SIM_F280039C_ERROR_PWM_BASE);
    }
    if (!adc_index(route->adc_base, &adc)) {
        return fail(ctx, SIM_F280039C_ERROR_ADC_BASE);
    }
    if (!result_index(route->result_base, &result) || result != adc) {
        return fail(ctx, SIM_F280039C_ERROR_RESULT_BASE);
    }
    if (route->trigger != epwm_soca_trigger(pwm)) {
        return fail(ctx, SIM_F280039C_ERROR_TRIGGER);
    }
    if (route->period_counts < 2u || route->period_counts > UINT16_MAX ||
        route->compare_a_counts > route->period_counts ||
        route->red_counts > 16383u || route->fed_counts > 16383u ||
        route->adc_soc >= 16u || route->adc_channel >= 16u ||
        route->adc_int != SIM_F280039C_ADCINT1 ||
        route->sample_window_cycles < 1u || route->sample_window_cycles > 512u ||
        route->signal_id >= DSP_MAX_SIGNALS || !isfinite(route->conversion_delay_s) ||
        route->conversion_delay_s < 0.0 || !isfinite(route->isr_exec_delay_s) ||
        route->isr_exec_delay_s < 0.0 || !isfinite(route->adc_vref_v) ||
        route->adc_vref_v <= 0.0) {
        return fail(ctx, SIM_F280039C_ERROR_ARGUMENT);
    }
    ctx->route = *route;
    ctx->isr = isr;
    ctx->isr_user = isr_user;
    ctx->native_pwm = pwm;
    ctx->native_soc = route->adc_soc;
    ctx->native_int = 0u;
    if (!resources_available(ctx)) {
        return fail(ctx, SIM_F280039C_ERROR_RESOURCE);
    }
    ctx->configured = 1u;
    return 1;
}

int sim_f280039c_apply(SimF280039cContext *ctx)
{
    if (ctx == NULL || ctx->configured == 0u || ctx->ready != 0u ||
        ctx->error != SIM_F280039C_OK || ctx->dsp->eq != NULL) {
        return fail(ctx, SIM_F280039C_ERROR_PHASE);
    }
    if (!isfinite(ctx->dsp->clk_hz) || ctx->dsp->clk_hz <= 0.0 ||
        ctx->dsp->clk_hz > ctx->sysclk_hz) {
        return fail(ctx, SIM_F280039C_ERROR_CLOCK);
    }
    if (!resources_available(ctx)) {
        return fail(ctx, SIM_F280039C_ERROR_RESOURCE);
    }
    DspPwmConfig pwm = dsp_pwm_default_config();
    pwm.count_mode = DSP_COUNT_UP_DOWN;
    pwm.load_mode = DSP_LOAD_ZERO;
    pwm.db_mode = DSP_DB_AHC;
    pwm.max_pwm_count = ctx->route.period_counts;
    pwm.red_counts = ctx->route.red_counts;
    pwm.fed_counts = ctx->route.fed_counts;
    pwm.min_duty = 0.0;
    pwm.max_duty = 1.0;
    pwm.init_pcmd = compare_to_duty(ctx, ctx->route.compare_a_counts);
    pwm.soca.src = DSP_SOC_SRC_PRD;
    pwm.soca.prescale = 1u;
    pwm.socb.src = DSP_SOC_SRC_NONE;

    DspAdcSocConfig adc = dsp_adc_soc_default_config();
    adc.trig_type = DSP_ADC_TRIG_MOD_SOCA;
    adc.trig_id = ctx->native_pwm;
    adc.sig_id = ctx->route.signal_id;
    adc.acq_time_s = (double)ctx->route.sample_window_cycles / ctx->sysclk_hz;
    adc.conv_delay_s = ctx->route.conversion_delay_s;
    adc.v_ref_v = ctx->route.adc_vref_v;
    adc.adc_bits = 12;
    adc.phys_span = ctx->route.adc_vref_v;
    adc.zero_pu = 0.0;
    adc.input_is_phys = 0;

    if (!dsp_pwm_config(ctx->dsp, ctx->native_pwm, &pwm) ||
        !dsp_adc_config_soc(ctx->dsp, ctx->native_soc, &adc) ||
        !dsp_adc_bind_int(ctx->dsp, ctx->native_int, ctx->native_soc,
                          ctx->route.isr_exec_delay_s, adc_isr, ctx)) {
        return fail(ctx, SIM_F280039C_ERROR_NATIVE_CONFIG);
    }
    ctx->ready = 1u;
    return 1;
}

int sim_f280039c_enable_pie_preemption(SimF280039cContext *ctx,
                                       int enable, int auto_nest_eint,
                                       uint8_t adc_pie_priority,
                                       uint16_t adc_ier_bit)
{
    if (ctx == NULL || ctx->dsp == NULL) {
        return fail(ctx, SIM_F280039C_ERROR_ARGUMENT);
    }
    if (ctx->ready == 0u || ctx->error != SIM_F280039C_OK || ctx->dsp->eq != NULL) {
        return fail(ctx, SIM_F280039C_ERROR_PHASE);
    }
    dsp_pie_enable(ctx->dsp, enable, auto_nest_eint);
    if (!dsp_adc_set_int_priority(ctx->dsp, ctx->native_int, adc_pie_priority,
                                  adc_ier_bit != 0u ? adc_ier_bit : DSP_PIE_M_INT1)) {
        return fail(ctx, SIM_F280039C_ERROR_NATIVE_CONFIG);
    }
    return 1;
}

int sim_f280039c_configure_timer_isr(SimF280039cContext *ctx,
                                     const SimF280039cTimerIsrConfig *cfg,
                                     SimF280039cIsr isr, void *isr_user)
{
    uint32_t t_idx = 0u;
    if (ctx == NULL || cfg == NULL || isr == NULL || ctx->dsp == NULL) {
        return fail(ctx, SIM_F280039C_ERROR_ARGUMENT);
    }
    if (ctx->ready == 0u || ctx->error != SIM_F280039C_OK || ctx->dsp->eq != NULL) {
        return fail(ctx, SIM_F280039C_ERROR_PHASE);
    }
    if (!timer_index(cfg->timer_base, &t_idx)) {
        return fail(ctx, SIM_F280039C_ERROR_TIMER_BASE);
    }
    if (cfg->period_counts == 0u || !isfinite(cfg->isr_exec_delay_s) ||
        cfg->isr_exec_delay_s < 0.0) {
        return fail(ctx, SIM_F280039C_ERROR_ARGUMENT);
    }
    if (ctx->timer_configured[t_idx] != 0u || ctx->dsp->timers[t_idx].configured) {
        return fail(ctx, SIM_F280039C_ERROR_RESOURCE);
    }
    double period_s = ((double)cfg->period_counts + 1.0) *
                      ((double)cfg->prescaler_counts + 1.0) / ctx->sysclk_hz;
    ctx->timer_isr[t_idx] = isr;
    ctx->timer_user[t_idx] = isr_user;
    if (!dsp_timer_config(ctx->dsp, t_idx, period_s, cfg->isr_exec_delay_s,
                          timer_isr_entry, ctx)) {
        return fail(ctx, SIM_F280039C_ERROR_NATIVE_CONFIG);
    }
    uint16_t default_ier = (t_idx == 0u) ? DSP_PIE_M_INT1
                         : (t_idx == 1u) ? DSP_PIE_M_INT13 : DSP_PIE_M_INT14;
    if (!dsp_timer_set_priority(ctx->dsp, t_idx, cfg->pie_priority,
                                cfg->ier_bit != 0u ? cfg->ier_bit : default_ier)) {
        return fail(ctx, SIM_F280039C_ERROR_NATIVE_CONFIG);
    }
    ctx->timer_configured[t_idx] = 1u;
    return 1;
}

SimF280039cCmpssTrip sim_f280039c_default_cmpss1_trip(void)
{
    SimF280039cCmpssTrip trip;
    memset(&trip, 0, sizeof(trip));
    trip.cmpss_base = SIM_F280039C_CMPSS1_BASE;
    trip.pwm_base = SIM_F280039C_EPWM5_BASE;
    trip.xbar_trip = SIM_F280039C_XBAR_TRIP4;
    trip.xbar_mux = SIM_F280039C_XBAR_MUX0;
    trip.digital_compare_event = SIM_F280039C_DCAEVT1;
    trip.positive_signal_id = 1u;
    trip.dac_code = 2048u;
    trip.dac_vref_v = 3.3;
    trip.hysteresis_v = 0.0;
    trip.propagation_delay_s = 35e-9;
    trip.route_enabled = 1u;
    return trip;
}

int sim_f280039c_configure_cmpss_trip(SimF280039cContext *ctx,
                                      const SimF280039cCmpssTrip *trip)
{
    size_t rule_index;
    if (ctx == NULL || trip == NULL || ctx->ready == 0u || ctx->trip_ready != 0u ||
        ctx->error != SIM_F280039C_OK || ctx->dsp->eq != NULL) {
        return fail(ctx, SIM_F280039C_ERROR_PHASE);
    }
    if (trip->cmpss_base != SIM_F280039C_CMPSS1_BASE ||
        trip->pwm_base != ctx->route.pwm_base ||
        trip->xbar_trip != SIM_F280039C_XBAR_TRIP4 ||
        trip->xbar_mux != SIM_F280039C_XBAR_MUX0 ||
        trip->digital_compare_event != SIM_F280039C_DCAEVT1 ||
        trip->positive_signal_id >= DSP_MAX_SIGNALS || trip->dac_code > 4095u ||
        !isfinite(trip->dac_vref_v) || trip->dac_vref_v <= 0.0 ||
        !isfinite(trip->hysteresis_v) || trip->hysteresis_v < 0.0 ||
        !isfinite(trip->propagation_delay_s) || trip->propagation_delay_s < 0.0 ||
        trip->route_enabled > 1u) {
        return fail(ctx, SIM_F280039C_ERROR_TRIP_CONFIG);
    }
    if (ctx->dsp->dacs[0].configured || ctx->dsp->comps[0].configured ||
        (trip->route_enabled != 0u && ctx->dsp->num_xbar_rules >= DSP_MAX_XBAR_RULES)) {
        return fail(ctx, SIM_F280039C_ERROR_RESOURCE);
    }
    for (rule_index = 0u; rule_index < ctx->dsp->num_xbar_rules; ++rule_index) {
        const DspXbarRule *existing = &ctx->dsp->xbar_rules[rule_index];
        if (existing->comp_id == 0u || existing->mod_id == ctx->native_pwm) {
            return fail(ctx, SIM_F280039C_ERROR_RESOURCE);
        }
    }

    DspDacConfig dac = dsp_dac_default_config();
    dac.load_mode = DSP_LOAD_IMMEDIATE;
    dac.v_ref_v = trip->dac_vref_v;
    dac.phys_full_scale = trip->dac_vref_v;
    dac.init_v = ((double)trip->dac_code / 4096.0) * trip->dac_vref_v;
    DspCompConfig comp = dsp_comp_default_config();
    comp.pos_sig_id = trip->positive_signal_id;
    comp.neg_src = DSP_COMP_NEG_DAC;
    comp.neg_id = 0u;
    comp.v_hyst_v = trip->hysteresis_v;
    comp.prop_delay_s = trip->propagation_delay_s;
    comp.leb_s = 0.0;
    comp.bind_leb_mod_id = -1;
    comp.invert = 0;
    if (!dsp_dac_config(ctx->dsp, 0u, &dac) || !dsp_comp_config(ctx->dsp, 0u, &comp)) {
        return fail(ctx, SIM_F280039C_ERROR_NATIVE_CONFIG);
    }
    if (trip->route_enabled != 0u) {
        const DspXbarRule rule = {
            0u, ctx->native_pwm, DSP_XBAR_LEVEL_HIGH, DSP_ACT_POST_DB_OST_OFF
        };
        if (!dsp_xbar_bind(ctx->dsp, &rule)) {
            return fail(ctx, SIM_F280039C_ERROR_NATIVE_CONFIG);
        }
    }
    ctx->trip_route_enabled = trip->route_enabled;
    ctx->trip_ready = 1u;
    return 1;
}

int sim_f280039c_clear_trip(SimF280039cContext *ctx, uint32_t pwm_base)
{
    if (ctx == NULL || ctx->ready == 0u || ctx->trip_route_enabled == 0u ||
        ctx->error != SIM_F280039C_OK ||
        (ctx->dsp->in_isr && ctx->dsp->active_exec_delay_s > 0.0)) {
        /* The comparator check and latch clear must occur in the same event. */
        return fail(ctx, SIM_F280039C_ERROR_PHASE);
    }
    if (pwm_base != ctx->route.pwm_base) {
        return fail(ctx, SIM_F280039C_ERROR_PWM_BASE);
    }
    if (dsp_comp_get_out(ctx->dsp, 0u)) {
        return fail(ctx, SIM_F280039C_ERROR_TRIP_ACTIVE);
    }
    dsp_tz_clear_ost(ctx->dsp, ctx->native_pwm);
    return 1;
}

int sim_f280039c_set_compare_a(SimF280039cContext *ctx, uint32_t pwm_base,
                               uint32_t compare_counts)
{
    if (ctx == NULL || ctx->ready == 0u || ctx->error != SIM_F280039C_OK) {
        return fail(ctx, SIM_F280039C_ERROR_PHASE);
    }
    if (pwm_base != ctx->route.pwm_base) {
        return fail(ctx, SIM_F280039C_ERROR_PWM_BASE);
    }
    if (compare_counts > ctx->route.period_counts) {
        return fail(ctx, SIM_F280039C_ERROR_ARGUMENT);
    }
    if (ctx->dsp->in_isr && ctx->dsp->active_exec_delay_s > 0.0) {
        int slot = ctx->dsp->active_slot_idx;
        if (slot < 0 || slot >= DSP_MAX_PENDING_COMMITS ||
            ctx->dsp->commit_pool[slot].count >= DSP_MAX_ISR_WRITES) {
            return fail(ctx, SIM_F280039C_ERROR_NATIVE_CONFIG);
        }
    }
    dsp_pwm_set_pcmd(ctx->dsp, ctx->native_pwm, compare_to_duty(ctx, compare_counts));
    return 1;
}

int sim_f280039c_read_result(SimF280039cContext *ctx, uint32_t result_base,
                             uint32_t adc_soc, uint16_t *result)
{
    if (ctx == NULL || result == NULL || ctx->ready == 0u ||
        ctx->error != SIM_F280039C_OK) {
        return fail(ctx, SIM_F280039C_ERROR_PHASE);
    }
    if (result_base != ctx->route.result_base) {
        return fail(ctx, SIM_F280039C_ERROR_RESULT_BASE);
    }
    if (adc_soc != ctx->route.adc_soc || !dsp_adc_is_valid(ctx->dsp, ctx->native_soc)) {
        return fail(ctx, SIM_F280039C_ERROR_ARGUMENT);
    }
    *result = dsp_adc_read_raw(ctx->dsp, ctx->native_soc);
    return 1;
}

int sim_f280039c_clear_adc_interrupt(SimF280039cContext *ctx, uint32_t adc_base,
                                     uint32_t adc_int)
{
    if (ctx == NULL || ctx->ready == 0u || ctx->error != SIM_F280039C_OK) {
        return fail(ctx, SIM_F280039C_ERROR_PHASE);
    }
    if (adc_base != ctx->route.adc_base || adc_int != ctx->route.adc_int) {
        return fail(ctx, SIM_F280039C_ERROR_IRQ_STATE);
    }
    ctx->irq_flag = 0u;
    return 1;
}

SimF280039cError sim_f280039c_error(const SimF280039cContext *ctx)
{
    return ctx != NULL ? ctx->error : SIM_F280039C_ERROR_ARGUMENT;
}

const char *sim_f280039c_error_string(SimF280039cError error)
{
    static const char *const messages[] = {
        "ok", "invalid argument", "invalid configuration phase", "invalid SYSCLK",
        "unsupported ePWM base", "unsupported ADC base", "mismatched ADC result base",
        "trigger does not belong to ePWM SOCA", "native resource is occupied",
        "native DSP configuration rejected", "invalid ADC interrupt acknowledgement",
        "unsupported CMPSS/XBAR trip configuration", "CMPSS trip input is still active",
        "unsupported CPU timer base"
    };
    return (unsigned)error < sizeof(messages) / sizeof(messages[0]) ? messages[error] : "unknown error";
}
