#ifndef SIM_YS_SIL_TASKS_H
#define SIM_YS_SIL_TASKS_H
#include <stdint.h>

typedef struct {
    const char *name;
    uint64_t period_ns, phase_ns;
    unsigned priority;
    uint64_t cost_ns, deadline_ns;
} SilTaskSpec;

typedef struct {
    uint64_t calls, first_ns, last_ns, releases, late;
} SilTaskStats;
#endif
