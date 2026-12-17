#include "dsp_modulator.h"

#include <math.h>
#include <string.h>

static double clamp_d(double v, double lo, double hi)
{
    if (v < lo) {
        return lo;
    }
    if (v > hi) {
        return hi;
    }
    return v;
}

static uint32_t clamp_u32(uint32_t v, uint32_t lo, uint32_t hi)
{
    if (v < lo) {
        return lo;
    }
    if (v > hi) {
        return hi;
    }
    return v;
}

static DspSocGenConfig default_soc_gen(void)
{
    DspSocGenConfig s;
    s.src = DSP_SOC_SRC_NONE;
    s.prescale = 1u;
    s.cmpc_phase = 0.5;
    return s;
}

DspPwmConfig dsp_pwm_default_config(void)
{
    DspPwmConfig c;
    memset(&c, 0, sizeof(c));
    c.count_mode = DSP_COUNT_UP_DOWN;
    c.load_mode = DSP_LOAD_ZERO;
    c.db_mode = DSP_DB_AHC;
    c.max_pwm_count = 1000u;
    c.red_counts = 20u;
    c.fed_counts = 20u;
    c.min_duty = 0.0;
    c.max_duty = 0.95;
    c.init_pcmd = 0.0;
    c.init_enable = 1;
    c.soca = default_soc_gen();
    c.socb = default_soc_gen();
    c.phase_shift = 0.0;
    return c;
}

DspPfmConfig dsp_pfm_default_config(void)
{
    DspPfmConfig c;
    memset(&c, 0, sizeof(c));
    c.count_mode = DSP_COUNT_UP_DOWN;
    c.load_mode = DSP_LOAD_ZERO;
    c.db_mode = DSP_DB_AHC;
    c.pfm_dir = DSP_PFM_PERIOD_INC;
    c.min_pwm_count = 500u;
    c.max_pwm_count = 1500u;
    c.red_counts = 40u;
    c.fed_counts = 40u;
    c.min_duty = 0.05;
    c.max_duty = 0.5;
    c.init_duty_cmd = 0.5;
    c.init_pcmd = 0.5;
    c.init_enable = 1;
    c.allow_xbar_restart = 0;
    c.soca = default_soc_gen();
    c.socb = default_soc_gen();
    return c;
}

DspPhaseShiftConfig dsp_ps_default_config(void)
{
    DspPhaseShiftConfig c;
    memset(&c, 0, sizeof(c));
    c.count_mode = DSP_COUNT_UP_DOWN;
    c.load_mode = DSP_LOAD_ZERO;
    c.db_mode_a = DSP_DB_AHC;
    c.db_mode_b = DSP_DB_AHC;
    c.phase_mode = DSP_PHASE_UNIDIR;
    c.max_pwm_count = 1000u;
    c.red_counts_a = 40u;
    c.fed_counts_a = 40u;
    c.red_counts_b = 40u;
    c.fed_counts_b = 40u;
    c.max_phase_shift = 0.5;
    c.max_phase_counts = 0u;
    c.init_duty_a = 0.5;
    c.init_duty_b = 0.5;
    c.init_pcmd = 0.0;
    c.init_enable = 1;
    c.soca = default_soc_gen();
    c.socb = default_soc_gen();
    return c;
}

static uint32_t calc_cycle_counts(DspCountMode cm, uint32_t prd_counts)
{
    return (cm == DSP_COUNT_UP_DOWN) ? (2u * prd_counts) : prd_counts;
}

static uint32_t compute_active_prd(const DspModulator *m, double clk_hz)
{
    if (m->type == DSP_MOD_PFM) {
        double u = clamp_d(m->active_pcmd, 0.0, 1.0);
        uint32_t nmin = m->min_pwm_count;
        uint32_t nmax = m->max_pwm_count;
        if (m->pfm_dir == DSP_PFM_PERIOD_INC) {
            double prd = (double)nmin + u * (double)(nmax - nmin);
            return clamp_u32((uint32_t)(prd + 0.5), nmin, nmax);
        } else {
            double scale = (m->count_mode == DSP_COUNT_UP_DOWN) ? 2.0 : 1.0;
            double f_min = clk_hz / (scale * (double)nmax);
            double f_max = clk_hz / (scale * (double)nmin);
            double f_tgt = f_min + u * (f_max - f_min);
            double prd = (f_tgt > 0.0) ? (clk_hz / (scale * f_tgt)) : (double)nmax;
            return clamp_u32((uint32_t)(prd + 0.5), nmin, nmax);
        }
    }
    return m->max_pwm_count;
}

static int soc_gen_valid(const DspSocGenConfig *s)
{
    if (!isfinite(s->cmpc_phase) || s->cmpc_phase < 0.0 || s->cmpc_phase > 1.0) {
        return 0;
    }
    return 1;
}

int dsp_mod_init_pwm(DspModulator *m, const DspPwmConfig *cfg)
{
    if (m == NULL || cfg == NULL || cfg->max_pwm_count < 2u ||
        !isfinite(cfg->min_duty) || !isfinite(cfg->max_duty) ||
        cfg->min_duty < 0.0 || cfg->max_duty > 1.0 || cfg->min_duty > cfg->max_duty ||
        !isfinite(cfg->init_pcmd) || !soc_gen_valid(&cfg->soca) || !soc_gen_valid(&cfg->socb) ||
        !isfinite(cfg->phase_shift) || cfg->phase_shift < 0.0 || cfg->phase_shift >= 1.0) {
        return 0;
    }
    memset(m, 0, sizeof(*m));
    m->configured = 1;
    m->type = DSP_MOD_PWM;
    m->count_mode = cfg->count_mode;
    m->load_mode = cfg->load_mode;
    m->min_pwm_count = cfg->max_pwm_count;
    m->max_pwm_count = cfg->max_pwm_count;
    m->min_duty = cfg->min_duty;
    m->max_duty = cfg->max_duty;
    m->soca = cfg->soca;
    m->socb = cfg->socb;
    if (m->soca.prescale == 0u) m->soca.prescale = 1u;
    if (m->socb.prescale == 0u) m->socb.prescale = 1u;

    m->shadow_pcmd = clamp_d(cfg->init_pcmd, 0.0, 1.0);
    m->shadow_duty_a = clamp_d(m->shadow_pcmd, m->min_duty, m->max_duty);
    m->shadow_enable = cfg->init_enable ? 1 : 0;
    m->active_pcmd = m->shadow_pcmd;
    m->active_duty_a = m->shadow_duty_a;
    m->active_enable = m->shadow_enable;
    m->active_prd_counts = cfg->max_pwm_count;
    m->active_cycle_counts = calc_cycle_counts(m->count_mode, m->active_prd_counts);
    m->phase_shift = cfg->phase_shift;
    dsp_db_init(&m->leg_a, cfg->db_mode, cfg->red_counts, cfg->fed_counts, 0);
    dsp_db_init(&m->leg_b, cfg->db_mode, 0u, 0u, 0);
    return 1;
}

int dsp_mod_init_pfm(DspModulator *m, const DspPfmConfig *cfg)
{
    if (m == NULL || cfg == NULL || cfg->min_pwm_count < 2u ||
        cfg->max_pwm_count < cfg->min_pwm_count ||
        !isfinite(cfg->min_duty) || !isfinite(cfg->max_duty) ||
        cfg->min_duty < 0.0 || cfg->max_duty > 1.0 || cfg->min_duty > cfg->max_duty ||
        !isfinite(cfg->init_duty_cmd) || !isfinite(cfg->init_pcmd) ||
        !soc_gen_valid(&cfg->soca) || !soc_gen_valid(&cfg->socb)) {
        return 0;
    }
    memset(m, 0, sizeof(*m));
    m->configured = 1;
    m->type = DSP_MOD_PFM;
    m->count_mode = cfg->count_mode;
    m->load_mode = cfg->load_mode;
    m->pfm_dir = cfg->pfm_dir;
    m->min_pwm_count = cfg->min_pwm_count;
    m->max_pwm_count = cfg->max_pwm_count;
    m->min_duty = cfg->min_duty;
    m->max_duty = cfg->max_duty;
    m->allow_xbar_restart = cfg->allow_xbar_restart ? 1 : 0;
    m->soca = cfg->soca;
    m->socb = cfg->socb;
    if (m->soca.prescale == 0u) m->soca.prescale = 1u;
    if (m->socb.prescale == 0u) m->socb.prescale = 1u;

    m->shadow_pcmd = clamp_d(cfg->init_pcmd, 0.0, 1.0);
    m->shadow_duty_a = clamp_d(cfg->init_duty_cmd, m->min_duty, m->max_duty);
    m->shadow_enable = cfg->init_enable ? 1 : 0;
    m->active_pcmd = m->shadow_pcmd;
    m->active_duty_a = m->shadow_duty_a;
    m->active_enable = m->shadow_enable;
    m->active_prd_counts = cfg->max_pwm_count;
    m->active_cycle_counts = calc_cycle_counts(m->count_mode, m->active_prd_counts);
    dsp_db_init(&m->leg_a, cfg->db_mode, cfg->red_counts, cfg->fed_counts, 0);
    dsp_db_init(&m->leg_b, cfg->db_mode, 0u, 0u, 0);
    return 1;
}

int dsp_mod_init_ps(DspModulator *m, const DspPhaseShiftConfig *cfg)
{
    if (m == NULL || cfg == NULL || cfg->max_pwm_count < 2u ||
        !isfinite(cfg->max_phase_shift) || cfg->max_phase_shift < 0.0 || cfg->max_phase_shift > 1.0 ||
        !isfinite(cfg->init_duty_a) || cfg->init_duty_a < 0.0 || cfg->init_duty_a > 1.0 ||
        !isfinite(cfg->init_duty_b) || cfg->init_duty_b < 0.0 || cfg->init_duty_b > 1.0 ||
        !isfinite(cfg->init_pcmd) || !soc_gen_valid(&cfg->soca) || !soc_gen_valid(&cfg->socb)) {
        return 0;
    }
    memset(m, 0, sizeof(*m));
    m->configured = 1;
    m->type = DSP_MOD_PHASE_SHIFT;
    m->count_mode = cfg->count_mode;
    m->load_mode = cfg->load_mode;
    m->phase_mode = cfg->phase_mode;
    m->min_pwm_count = cfg->max_pwm_count;
    m->max_pwm_count = cfg->max_pwm_count;
    m->min_duty = 0.0;
    m->max_duty = 1.0;
    m->max_phase_shift = cfg->max_phase_shift;
    m->max_phase_counts = cfg->max_phase_counts;
    m->soca = cfg->soca;
    m->socb = cfg->socb;
    if (m->soca.prescale == 0u) m->soca.prescale = 1u;
    if (m->socb.prescale == 0u) m->socb.prescale = 1u;

    double p_lo = (m->phase_mode == DSP_PHASE_BIDIR) ? -1.0 : 0.0;
    m->shadow_pcmd = clamp_d(cfg->init_pcmd, p_lo, 1.0);
    m->shadow_duty_a = cfg->init_duty_a;
    m->shadow_duty_b = cfg->init_duty_b;
    m->shadow_enable = cfg->init_enable ? 1 : 0;
    m->active_pcmd = m->shadow_pcmd;
    m->active_duty_a = m->shadow_duty_a;
    m->active_duty_b = m->shadow_duty_b;
    m->active_enable = m->shadow_enable;
    m->active_prd_counts = cfg->max_pwm_count;
    m->active_cycle_counts = calc_cycle_counts(m->count_mode, m->active_prd_counts);
    dsp_db_init(&m->leg_a, cfg->db_mode_a, cfg->red_counts_a, cfg->fed_counts_a, 0);
    dsp_db_init(&m->leg_b, cfg->db_mode_b, cfg->red_counts_b, cfg->fed_counts_b, 0);
    return 1;
}

void dsp_mod_commit_shadow(DspModulator *m, double clk_hz)
{
    if (m == NULL || !m->configured) {
        return;
    }
    if (m->active_pcmd != m->shadow_pcmd ||
        m->active_duty_a != m->shadow_duty_a ||
        m->active_duty_b != m->shadow_duty_b ||
        m->leg_a.red_counts != m->leg_a.red_shadow ||
        m->leg_a.fed_counts != m->leg_a.fed_shadow ||
        m->leg_b.red_counts != m->leg_b.red_shadow ||
        m->leg_b.fed_counts != m->leg_b.fed_shadow) {
        m->mixed_in_cycle = 1;
    }
    m->active_pcmd = m->shadow_pcmd;
    m->active_duty_a = m->shadow_duty_a;
    m->active_duty_b = m->shadow_duty_b;
    m->active_enable = m->shadow_enable;
    dsp_db_commit_shadow(&m->leg_a);
    dsp_db_commit_shadow(&m->leg_b);
    m->active_prd_counts = compute_active_prd(m, clk_hz);
    m->active_cycle_counts = calc_cycle_counts(m->count_mode, m->active_prd_counts);
}

static void plan_leg_edges(DspCountMode cm, double period_s, double duty,
                           double shift_s, int *init_raw_out,
                           int *has_on_out, double *on_s_out,
                           int *has_off_out, double *off_s_out)
{
    *init_raw_out = 0;
    *has_on_out = 0;
    *on_s_out = 0.0;
    *has_off_out = 0;
    *off_s_out = 0.0;

    if (duty <= 0.0) {
        *init_raw_out = 0;
        return;
    }
    if (duty >= 1.0) {
        *init_raw_out = 1;
        return;
    }

    double base_on = (cm == DSP_COUNT_UP_DOWN) ? 0.5 * (1.0 - duty) * period_s : 0.0;
    double base_off = (cm == DSP_COUNT_UP_DOWN) ? 0.5 * (1.0 + duty) * period_s : duty * period_s;

    double on_rel = fmod(base_on + shift_s, period_s);
    if (on_rel < 0.0) {
        on_rel += period_s;
    }
    double off_rel = fmod(base_off + shift_s, period_s);
    if (off_rel < 0.0) {
        off_rel += period_s;
    }
    if (fabs(on_rel - period_s) < 1e-14) {
        on_rel = 0.0;
    }
    if (fabs(off_rel - period_s) < 1e-14) {
        off_rel = 0.0;
    }

    if (on_rel < off_rel) {
        if (on_rel <= 1e-14) {
            *init_raw_out = 1;
            *has_off_out = 1;
            *off_s_out = off_rel;
        } else {
            *init_raw_out = 0;
            *has_on_out = 1;
            *on_s_out = on_rel;
            *has_off_out = 1;
            *off_s_out = off_rel;
        }
    } else {
        if (off_rel <= 1e-14) {
            *init_raw_out = 0;
            *has_on_out = 1;
            *on_s_out = on_rel;
        } else {
            *init_raw_out = 1;
            *has_off_out = 1;
            *off_s_out = off_rel;
            *has_on_out = 1;
            *on_s_out = on_rel;
        }
    }
}

static int state_at(double t, int initial, int has_on, double on_s,
                    int has_off, double off_s)
{
    int state = initial;
    if (has_on && has_off) {
        if (on_s < off_s) {
            if (on_s <= t) state = 1;
            if (off_s <= t) state = 0;
        } else {
            if (off_s <= t) state = 0;
            if (on_s <= t) state = 1;
        }
    } else if (has_on && on_s <= t) {
        state = 1;
    } else if (has_off && off_s <= t) {
        state = 0;
    }
    return state;
}

int dsp_mod_plan_post_prd(const DspModulator *m, double clk_hz,
                          DspCyclePlan *plan_out)
{
    if (plan_out == NULL) {
        return 0;
    }
    memset(plan_out, 0, sizeof(*plan_out));
    if (m == NULL || !m->configured || m->count_mode != DSP_COUNT_UP_DOWN || clk_hz <= 0.0 ||
        !isfinite(m->cycle_len_s) || m->cycle_len_s <= 0.0) {
        return 0;
    }

    plan_out->period_s = m->cycle_len_s;
    plan_out->prd_time_s = 0.5 * m->cycle_len_s;
    if (!m->active_enable || m->ost_latched) {
        return 1;
    }

    plan_leg_edges(m->count_mode, m->cycle_len_s, m->active_duty_a, 0.0,
                   &plan_out->a_init_raw, &plan_out->has_a_on, &plan_out->a_on_s,
                   &plan_out->has_a_off, &plan_out->a_off_s);
    plan_out->a_init_raw = state_at(plan_out->prd_time_s, plan_out->a_init_raw,
                                    plan_out->has_a_on, plan_out->a_on_s,
                                    plan_out->has_a_off, plan_out->a_off_s);
    plan_out->has_a_on = plan_out->has_a_on && plan_out->a_on_s > plan_out->prd_time_s;
    plan_out->has_a_off = plan_out->has_a_off && plan_out->a_off_s > plan_out->prd_time_s;

    if (m->type == DSP_MOD_PHASE_SHIFT) {
        double max_shift_s = (m->max_phase_counts > 0u)
            ? (double)m->max_phase_counts / clk_hz
            : m->max_phase_shift * m->cycle_len_s;
        double shift_s = m->active_pcmd * max_shift_s;
        plan_leg_edges(m->count_mode, m->cycle_len_s, m->active_duty_b, shift_s,
                       &plan_out->b_init_raw, &plan_out->has_b_on, &plan_out->b_on_s,
                       &plan_out->has_b_off, &plan_out->b_off_s);
        plan_out->b_init_raw = state_at(plan_out->prd_time_s, plan_out->b_init_raw,
                                        plan_out->has_b_on, plan_out->b_on_s,
                                        plan_out->has_b_off, plan_out->b_off_s);
        plan_out->has_b_on = plan_out->has_b_on && plan_out->b_on_s > plan_out->prd_time_s;
        plan_out->has_b_off = plan_out->has_b_off && plan_out->b_off_s > plan_out->prd_time_s;
    }
    return 1;
}

static int plan_soc_time(const DspModulator *m, const DspSocGenConfig *sg,
                         uint32_t *div_cnt, double period_s, double count_s,
                         int has_on, double on_s, int has_off, double off_s,
                         int init_raw, double *t_rel_out)
{
    if (sg->src == DSP_SOC_SRC_NONE) {
        return 0;
    }
    uint32_t pre = sg->prescale > 0u ? sg->prescale : 1u;
    (*div_cnt)++;
    if (*div_cnt < pre) {
        return 0;
    }
    *div_cnt = 0u;

    if (sg->src == DSP_SOC_SRC_ZRO) {
        *t_rel_out = 0.0;
        return 1;
    }
    if (sg->src == DSP_SOC_SRC_PRD) {
        *t_rel_out = (m->count_mode == DSP_COUNT_UP_DOWN)
            ? 0.5 * period_s
            : (double)(m->active_cycle_counts - 1u) * count_s;
        return 1;
    }
    if (sg->src == DSP_SOC_SRC_CMPC) {
        double ph = clamp_d(sg->cmpc_phase, 0.0, 1.0);
        *t_rel_out = ph >= 1.0 ? fmax(0.0, period_s - count_s) : ph * period_s;
        return 1;
    }
    if (sg->src == DSP_SOC_SRC_ON_MID) {
        if (m->count_mode == DSP_COUNT_UP_DOWN) {
            *t_rel_out = 0.5 * period_s;
            return 1;
        }
        if (init_raw && has_off && !has_on) {
            *t_rel_out = 0.5 * off_s;
        } else if (has_on && has_off && on_s < off_s) {
            *t_rel_out = 0.5 * (on_s + off_s);
        } else {
            *t_rel_out = 0.5 * m->active_duty_a * period_s;
        }
        return 1;
    }
    return 0;
}

static void plan_cycle_events(const DspModulator *m, double period_s, double count_s,
                              uint32_t *div_a, uint32_t *div_b, DspCyclePlan *plan_out)
{
    plan_out->period_s = period_s;
    plan_out->prd_time_s = (m->count_mode == DSP_COUNT_UP_DOWN)
        ? 0.5 * period_s
        : (double)(m->active_cycle_counts - 1u) * count_s;

    if (m->active_enable && !m->ost_latched) {
        plan_leg_edges(m->count_mode, period_s, m->active_duty_a, 0.0,
                       &plan_out->a_init_raw, &plan_out->has_a_on, &plan_out->a_on_s,
                       &plan_out->has_a_off, &plan_out->a_off_s);

        if (m->type == DSP_MOD_PHASE_SHIFT) {
            double max_shift_s = (m->max_phase_counts > 0u)
                ? (double)clamp_u32(m->max_phase_counts, 0u, m->active_cycle_counts) * count_s
                : m->max_phase_shift * period_s;
            double shift_s = m->active_pcmd * max_shift_s;
            plan_leg_edges(m->count_mode, period_s, m->active_duty_b, shift_s,
                           &plan_out->b_init_raw, &plan_out->has_b_on, &plan_out->b_on_s,
                           &plan_out->has_b_off, &plan_out->b_off_s);
        }
    }

    plan_out->has_soca = plan_soc_time(m, &m->soca, div_a, period_s, count_s,
                                       plan_out->has_a_on, plan_out->a_on_s,
                                       plan_out->has_a_off, plan_out->a_off_s,
                                       plan_out->a_init_raw, &plan_out->soca_s);
    plan_out->has_socb = plan_soc_time(m, &m->socb, div_b, period_s, count_s,
                                       plan_out->has_a_on, plan_out->a_on_s,
                                       plan_out->has_a_off, plan_out->a_off_s,
                                       plan_out->a_init_raw, &plan_out->socb_s);
}

int dsp_mod_plan_remaining(const DspModulator *m, double clk_hz, double t_now,
                           DspCyclePlan *plan_out)
{
    if (!plan_out || !m || !m->configured || clk_hz <= 0.0 || !isfinite(t_now)) return 0;
    memset(plan_out, 0, sizeof(*plan_out));
    double period = (double)m->active_cycle_counts / clk_hz;
    double elapsed = fmax(0.0, t_now - m->cycle_start_s);
    /* Prescaling was decided at ZERO. Only pending SOC events may move. */
    uint32_t div_a = m->soca.prescale ? m->soca.prescale - 1u : 0u;
    uint32_t div_b = m->socb.prescale ? m->socb.prescale - 1u : 0u;
    plan_cycle_events(m, period, 1.0 / clk_hz, &div_a, &div_b, plan_out);
    /* ISR writes precede simultaneous PWM comparisons. ADC sampling precedes both. */
    double cutoff = elapsed - 1e-15;
    plan_out->has_a_on &= plan_out->a_on_s >= cutoff;
    plan_out->has_a_off &= plan_out->a_off_s >= cutoff;
    plan_out->has_b_on &= plan_out->b_on_s >= cutoff;
    plan_out->has_b_off &= plan_out->b_off_s >= cutoff;
    plan_out->has_soca &= plan_out->soca_s > elapsed + 1e-15;
    plan_out->has_socb &= plan_out->socb_s > elapsed + 1e-15;
    return 1;
}

void dsp_mod_begin_cycle(DspModulator *m, double t_now, double clk_hz,
                         int forced_end, int is_first_cycle,
                         DspCyclePlan *plan_out)
{
    memset(plan_out, 0, sizeof(*plan_out));
    if (m == NULL || !m->configured || clk_hz <= 0.0) {
        return;
    }
    double count_s = 1.0 / clk_hz;

    if (!is_first_cycle) {
        double elapsed = t_now - m->cycle_start_s;
        if (elapsed < 0.0) {
            elapsed = 0.0;
        }
        m->completed.cycle_seq++;
        m->completed.period_s = elapsed;
        m->completed.period_counts = (uint32_t)(elapsed * clk_hz + 0.5);
        m->completed.valid = m->active_enable ? 1 : 0;
        m->completed.forced = forced_end ? 1 : 0;
        m->completed.mixed = m->mixed_in_cycle;
    }

    m->mixed_in_cycle = 0;
    m->cbc_pre_latched = 0;
    m->cbc_post_latched = 0;
    m->tz_flags = m->ost_latched ? DSP_TZ_OST : DSP_TZ_NONE;

    if (is_first_cycle || m->load_mode == DSP_LOAD_ZERO ||
        m->load_mode == DSP_LOAD_IMMEDIATE) {
        dsp_mod_commit_shadow(m, clk_hz);
        m->mixed_in_cycle = 0;
    }

    m->cycle_start_s = t_now;
    double period_s = (double)m->active_cycle_counts * count_s;
    m->cycle_len_s = period_s;
    plan_cycle_events(m, period_s, count_s, &m->soca_div_cnt, &m->socb_div_cnt, plan_out);
}
