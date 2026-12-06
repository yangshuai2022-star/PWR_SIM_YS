#ifndef SIM_F28004X_REG_SHADOW_BRIDGE_H
#define SIM_F28004X_REG_SHADOW_BRIDGE_H

#include "driverlib_shim.h"

typedef union {
    uint32_t all;
    struct { unsigned int CMPAHR : 16; unsigned int CMPA : 16; } bit;
} SimF28004xCmpA;

typedef union {
    uint32_t all;
    struct { unsigned int CMPBHR : 16; unsigned int CMPB : 16; } bit;
} SimF28004xCmpB;

typedef union {
    uint16_t all;
    struct {
        unsigned int ZRO : 2;
        unsigned int PRD : 2;
        unsigned int CAU : 2;
        unsigned int CAD : 2;
        unsigned int CBU : 2;
        unsigned int CBD : 2;
    } bit;
} SimF28004xAq;

typedef union {
    uint16_t all;
    struct { unsigned int DBRED : 14; } bit;
} SimF28004xDbRed;

typedef union {
    uint16_t all;
    struct { unsigned int DBFED : 14; } bit;
} SimF28004xDbFed;

typedef union {
    uint16_t all;
    struct { unsigned int reserved : 14; unsigned int DCAEVT1 : 1; } bit;
} SimF28004xTzSel;

typedef union {
    uint16_t all;
    struct { unsigned int INT : 1; unsigned int CBC : 1; unsigned int OST : 1; } bit;
} SimF28004xTz;

typedef struct {
    uint16_t TBPRD;
    SimF28004xCmpA CMPA;
    SimF28004xCmpB CMPB;
    SimF28004xAq AQCTLA;
    SimF28004xAq AQCTLB;
    SimF28004xDbRed DBRED;
    SimF28004xDbFed DBFED;
    SimF28004xTzSel TZSEL;
    SimF28004xTz TZFRC;
    SimF28004xTz TZCLR;
    SimF28004xTz TZFLG;
} SimF28004xEPwmRegs;

typedef struct {
    uint16_t ADCRESULT[SIM_F28004X_SOC_COUNT];
} SimF28004xAdcResultRegs;

typedef union {
    uint16_t all;
    struct { unsigned int DACVAL : 12; } bit;
} SimF28004xDacValue;

typedef struct {
    SimF28004xDacValue DACHVALS;
    SimF28004xDacValue DACLVALS;
    uint16_t RAMPMAXREFS;
    uint16_t RAMPDECVALS;
} SimF28004xCmpssRegs;

typedef struct {
    SimF28004xContext *ctx;
    SimF28004xEPwmRegs epwm[SIM_F28004X_EPWM_COUNT];
    SimF28004xAdcResultRegs adc_result[SIM_F28004X_ADC_COUNT];
    SimF28004xCmpssRegs cmpss[SIM_F28004X_CMPSS_COUNT];
    SimF28004xEPwmRegs last_epwm[SIM_F28004X_EPWM_COUNT];
    SimF28004xCmpssRegs last_cmpss[SIM_F28004X_CMPSS_COUNT];
} SimF28004xRegBridge;

#ifdef __cplusplus
extern "C" {
#endif

void sim_f28004x_init_regs(SimF28004xRegBridge *bridge, SimF28004xContext *ctx);
void sim_f28004x_pull_adc_regs(SimF28004xRegBridge *bridge);
void sim_f28004x_push_regs_to_dsp(SimF28004xRegBridge *bridge);

#ifdef __cplusplus
}
#endif

#endif
