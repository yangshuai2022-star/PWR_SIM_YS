#ifndef USER_CONFIG_CONTROLLER_H
#define USER_CONFIG_CONTROLLER_H

/* Step 2: Paste or edit your pure-C digital control law here.
   Tuned 100 kHz Tustin 3P3Z (Type III, 2-section SOS DF2T) voltage compensator
   for 48V -> 12V Buck (Target: fc ~ 6.0 kHz, PM > 50 deg). */

#define USER_CTRL_FS_HZ 100000.0

typedef struct {
    double s1_d1;
    double s1_d2;
    double s2_d1;
    double s2_d2;
    double y_prev;
    int sat_prev;
} USER_CTRL_STATE_T;

static inline void USER_CTRL_Reset(USER_CTRL_STATE_T *st)
{
    if (st == (void *)0) {
        return;
    }
    st->s1_d1 = 0.0;
    st->s1_d2 = 0.0;
    st->s2_d1 = 0.0;
    st->s2_d2 = 0.0;
    st->y_prev = 0.0;
    st->sat_prev = 0;
}

static inline double USER_CTRL_Run(USER_CTRL_STATE_T *st,
                                   double vref_v,
                                   double vout_v,
                                   double il_a,
                                   double u_min,
                                   double u_max,
                                   int *saturated_out)
{
    (void)il_a; /* Available if your control law uses inductor current feed-forward or PCMC */

    /* Section 1 (1st-order lead/lag) */
    const double s1_b0 = 6.814492189e-1;
    const double s1_b1 = -4.416277341e-1;
    const double s1_b2 = 0.0;
    const double s1_a1 = 1.137254483e-1;
    const double s1_a2 = 0.0;

    /* Section 2 (2nd-order integrator + double-zero boost) */
    const double s2_b0 = 1.0;
    const double s2_b1 = -1.705701647;
    const double s2_b2 = 7.252577688e-1;
    const double s2_a1 = -1.136192289;
    const double s2_a2 = 1.361922894e-1;

    double err = vref_v - vout_v;

    double y1 = s1_b0 * err + st->s1_d1;
    double next_s1_d1 = s1_b1 * err - s1_a1 * y1 + st->s1_d2;
    double next_s1_d2 = s1_b2 * err - s1_a2 * y1;

    double y_raw = s2_b0 * y1 + st->s2_d1;
    double next_s2_d1 = s2_b1 * y1 - s2_a1 * y_raw + st->s2_d2;
    double next_s2_d2 = s2_b2 * y1 - s2_a2 * y_raw;

    int sat = 0;
    int freeze = 0;
    double y_out = y_raw;
    if (y_out > u_max) {
        y_out = u_max;
        sat = 1;
        if (st->sat_prev && y_raw >= st->y_prev) {
            freeze = 1;
        }
    } else if (y_out < u_min) {
        y_out = u_min;
        sat = 1;
        if (st->sat_prev && y_raw <= st->y_prev) {
            freeze = 1;
        }
    }
    if (!freeze) {
        st->s1_d1 = next_s1_d1;
        st->s1_d2 = next_s1_d2;
        st->s2_d1 = next_s2_d1;
        st->s2_d2 = next_s2_d2;
        st->y_prev = y_raw;
    }
    st->sat_prev = sat;
    if (saturated_out != (void *)0) {
        *saturated_out = sat;
    }
    return y_out;
}

#endif
