#include "f28004x_buck_isr.h"

static BuckControl *buck_control;

void buck_control_init(BuckControl *control, uint16_t trip_code)
{
    USER_CTRL_Reset(&control->compensator);
    control->samples = 0u;
    control->trip_code = trip_code;
}

bool buck_current_trip(const BuckControl *control, uint16_t raw_current)
{
    return raw_current >= control->trip_code;
}

uint16_t buck_control_compare(BuckControl *control, uint16_t raw_vout, uint16_t tbprd)
{
    const double vout = (double)raw_vout * ((double)BUCK_VOUT_SPAN_V / 4096.0);
    if (control->samples < BUCK_SOFT_START_SAMPLES) {
        ++control->samples;
    }
    const double vref = 12.0 * ((double)control->samples / BUCK_SOFT_START_SAMPLES);
    const double duty = USER_CTRL_Run(&control->compensator, vref, vout, 0.0, 0.02, 0.90, NULL);
    return (uint16_t)((1.0 - duty) * (double)tbprd + 0.5);
}

__interrupt void buck_ctrl_isr(void)
{
    const uint16_t raw_vout = ADC_readResult(ADCARESULT_BASE, ADC_SOC_NUMBER0);
    const uint16_t raw_current = ADC_readResult(ADCCRESULT_BASE, ADC_SOC_NUMBER1);
    if (buck_current_trip(buck_control, raw_current)) {
        EALLOW;
        EPWM_forceTripZoneEvent(EPWM1_BASE, EPWM_TZ_FORCE_EVENT_OST);
        EDIS;
    } else {
        const uint16_t cmpa = buck_control_compare(buck_control, raw_vout,
                                                   EPWM_getTimeBasePeriod(EPWM1_BASE));
        EPWM_setCounterCompareValue(EPWM1_BASE, EPWM_COUNTER_COMPARE_A, cmpa);
    }
    ADC_clearInterruptStatus(ADCC_BASE, ADC_INT_NUMBER1);
    EPWM_clearEventTriggerInterruptFlag(EPWM1_BASE);
}

static __interrupt void buck_ctrl_shadow_isr(BuckShadowControl *buck)
{
    SimF28004xEPwmRegs *pwm = &buck->regs.epwm[0];
    const SimF28004xAdcResultRegs *adca = &buck->regs.adc_result[SIM_F28004X_ADC_A];
    const SimF28004xAdcResultRegs *adcc = &buck->regs.adc_result[SIM_F28004X_ADC_C];
    if (buck_current_trip(&buck->control, adcc->ADCRESULT[1])) {
        EALLOW;
        pwm->TZFRC.bit.OST = 1u;
        EDIS;
    } else {
        pwm->CMPA.bit.CMPA = buck_control_compare(&buck->control, adca->ADCRESULT[0], pwm->TBPRD);
    }
    ADC_clearInterruptStatus(ADCC_BASE, ADC_INT_NUMBER1);
}

void buck_driverlib_callback(void *user)
{
    BuckControl *previous = buck_control;
    buck_control = user;
    buck_ctrl_isr();
    buck_control = previous;
}

void buck_shadow_callback(void *user)
{
    BuckShadowControl *buck = user;
    sim_f28004x_pull_adc_regs(&buck->regs);
    buck_ctrl_shadow_isr(buck);
    sim_f28004x_push_regs_to_dsp(&buck->regs);
}
