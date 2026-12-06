#include "counter.h"

#include <stddef.h>

int sim_counter_init(SimCounter *st,
                     uint64_t modulus,
                     uint32_t initial_count,
                     int clk0) {
    if (st == NULL || modulus == 0u ||
        modulus > (uint64_t)UINT32_MAX + 1u || initial_count >= modulus) {
        return -1;
    }

    st->count = initial_count;
    st->max_count = (uint32_t)(modulus - 1u);
    st->prev_clk = clk0 != 0;
    return 0;
}

uint32_t sim_counter_step(SimCounter *st,
                          int clk,
                          int enable,
                          int count_down,
                          int async_clear,
                          int *wrap_out) {
    if (wrap_out != NULL) {
        *wrap_out = 0;
    }
    if (st == NULL) {
        return 0u;
    }

    int clk_high = clk != 0;
    int rising = !st->prev_clk && clk_high;
    st->prev_clk = clk_high;

    int wrapped = 0;
    if (async_clear) {
        st->count = 0u;
    } else if (enable && rising) {
        if (count_down) {
            wrapped = st->count == 0u;
            st->count = wrapped ? st->max_count : st->count - 1u;
        } else {
            wrapped = st->count == st->max_count;
            st->count = wrapped ? 0u : st->count + 1u;
        }
    }

    if (wrap_out != NULL) {
        *wrap_out = wrapped;
    }
    return st->count;
}
