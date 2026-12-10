#include "reg_shadow_bridge.h"

#include <string.h>

void sim_f28004x_init_regs(SimF28004xRegBridge *bridge, SimF28004xContext *ctx)
{
    memset(bridge, 0, sizeof(*bridge));
    bridge->ctx = ctx;
    for (size_t i = 0; i < SIM_F28004X_EPWM_COUNT; ++i) {
        const SimF28004xPwm *pwm = &ctx->pwm[i];
        SimF28004xEPwmRegs *regs = &bridge->epwm[i];
        regs->TBPRD = pwm->period;
        regs->CMPA.all = (uint32_t)pwm->compare[0] << 16;
        regs->CMPB.all = (uint32_t)pwm->compare[1] << 16;
        regs->AQCTLA.all = pwm->aq[0];
        regs->AQCTLB.all = pwm->aq[1];
        regs->DBRED.all = pwm->delay[EPWM_DB_RED];
        regs->DBFED.all = pwm->delay[EPWM_DB_FED];
        regs->TZSEL.all = pwm->trip_signals;
        bridge->last_epwm[i] = *regs;
    }
    for (size_t i = 0; i < SIM_F28004X_CMPSS_COUNT; ++i) {
        const SimF28004xCmpss *cmp = &ctx->cmpss[i];
        SimF28004xCmpssRegs *regs = &bridge->cmpss[i];
        regs->DACHVALS.all = cmp->dac_code[0];
        regs->DACLVALS.all = cmp->dac_code[1];
        regs->RAMPMAXREFS = cmp->ramp_max;
        regs->RAMPDECVALS = cmp->ramp_dec;
        bridge->last_cmpss[i] = *regs;
    }
    sim_f28004x_pull_adc_regs(bridge);
}

void sim_f28004x_pull_adc_regs(SimF28004xRegBridge *bridge)
{
    SimF28004xContext *previous = sim_f28004x_bind(bridge->ctx);
    for (size_t a = 0; a < SIM_F28004X_ADC_COUNT; ++a) {
        for (size_t s = 0; s < SIM_F28004X_SOC_COUNT; ++s) {
            bridge->adc_result[a].ADCRESULT[s] =
                bridge->ctx->ready && bridge->ctx->soc_sample_window[a][s] != 0u
                ? ADC_readResult(sim_f28004x_adc_result_bases[a], (ADC_SOCNumber)s) : 0u;
        }
    }
    for (size_t i = 0; i < SIM_F28004X_EPWM_COUNT; ++i) {
        bridge->epwm[i].TZFLG.all = EPWM_getTripZoneFlagStatus(sim_f28004x_pwm_bases[i]);
    }
    sim_f28004x_bind(previous);
}

static void push_aq(uint32_t base, EPWM_ActionQualifierOutputModule output,
                    uint16_t value, uint16_t last)
{
    for (unsigned shift = 0; shift <= 10u; shift += 2u) {
        unsigned action = (value >> shift) & 3u;
        if (action != ((last >> shift) & 3u)) {
            EPWM_setActionQualifierAction(base, output, (EPWM_ActionQualifierOutput)action,
                                          (EPWM_ActionQualifierOutputEvent)shift);
        }
    }
}

static void push_pwm(uint32_t base, SimF28004xEPwmRegs *regs, const SimF28004xEPwmRegs *last)
{
    if (regs->TBPRD != last->TBPRD) {
        EPWM_setTimeBasePeriod(base, regs->TBPRD);
    }
    if (regs->CMPA.bit.CMPA != last->CMPA.bit.CMPA) {
        EPWM_setCounterCompareValue(base, EPWM_COUNTER_COMPARE_A, (uint16_t)regs->CMPA.bit.CMPA);
    }
    if (regs->CMPB.bit.CMPB != last->CMPB.bit.CMPB) {
        EPWM_setCounterCompareValue(base, EPWM_COUNTER_COMPARE_B, (uint16_t)regs->CMPB.bit.CMPB);
    }
    if (regs->DBRED.all != last->DBRED.all) {
        EPWM_setRisingEdgeDelayCount(base, regs->DBRED.all);
    }
    if (regs->DBFED.all != last->DBFED.all) {
        EPWM_setFallingEdgeDelayCount(base, regs->DBFED.all);
    }
    if (regs->AQCTLA.all != last->AQCTLA.all) {
        push_aq(base, EPWM_AQ_OUTPUT_A, regs->AQCTLA.all, last->AQCTLA.all);
    }
    if (regs->AQCTLB.all != last->AQCTLB.all) {
        push_aq(base, EPWM_AQ_OUTPUT_B, regs->AQCTLB.all, last->AQCTLB.all);
    }
    if (regs->TZSEL.all != last->TZSEL.all) {
        EPWM_disableTripZoneSignals(base, (uint16_t)(last->TZSEL.all & ~regs->TZSEL.all));
        EPWM_enableTripZoneSignals(base, (uint16_t)(regs->TZSEL.all & ~last->TZSEL.all));
    }
    if (regs->TZCLR.all != 0u) {
        EPWM_clearTripZoneFlag(base, regs->TZCLR.all);
        regs->TZCLR.all = 0u;
    }
    if (regs->TZFRC.all != 0u) {
        EPWM_forceTripZoneEvent(base, regs->TZFRC.all);
        regs->TZFRC.all = 0u;
    }
}

static void push_cmpss(uint32_t base, const SimF28004xCmpssRegs *regs, const SimF28004xCmpssRegs *last)
{
    if (regs->DACHVALS.all != last->DACHVALS.all) {
        CMPSS_setDACValueHigh(base, regs->DACHVALS.all);
    }
    if (regs->DACLVALS.all != last->DACLVALS.all) {
        CMPSS_setDACValueLow(base, regs->DACLVALS.all);
    }
    if (regs->RAMPMAXREFS != last->RAMPMAXREFS) {
        CMPSS_setMaxRampValue(base, regs->RAMPMAXREFS);
    }
    if (regs->RAMPDECVALS != last->RAMPDECVALS) {
        CMPSS_setRampDecValue(base, regs->RAMPDECVALS);
    }
}

void sim_f28004x_push_regs_to_dsp(SimF28004xRegBridge *bridge)
{
    SimF28004xContext *previous = sim_f28004x_bind(bridge->ctx);
    for (size_t i = 0; i < SIM_F28004X_EPWM_COUNT; ++i) {
        push_pwm(sim_f28004x_pwm_bases[i], &bridge->epwm[i], &bridge->last_epwm[i]);
        bridge->last_epwm[i] = bridge->epwm[i];
    }
    for (size_t i = 0; i < SIM_F28004X_CMPSS_COUNT; ++i) {
        push_cmpss(sim_f28004x_cmpss_bases[i], &bridge->cmpss[i], &bridge->last_cmpss[i]);
        bridge->last_cmpss[i] = bridge->cmpss[i];
    }
    sim_f28004x_bind(previous);
}
