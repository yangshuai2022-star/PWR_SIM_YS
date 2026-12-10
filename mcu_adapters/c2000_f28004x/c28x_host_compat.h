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
