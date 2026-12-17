#include "topology_primitives.h"

#include <math.h>

static double clamp_d(double v, double lo, double hi)
{
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

/* ============================================================================
 * 1. LLC Counter-Domain Controller + Soft-Start Arbiter + FMLUT
 * ============================================================================ */
void sim_llc_counter_init(SimLlcCounterCtrl *c,
                          uint32_t tbprd_min,
                          uint32_t tbprd_max,
                          double ss_increment,
                          double ss_ceiling)
{
    if (c == NULL) return;
    c->tbprd_min = tbprd_min;
    c->tbprd_max = (tbprd_max >= tbprd_min) ? tbprd_max : tbprd_min;
    c->ss_increment = (ss_increment > 0.0) ? ss_increment : 1e-3;
    c->ss_ceiling = (ss_ceiling > 1.0) ? ss_ceiling : 1.1;
    c->lut_len = 0u;
    sim_llc_counter_reset(c);
}

void sim_llc_counter_set_lut(SimLlcCounterCtrl *c,
                             const SimLlcLutPoint *pts,
                             size_t count)
{
    if (c == NULL) return;
    if (pts == NULL || count < 2u) {
        c->lut_len = 0u;
        return;
    }
    size_t n = (count > (size_t)SIM_LLC_FMLUT_MAX_PTS) ? (size_t)SIM_LLC_FMLUT_MAX_PTS : count;
    for (size_t i = 0; i < n; ++i) {
        c->lut[i] = pts[i];
    }
    c->lut_len = n;
}

void sim_llc_counter_reset(SimLlcCounterCtrl *c)
{
    if (c == NULL) return;
    c->ss_u = 0.0;
    c->last_owner = SIM_LLC_OWNER_SOFTSTART;
    c->last_tbprd = c->tbprd_min;
}

static double eval_llc_lut(const SimLlcCounterCtrl *c, double u)
{
    if (c->lut_len < 2u) {
        return (double)c->tbprd_min + u * (double)(c->tbprd_max - c->tbprd_min);
    }
    if (u <= c->lut[0].u_in) {
        return c->lut[0].tbprd;
    }
    if (u >= c->lut[c->lut_len - 1u].u_in) {
        return c->lut[c->lut_len - 1u].tbprd;
    }
    for (size_t i = 0; i + 1u < c->lut_len; ++i) {
        double u0 = c->lut[i].u_in;
        double u1 = c->lut[i + 1u].u_in;
        if (u >= u0 && u <= u1) {
            double du = u1 - u0;
            double frac = (du > 1e-15) ? ((u - u0) / du) : 0.0;
            return c->lut[i].tbprd + frac * (c->lut[i + 1u].tbprd - c->lut[i].tbprd);
        }
    }
    return (double)c->tbprd_min;
}

uint32_t sim_llc_counter_step(SimLlcCounterCtrl *c, double u_volt, int *owner_out)
{
    if (c == NULL) {
        if (owner_out != NULL) *owner_out = SIM_LLC_OWNER_SOFTSTART;
        return 0u;
    }
    c->ss_u += c->ss_increment;
    if (c->ss_u > c->ss_ceiling) {
        c->ss_u = c->ss_ceiling;
    }

    double u_clamped = clamp_d(u_volt, 0.0, 1.0);
    double u_sel;
    int owner;
    if (c->ss_u < u_clamped) {
        u_sel = clamp_d(c->ss_u, 0.0, 1.0);
        owner = SIM_LLC_OWNER_SOFTSTART;
    } else {
        u_sel = u_clamped;
        owner = SIM_LLC_OWNER_VLOOP;
    }

    double tbprd_f = eval_llc_lut(c, u_sel);
    tbprd_f = clamp_d(tbprd_f, (double)c->tbprd_min, (double)c->tbprd_max);
    uint32_t tbprd = (uint32_t)llround(tbprd_f);

    c->last_owner = owner;
    c->last_tbprd = tbprd;
    if (owner_out != NULL) {
        *owner_out = owner;
    }
    return tbprd;
}

/* ============================================================================
 * 2. DAB SPS Power-Map Linearization
 * ============================================================================ */
void sim_dab_power_map_init(SimDabPowerMap *m,
                            double turns_ratio_n,
                            double l_lk_h,
                            double f_sw_hz,
                            double phi_max_pu)
{
    if (m == NULL) return;
    m->turns_ratio_n = (turns_ratio_n > 0.0) ? turns_ratio_n : 1.0;
    m->l_lk_h = (l_lk_h > 0.0) ? l_lk_h : 1e-6;
    m->f_sw_hz = (f_sw_hz > 0.0) ? f_sw_hz : 100e3;
    m->phi_max_pu = clamp_d(phi_max_pu, 0.01, 0.25);
}

/* Standard SPS power transfer: P(D) = (n * V1 * V2) / (2 * fsw * L) * D * (1 - 2*|D|)
 * where D = phi_pu in [-0.25, 0.25] (0.25 = 90 deg = max power transfer). */
double sim_dab_sps_power_w(const SimDabPowerMap *m, double v1_v, double v2_v, double phi_pu)
{
    if (m == NULL || !(m->f_sw_hz > 0.0) || !(m->l_lk_h > 0.0)) return 0.0;
    double d = clamp_d(phi_pu, -0.25, 0.25);
    double k = (m->turns_ratio_n * v1_v * v2_v) / (2.0 * m->f_sw_hz * m->l_lk_h);
    return k * d * (1.0 - 2.0 * fabs(d));
}

double sim_dab_power_to_phi(const SimDabPowerMap *m,
                            double v1_v,
                            double v2_v,
                            double p_ref_w,
                            double *dp_dphi_out)
{
    if (m == NULL || !(m->f_sw_hz > 0.0) || !(m->l_lk_h > 0.0)) {
        if (dp_dphi_out != NULL) *dp_dphi_out = 0.0;
        return 0.0;
    }
    double k = (m->turns_ratio_n * v1_v * v2_v) / (2.0 * m->f_sw_hz * m->l_lk_h);
    if (fabs(k) < 1e-12) {
        if (dp_dphi_out != NULL) *dp_dphi_out = 0.0;
        return 0.0;
    }

    double p_max = k * 0.125; /* Maximum power at |D| = 0.25: 0.25 * (1 - 0.5) = 0.125 */
    double sign = (p_ref_w >= 0.0) ? 1.0 : -1.0;
    double p_abs = fabs(p_ref_w);
    if (p_abs > fabs(p_max)) {
        p_abs = fabs(p_max);
    }

    /* Solve 2*D^2 - D + (p_abs / |k|) = 0 for D in [0, 0.25] */
    double disc = 1.0 - 8.0 * (p_abs / fabs(k));
    if (disc < 0.0) disc = 0.0;
    double d_abs = 0.25 * (1.0 - sqrt(disc));
    if (d_abs > m->phi_max_pu) {
        d_abs = m->phi_max_pu;
    }
    double phi = sign * d_abs;

    if (dp_dphi_out != NULL) {
        *dp_dphi_out = k * (1.0 - 4.0 * fabs(phi));
    }
    return phi;
}

/* ============================================================================
 * 3. Vienna 3-Level Neutral-Point Balance Controller
 * ============================================================================ */
void sim_vienna_np_init(SimViennaNpCtrl *c, double kp, double ki, double ts_s, double m0_limit)
{
    if (c == NULL) return;
    c->kp = kp;
    c->ki = ki;
    c->ts_s = (ts_s > 0.0) ? ts_s : 1e-5;
    c->m0_limit = clamp_d(m0_limit, 0.0, 0.5);
    c->integ = 0.0;
}

void sim_vienna_np_reset(SimViennaNpCtrl *c)
{
    if (c == NULL) return;
    c->integ = 0.0;
}

double sim_vienna_np_step(SimViennaNpCtrl *c,
                          double v_bus_pos_v,
                          double v_bus_neg_v,
                          const double m_in[3],
                          double m_out[3])
{
    if (c == NULL || m_in == NULL || m_out == NULL) return 0.0;

    /* Positive err = upper bus too high -> positive m0 shifts duty to discharge upper cap */
    double err = v_bus_pos_v - v_bus_neg_v;
    double next_i = clamp_d(c->integ + c->ki * c->ts_s * err, -c->m0_limit, c->m0_limit);
    double m0_raw = c->kp * err + next_i;

    /* Compute available headroom so all 3 phase duties stay inside [-1, 1] */
    double m_max = m_in[0];
    double m_min = m_in[0];
    for (int i = 1; i < 3; ++i) {
        if (m_in[i] > m_max) m_max = m_in[i];
        if (m_in[i] < m_min) m_min = m_in[i];
    }
    double hi_room = 1.0 - m_max;
    double lo_room = -1.0 - m_min;
    double lo = (lo_room > -c->m0_limit) ? lo_room : -c->m0_limit;
    double hi = (hi_room < c->m0_limit) ? hi_room : c->m0_limit;
    if (lo > hi) {
        lo = 0.0;
        hi = 0.0;
    }

    double m0 = clamp_d(m0_raw, lo, hi);
    if (fabs(m0 - m0_raw) < 1e-12) {
        c->integ = next_i;
    }

    for (int i = 0; i < 3; ++i) {
        m_out[i] = clamp_d(m_in[i] + m0, -1.0, 1.0);
    }
    return m0;
}

/* ============================================================================
 * 4. Totem-Pole PFC AC Zero-Crossing Soft-Transition FSM
 * ============================================================================ */
void sim_ttpl_zc_init(SimTtplZcFsm *f, double v_zc_band_v, double blank_s, double ramp_s)
{
    if (f == NULL) return;
    f->v_zc_band_v = (v_zc_band_v > 0.0) ? v_zc_band_v : 5.0;
    f->blank_s = (blank_s >= 0.0) ? blank_s : 100e-6;
    f->ramp_s = (ramp_s >= 0.0) ? ramp_s : 200e-6;
    sim_ttpl_zc_reset(f, f->v_zc_band_v + 1.0);
}

void sim_ttpl_zc_reset(SimTtplZcFsm *f, double v_ac_init_v)
{
    if (f == NULL) return;
    f->state = (v_ac_init_v >= 0.0) ? SIM_TTPL_POS_ACTIVE : SIM_TTPL_NEG_ACTIVE;
    f->timer_s = 0.0;
    f->ramp_timer_s = f->ramp_s;
}

SimTtplZcOut sim_ttpl_zc_step(SimTtplZcFsm *f, double v_ac_v, double dt_s)
{
    SimTtplZcOut out = {0u, 1u, 0.0};
    if (f == NULL) return out;
    if (dt_s < 0.0) dt_s = 0.0;

    switch (f->state) {
        case SIM_TTPL_POS_ACTIVE:
            if (v_ac_v < f->v_zc_band_v) {
                f->state = SIM_TTPL_ZC_BLANK_TO_NEG;
                f->timer_s = 0.0;
                f->ramp_timer_s = 0.0;
            } else if (f->ramp_timer_s < f->ramp_s) {
                f->ramp_timer_s += dt_s;
            }
            break;

        case SIM_TTPL_ZC_BLANK_TO_NEG:
            f->timer_s += dt_s;
            if (f->timer_s >= f->blank_s && v_ac_v <= -f->v_zc_band_v) {
                f->state = SIM_TTPL_NEG_ACTIVE;
                f->ramp_timer_s = 0.0;
            }
            break;

        case SIM_TTPL_NEG_ACTIVE:
            if (v_ac_v > -f->v_zc_band_v) {
                f->state = SIM_TTPL_ZC_BLANK_TO_POS;
                f->timer_s = 0.0;
                f->ramp_timer_s = 0.0;
            } else if (f->ramp_timer_s < f->ramp_s) {
                f->ramp_timer_s += dt_s;
            }
            break;

        case SIM_TTPL_ZC_BLANK_TO_POS:
            f->timer_s += dt_s;
            if (f->timer_s >= f->blank_s && v_ac_v >= f->v_zc_band_v) {
                f->state = SIM_TTPL_POS_ACTIVE;
                f->ramp_timer_s = 0.0;
            }
            break;
    }

    if (f->state == SIM_TTPL_POS_ACTIVE || f->state == SIM_TTPL_NEG_ACTIVE) {
        out.hf_enable = 1u;
        out.lf_polarity = (f->state == SIM_TTPL_POS_ACTIVE) ? 1u : 0u;
        if (f->ramp_s > 0.0) {
            out.duty_scale = clamp_d(f->ramp_timer_s / f->ramp_s, 0.0, 1.0);
        } else {
            out.duty_scale = 1.0;
        }
    } else {
        out.hf_enable = 0u;
        out.lf_polarity = (f->state == SIM_TTPL_ZC_BLANK_TO_NEG) ? 1u : 0u;
        out.duty_scale = 0.0;
    }
    return out;
}
