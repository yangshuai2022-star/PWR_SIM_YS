#ifndef BUCK_VMC_CTRL_H
#define BUCK_VMC_CTRL_H

/* Controller source: "tustin" */

#include <stdint.h>

#ifndef POWER_CTRL_FLOAT32_T_DEFINED
typedef float float32_t;
#define POWER_CTRL_FLOAT32_T_DEFINED
#endif

#define BUCK_VMC_CTRL_FS_HZ (1.000000000e+05F)
#define BUCK_VMC_CTRL_SECTIONS (1U)

#define BUCK_VMC_CTRL_S1_B0 (9.292158683e-02F)
#define BUCK_VMC_CTRL_S1_B1 (-1.650579357e-01F)
#define BUCK_VMC_CTRL_S1_B2 (7.315602006e-02F)
#define BUCK_VMC_CTRL_S1_A1 (-1.182626938e+00F)
#define BUCK_VMC_CTRL_S1_A2 (1.826269380e-01F)

typedef struct { float32_t d1; float32_t d2; } BUCK_VMC_CTRL_SECTION_T;
typedef struct { BUCK_VMC_CTRL_SECTION_T section[BUCK_VMC_CTRL_SECTIONS]; } BUCK_VMC_CTRL_STATE_T;

static inline void BUCK_VMC_CTRL_Reset(BUCK_VMC_CTRL_STATE_T *state)
{
    uint32_t i;
    if (state == (void *)0) { return; }
    for (i = 0U; i < BUCK_VMC_CTRL_SECTIONS; ++i)
    {
        state->section[i].d1 = 0.0F;
        state->section[i].d2 = 0.0F;
    }
}

/* DF2T/SOS implementation. Coefficient signs match displayed H(z). */
static inline float32_t BUCK_VMC_CTRL_Run(BUCK_VMC_CTRL_STATE_T *state, float32_t x)
{
    float32_t y = x;
    if (state == (void *)0) { return x; }
    {
        const float32_t in = y;
        y = BUCK_VMC_CTRL_S1_B0 * in + state->section[0U].d1;
        state->section[0U].d1 = BUCK_VMC_CTRL_S1_B1 * in - BUCK_VMC_CTRL_S1_A1 * y + state->section[0U].d2;
        state->section[0U].d2 = BUCK_VMC_CTRL_S1_B2 * in - BUCK_VMC_CTRL_S1_A2 * y;
    }
    return y;
}

#endif
