#include "seq_logic.h"

#include <math.h>
#include <stddef.h>

void sim_sr_latch_init(SimSrLatch *st, int q0, int reset_dominant) {
    if (st == NULL) {
        return;
    }
    st->q = q0 ? 1 : 0;
    st->reset_dominant = reset_dominant ? 1 : 0;
}

int sim_sr_latch_step(SimSrLatch *st, int set, int reset) {
    if (st == NULL) {
        return 0;
    }
    int s = set ? 1 : 0;
    int r = reset ? 1 : 0;
    if (s && r) {
        st->q = st->reset_dominant ? 0 : 1;
    } else if (r) {
        st->q = 0;
    } else if (s) {
        st->q = 1;
    }
    return st->q;
}

void sim_dff_init(SimDff *st, int q0, int clk0) {
    if (st == NULL) {
        return;
    }
    st->q = q0 ? 1 : 0;
    st->prev_clk = clk0 ? 1 : 0;
}

int sim_dff_step(SimDff *st, int clk, int d, int async_set, int async_reset) {
    if (st == NULL) {
        return 0;
    }
    int c = clk ? 1 : 0;
    if (async_reset) {
        st->q = 0;
    } else if (async_set) {
        st->q = 1;
    } else if (!st->prev_clk && c) {
        st->q = d ? 1 : 0;
    }
    st->prev_clk = c;
    return st->q;
}

void sim_jkff_init(SimJkff *st, int q0, int clk0) {
    sim_dff_init(st, q0, clk0);
}

int sim_jkff_step(SimJkff *st, int clk, int j, int k, int async_set, int async_reset) {
    if (st == NULL) {
        return 0;
    }
    int d = st->q ? !k : (j != 0);
    return sim_dff_step(st, clk, d, async_set, async_reset);
}

void sim_tff_init(SimTff *st, int q0, int clk0) {
    sim_dff_init(st, q0, clk0);
}

int sim_tff_step(SimTff *st, int clk, int toggle, int async_set, int async_reset) {
    if (st == NULL) {
        return 0;
    }
    int d = st->q ^ (toggle != 0);
    return sim_dff_step(st, clk, d, async_set, async_reset);
}

void sim_d_latch_init(SimDLatch *st, int q0) {
    if (st != NULL) {
        st->q = q0 ? 1 : 0;
    }
}

int sim_d_latch_step(SimDLatch *st, int enable, int d, int async_set, int async_reset) {
    if (st == NULL) {
        return 0;
    }
    if (async_reset) {
        st->q = 0;
    } else if (async_set) {
        st->q = 1;
    } else if (enable) {
        st->q = d ? 1 : 0;
    }
    return st->q;
}

int sim_shift_register_init(SimShiftRegister *st, unsigned int width, uint32_t value0, int clk0) {
    if (st == NULL || width < 1u || width > 32u) {
        return -1;
    }
    st->value = value0 & (UINT32_MAX >> (32u - width));
    st->width = width;
    st->prev_clk = clk0 ? 1 : 0;
    return 0;
}

uint32_t sim_shift_register_step(SimShiftRegister *st, int clk, int async_reset,
                                 int load, uint32_t parallel_in, int shift_enable,
                                 SimShiftDirection direction, int serial_in) {
    if (st == NULL) {
        return 0u;
    }
    int c = clk ? 1 : 0;
    if (async_reset) {
        st->value = 0u;
    } else if (!st->prev_clk && c) {
        uint32_t mask = UINT32_MAX >> (32u - st->width);
        if (load) {
            st->value = parallel_in & mask;
        } else if (shift_enable) {
            uint32_t serial_bit = (serial_in != 0);
            if (direction == SIM_SHIFT_RIGHT) {
                st->value = (st->value >> 1u) | (serial_bit << (st->width - 1u));
            } else {
                st->value = ((st->value << 1u) | serial_bit) & mask;
            }
        }
    }
    st->prev_clk = c;
    return st->value;
}

void sim_oneshot_init(SimOneShot *st, double pulse_width_s, double t0) {
    if (st == NULL) {
        return;
    }
    st->active = 0;
    st->prev_trig = 0;
    st->pulse_width_s = (pulse_width_s > 0.0) ? pulse_width_s : 0.0;
    st->end_t_s = t0;
}

int sim_oneshot_step(SimOneShot *st,
                     double t_now,
                     int trig,
                     int retriggerable,
                     double *next_edge_t_out) {
    if (next_edge_t_out != NULL) {
        *next_edge_t_out = -1.0;
    }
    if (st == NULL) {
        return 0;
    }

    if (st->active && t_now + 1e-15 >= st->end_t_s) {
        st->active = 0;
    }

    int t = trig ? 1 : 0;
    if (!st->prev_trig && t && st->pulse_width_s > 0.0) {
        if (!st->active || retriggerable) {
            st->active = 1;
            st->end_t_s = t_now + st->pulse_width_s;
        }
    }
    st->prev_trig = t;

    if (next_edge_t_out != NULL && st->active) {
        *next_edge_t_out = st->end_t_s;
    }
    return st->active;
}

void sim_blanking_init(SimBlankingTimer *st, double blank_width_s, double t0) {
    if (st == NULL) {
        return;
    }
    st->active = 0;
    st->blank_width_s = (blank_width_s > 0.0) ? blank_width_s : 0.0;
    st->end_t_s = t0;
}

void sim_blanking_trigger(SimBlankingTimer *st, double t_now) {
    if (st == NULL || st->blank_width_s <= 0.0) {
        return;
    }
    st->active = 1;
    st->end_t_s = t_now + st->blank_width_s;
}

int sim_blanking_is_active(SimBlankingTimer *st, double t_now) {
    if (st == NULL || !st->active) {
        return 0;
    }
    if (t_now + 1e-15 >= st->end_t_s) {
        st->active = 0;
        return 0;
    }
    return 1;
}

int sim_blanking_mask(SimBlankingTimer *st, double t_now, int raw_signal) {
    if (sim_blanking_is_active(st, t_now)) {
        return 0;
    }
    return raw_signal ? 1 : 0;
}

SimDeadtimeParams sim_deadtime_default(void) {
    SimDeadtimeParams p;
    p.td_rise_s = 200e-9;
    p.td_fall_s = 200e-9;
    return p;
}

int sim_deadtime_validate(const SimDeadtimeParams *p) {
    if (p == NULL) {
        return -1;
    }
    if (!isfinite(p->td_rise_s) || p->td_rise_s < 0.0 ||
        !isfinite(p->td_fall_s) || p->td_fall_s < 0.0) {
        return -1;
    }
    return 0;
}

void sim_deadtime_init(SimDeadtimeState *st,
                       const SimDeadtimeParams *p,
                       int init_cmd,
                       double t0) {
    (void)p;
    if (st == NULL) {
        return;
    }
    int cmd = init_cmd ? 1 : 0;
    st->prev_cmd = cmd;
    st->out_hi = cmd ? 1 : 0;
    st->out_lo = cmd ? 0 : 1;
    st->pending_hi = 0;
    st->pending_lo = 0;
    st->hi_enable_t_s = t0;
    st->lo_enable_t_s = t0;
}

void sim_deadtime_step(SimDeadtimeState *st,
                       const SimDeadtimeParams *p,
                       double t_now,
                       int pwm_cmd,
                       double *next_edge_t_out) {
    if (next_edge_t_out != NULL) {
        *next_edge_t_out = -1.0;
    }
    if (st == NULL || p == NULL) {
        return;
    }

    int cmd = pwm_cmd ? 1 : 0;
    if (cmd != st->prev_cmd) {
        if (cmd == 1) {
            st->out_lo = 0;
            st->pending_lo = 0;
            if (p->td_rise_s <= 0.0) {
                st->out_hi = 1;
                st->pending_hi = 0;
            } else {
                st->out_hi = 0;
                st->pending_hi = 1;
                st->hi_enable_t_s = t_now + p->td_rise_s;
            }
        } else {
            st->out_hi = 0;
            st->pending_hi = 0;
            if (p->td_fall_s <= 0.0) {
                st->out_lo = 1;
                st->pending_lo = 0;
            } else {
                st->out_lo = 0;
                st->pending_lo = 1;
                st->lo_enable_t_s = t_now + p->td_fall_s;
            }
        }
        st->prev_cmd = cmd;
    }

    if (st->pending_hi && (t_now + 1e-15 >= st->hi_enable_t_s)) {
        st->out_lo = 0;
        st->out_hi = 1;
        st->pending_hi = 0;
    }
    if (st->pending_lo && (t_now + 1e-15 >= st->lo_enable_t_s)) {
        st->out_hi = 0;
        st->out_lo = 1;
        st->pending_lo = 0;
    }

    if (next_edge_t_out != NULL) {
        if (st->pending_hi) {
            *next_edge_t_out = st->hi_enable_t_s;
        } else if (st->pending_lo) {
            *next_edge_t_out = st->lo_enable_t_s;
        }
    }
}

void sim_pwm_init(SimPwmCounter *st,
                  SimPwmMode mode,
                  uint32_t period,
                  uint32_t cmpa) {
    if (st == NULL) {
        return;
    }
    st->mode = mode;
    st->period = (period >= 1u) ? period : 1u;
    st->period_shadow = st->period;
    st->cmpa = cmpa;
    st->cmpa_shadow = cmpa;
    st->counter = 0u;
    st->dir = 1;
    st->pwm_out = (st->counter < st->cmpa) ? 1 : 0;
}

void sim_pwm_set_shadow(SimPwmCounter *st,
                        uint32_t period_shadow,
                        uint32_t cmpa_shadow) {
    if (st == NULL) {
        return;
    }
    st->period_shadow = (period_shadow >= 1u) ? period_shadow : 1u;
    st->cmpa_shadow = cmpa_shadow;
}

void sim_pwm_step(SimPwmCounter *st, int *ctr_zero_out, int *ctr_prd_out) {
    if (ctr_zero_out != NULL) {
        *ctr_zero_out = 0;
    }
    if (ctr_prd_out != NULL) {
        *ctr_prd_out = 0;
    }
    if (st == NULL) {
        return;
    }

    int z = 0;
    int p = 0;

    if (st->mode == SIM_PWM_UP) {
        if (st->counter >= st->period) {
            st->counter = 0u;
            st->period = st->period_shadow;
            st->cmpa = st->cmpa_shadow;
            z = 1;
        } else {
            st->counter++;
            if (st->counter == st->period) {
                p = 1;
            }
        }
    } else {
        if (st->dir > 0) {
            if (st->counter >= st->period) {
                st->dir = -1;
                if (st->counter > 0u) {
                    st->counter--;
                }
            } else {
                st->counter++;
                if (st->counter == st->period) {
                    st->dir = -1;
                    p = 1;
                }
            }
        } else {
            if (st->counter <= 1u) {
                st->counter = 0u;
                st->dir = 1;
                st->period = st->period_shadow;
                st->cmpa = st->cmpa_shadow;
                z = 1;
            } else {
                st->counter--;
            }
        }
    }

    st->pwm_out = (st->counter < st->cmpa) ? 1 : 0;

    if (ctr_zero_out != NULL) {
        *ctr_zero_out = z;
    }
    if (ctr_prd_out != NULL) {
        *ctr_prd_out = p;
    }
}
