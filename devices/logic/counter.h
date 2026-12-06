#ifndef SIM_DEVICES_LOGIC_COUNTER_H
#define SIM_DEVICES_LOGIC_COUNTER_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t count;
    uint32_t max_count;
    int prev_clk;
} SimCounter;

/* modulus is 1 through 2^32, initial_count is 0 through modulus - 1,
 * and clk0 is the starting clock level. Returns 0 on success or -1 for
 * an invalid range or null state, leaving existing state untouched. */
int sim_counter_init(SimCounter *st,
                     uint64_t modulus,
                     uint32_t initial_count,
                     int clk0);

/* Pass both clock levels in order after init. Nonzero inputs are asserted.
 * async_clear immediately sets the count to 0. Otherwise a rising clk with
 * enable counts down if count_down is high and up if it is low. clk is stored
 * even during clear or when disabled. Returns the current count, or 0 for null st.
 * Optional wrap_out is 1 only for modulus - 1 -> 0 (up) or 0 -> modulus - 1
 * (down) on an enabled edge, and 0 otherwise. With modulus 1, each enabled
 * edge wraps and the count stays at 0.
 * Example with SimCounter c initialized by sim_counter_init(&c, 4u, 3u, 0),
 * sim_counter_step(&c, 1, 1, 0, 0, &wrap) returns 0 and sets wrap to 1. */
uint32_t sim_counter_step(SimCounter *st,
                          int clk,
                          int enable,
                          int count_down,
                          int async_clear,
                          int *wrap_out);

#ifdef __cplusplus
}
#endif

#endif /* SIM_DEVICES_LOGIC_COUNTER_H */
