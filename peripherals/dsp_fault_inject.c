#include "dsp_fault_inject.h"

#include "dsp_subsystem.h"

#include <float.h>
#include <math.h>

static int valid_window(const DspFaultWindow *window)
{
    return isfinite(window->t_start_s) && isfinite(window->t_stop_s) &&
           window->t_start_s >= 0.0 && window->t_stop_s >= window->t_start_s;
}

static int in_window(const DspFaultWindow *window, double t_s)
{
    return t_s >= window->t_start_s && t_s <= window->t_stop_s;
}

static uint32_t isr_index(DspFaultIsrSource source, uint32_t id)
{
    return source == DSP_FAULT_ADC_INT ? id : DSP_MAX_ADC_INTS + id;
}

int dsp_fault_inject_isr_jitter(DspSubsystem *dsp, DspFaultIsrSource source,
                                uint32_t id, const DspIsrJitterFault *fault)
{
    if (dsp == NULL || dsp->eq != NULL ||
        !((source == DSP_FAULT_ADC_INT && id < DSP_MAX_ADC_INTS) ||
          (source == DSP_FAULT_TIMER_ISR && id < DSP_MAX_TIMERS))) {
        return 0;
    }
    uint32_t index = isr_index(source, id);
    uint32_t bit = UINT32_C(1) << index;
    if (fault != NULL) {
        if (!valid_window(&fault->window) ||
            !isfinite(fault->extra_delay_s) || fault->extra_delay_s < 0.0 ||
            !isfinite(fault->jitter_amplitude_s) || fault->jitter_amplitude_s < 0.0 ||
            !isfinite(fault->extra_delay_s + fault->jitter_amplitude_s) ||
            !isfinite(fault->jitter_period_s) || fault->jitter_period_s < 0.0 ||
            (fault->jitter_amplitude_s > 0.0 && fault->jitter_period_s == 0.0)) {
            return 0;
        }
        if (fault->extra_delay_s > 0.0 || fault->jitter_amplitude_s > 0.0) {
            dsp->fault_config.isr[index] = *fault;
            dsp->fault_config.isr_mask |= bit;
            return 1;
        }
    }
    dsp->fault_config.isr_mask &= ~bit;
    return 1;
}

int dsp_fault_inject_adc(DspSubsystem *dsp, uint32_t soc_id, const DspAdcFault *fault)
{
    if (dsp == NULL || dsp->eq != NULL || soc_id >= DSP_MAX_ADC_SOC) {
        return 0;
    }
    uint32_t bit = UINT32_C(1) << soc_id;
    if (fault != NULL) {
        if (!valid_window(&fault->window) || !isfinite(fault->offset_counts) ||
            !isfinite(fault->offset_phys) || !isfinite(fault->noise_counts) ||
            fault->noise_counts < 0.0 ||
            !isfinite(fabs(fault->offset_counts) + fault->noise_counts)) {
            return 0;
        }
        if (fault->stuck_enabled || fault->offset_counts != 0.0 ||
            fault->offset_phys != 0.0 || fault->noise_counts != 0.0) {
            dsp->fault_config.adc[soc_id] = *fault;
            dsp->fault_config.adc_mask |= bit;
            return 1;
        }
    }
    dsp->fault_config.adc_mask &= ~bit;
    return 1;
}

int dsp_fault_inject_drop_pulse(DspSubsystem *dsp, uint32_t mod_id,
                                 const DspFaultWindow *window)
{
    if (dsp == NULL || dsp->eq != NULL || mod_id >= DSP_MAX_MODULATORS) {
        return 0;
    }
    uint32_t bit = UINT32_C(1) << mod_id;
    if (window == NULL) {
        dsp->fault_config.drop_pulse_mask &= ~bit;
        return 1;
    }
    if (!valid_window(window) || window->t_stop_s == window->t_start_s) {
        return 0;
    }
    dsp->fault_config.drop_pulse[mod_id] = *window;
    dsp->fault_config.drop_pulse_mask |= bit;
    return 1;
}

double dsp_fault_isr_extra_delay(DspSubsystem *dsp, DspFaultIsrSource source,
                                 uint32_t id, double t_s)
{
    uint32_t index = isr_index(source, id);
    uint32_t bit = UINT32_C(1) << index;
    const DspIsrJitterFault *fault = &dsp->fault_config.isr[index];
    if (!(dsp->fault_config.isr_mask & bit) || !in_window(&fault->window, t_s)) {
        return 0.0;
    }

    double delay = fault->extra_delay_s;
    if (fault->jitter_amplitude_s > 0.0) {
        double phase = fmod(t_s - fault->window.t_start_s, fault->jitter_period_s);
        delay += (phase / fault->jitter_period_s) * fault->jitter_amplitude_s;
    }
    if (!(dsp->fault_state.isr_traced & bit)) {
        dsp->fault_state.isr_traced |= bit;
        dsp_event_trace_custom(dsp, DSP_TRACE_CUSTOM, id, delay,
                                fault->extra_delay_s + fault->jitter_amplitude_s,
                                source == DSP_FAULT_ADC_INT ? "fault_adc_isr_jitter"
                                                            : "fault_timer_jitter");
    }
    return delay;
}

static void publish_adc_code(DspAdcSocState *soc, uint16_t code, uint32_t full_scale)
{
    soc->raw_code = code;
    soc->pu = (double)code / (double)full_scale;
    soc->phys = (soc->pu - soc->cfg.zero_pu) * soc->cfg.phys_span;
    soc->seq++;
    soc->valid = 1;
}

int dsp_fault_adc_convert(DspSubsystem *dsp, uint32_t soc_id, double t_s)
{
    DspAdcSocState *soc = &dsp->adc_socs[soc_id];
    const DspAdcSocConfig *cfg = &soc->cfg;
    const DspAdcFault *fault = &dsp->fault_config.adc[soc_id];
    if (!in_window(&fault->window, t_s)) {
        dsp_adc_quantize_soc(soc, soc->held_v);
        return 0;
    }

    uint32_t bit = UINT32_C(1) << soc_id;
    uint32_t full_scale = UINT32_C(1) << (unsigned)cfg->adc_bits;
    uint32_t max_code = full_scale - 1u;
    double offset_counts = fault->offset_counts + (fault->offset_phys / cfg->phys_span) * full_scale;
    if (!(dsp->fault_state.adc_traced & bit)) {
        dsp->fault_state.adc_traced |= bit;
        dsp_event_trace_custom(dsp, DSP_TRACE_CUSTOM, soc_id,
                                fault->stuck_enabled ? (double)fault->stuck_raw_code
                                                     : offset_counts,
                                fault->stuck_enabled ? (double)max_code : fault->noise_counts,
                                fault->stuck_enabled ? "fault_adc_stuck" : "fault_adc_offset_noise");
    }
    if (fault->stuck_enabled) {
        uint32_t code = fault->stuck_raw_code;
        publish_adc_code(soc, (uint16_t)(code < full_scale ? code : max_code), full_scale);
        return 1;
    }
    if (!isfinite(soc->held_v)) {
        return 0;
    }

    /* Apply count offsets before floor/clamp so a whole-LSB offset stays exact. */
    double counts = offset_counts + ((soc->seq & 1u) ? -fault->noise_counts : fault->noise_counts);
    double span = cfg->input_is_phys ? cfg->phys_span : cfg->v_ref_v;
    double pu = soc->held_v / span + (cfg->input_is_phys ? cfg->zero_pu : 0.0);
    double raw = floor(pu * full_scale + counts);
    if (!isnan(raw)) {
        double input = soc->held_v + (counts / full_scale) * span;
        soc->held_v = isinf(input) ? copysign(DBL_MAX, input) : input;
        raw = raw < 0.0 ? 0.0 : raw;
        raw = raw > (double)max_code ? (double)max_code : raw;
        publish_adc_code(soc, (uint16_t)raw, full_scale);
    }
    return 0;
}
