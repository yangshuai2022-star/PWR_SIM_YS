#ifndef SIM_F28004X_C28X_HOST_COMPAT_H
#define SIM_F28004X_C28X_HOST_COMPAT_H

/* C28x has CHAR_BIT == 16 and sizeof(uint16_t) == 1. On these hosts
 * CHAR_BIT == 8 and sizeof(uint16_t) == 2. Use explicit widths at byte
 * and serialization boundaries. Startup/PLL/Flash/CAN/DMA/MemCfg are
 * intentionally not emulated. */
#include <limits.h>
#include <math.h>
#include <stdint.h>

#if CHAR_BIT != 8
#error This header is for 8-bit-byte hosts.
#endif

typedef float float32_t;

#define __interrupt
#define EALLOW ((void)0)
#define EDIS ((void)0)
#define NOP ((void)0)
#define ERTM ((void)0)
#define DRTM ((void)0)

/* Standard C28x CPU IER interrupt group masks */
#ifndef M_INT1
#define M_INT1  0x0001U
#define M_INT2  0x0002U
#define M_INT3  0x0004U
#define M_INT4  0x0008U
#define M_INT5  0x0010U
#define M_INT6  0x0020U
#define M_INT7  0x0040U
#define M_INT8  0x0080U
#define M_INT9  0x0100U
#define M_INT10 0x0200U
#define M_INT11 0x0400U
#define M_INT12 0x0800U
#define M_INT13 0x1000U
#define M_INT14 0x2000U
#define M_DLOG  0x4000U
#define M_RTOS  0x8000U
#endif

/* Standalone fallback no-ops when included without driverlib_shim.h */
#ifndef DINT
#define DINT ((void)0)
#endif
#ifndef EINT
#define EINT ((void)0)
#endif

static inline float32_t __sinpuf32(float32_t turns)
{
    return sinf(remainderf(turns, 1.0f) * 6.2831853071795864769f);
}

static inline float32_t __cospuf32(float32_t turns)
{
    return cosf(remainderf(turns, 1.0f) * 6.2831853071795864769f);
}

static inline float32_t __divf32(float32_t numerator, float32_t denominator)
{
    return numerator / denominator;
}

/* glibc declares __sqrt(double). Do not define a competing host symbol.
 * The C28x spelling is a host-only, single-evaluation call alias. */
static inline float32_t sim_f28004x_sqrtf(float32_t value)
{
    return sqrtf(value);
}
#define __sqrt(value) sim_f28004x_sqrtf((value))

#endif
