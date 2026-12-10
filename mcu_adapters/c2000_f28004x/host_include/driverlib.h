#ifndef SIM_YS_F28004X_HOST_DRIVERLIB_H
#define SIM_YS_F28004X_HOST_DRIVERLIB_H

/* Host-only include facade. Never place this directory on a target build's
 * include path. It exposes only declarations from the existing adapter. */
#if !defined(SIM_YS_HOST_BUILD) || !defined(SIM_YS_MCU_F28004X)
#error "SIM_YS host DriverLib requires an explicit host build and F28004x profile"
#endif
#if defined(__TMS320C28XX__) || defined(__TMS320C28X__) || defined(__TMS320C2000__) || defined(__C28X__)
#error "SIM_YS host DriverLib cannot be included by a C28x target build"
#endif

#include "../driverlib_shim.h"

#endif
