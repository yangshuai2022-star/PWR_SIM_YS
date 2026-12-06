#ifndef F28004X_BUCK_ISR_H
#define F28004X_BUCK_ISR_H

#include "02_user_controller.h"
#include "reg_shadow_bridge.h"

enum {
    BUCK_VOUT_SPAN_V = 24,
    BUCK_IL_SPAN_A = 20,
    BUCK_NORMAL_TRIP_CODE = 3686,
    BUCK_SOFT_START_SAMPLES = 200
};

typedef struct {
    USER_CTRL_STATE_T compensator;
    uint32_t samples;
    uint16_t trip_code;
} BuckControl;

typedef struct {
    BuckControl control;
    SimF28004xRegBridge regs;
} BuckShadowControl;

void buck_control_init(BuckControl *control, uint16_t trip_code);
bool buck_current_trip(const BuckControl *control, uint16_t raw_current);
uint16_t buck_control_compare(BuckControl *control, uint16_t raw_vout, uint16_t tbprd);
__interrupt void buck_ctrl_isr(void);
void buck_driverlib_callback(void *user);
void buck_shadow_callback(void *user);

#endif
