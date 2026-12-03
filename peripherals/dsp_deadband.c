#include "dsp_deadband.h"

#include <stddef.h>

static void db_targets(DspDeadbandMode mode, int raw, int *th_out, int *tl_out)
{
    int r = raw ? 1 : 0;
    if (mode == DSP_DB_ALC) {
        *th_out = r ? 0 : 1;
        *tl_out = r ? 1 : 0;
    } else if (mode == DSP_DB_INDEPENDENT_H) {
        *th_out = r;
        *tl_out = 0;
    } else {
        *th_out = r;
        *tl_out = r ? 0 : 1;
    }
}

static void db_enforce_mutex(DspDeadband *db)
{
    if (db->out_h && db->out_l) {
        db->out_h = 0;
        db->out_l = 0;
    }
}

static double db_next_pending_time(const DspDeadband *db)
{
    if (db->pending_h && db->pending_l) {
        return db->h_on_time_s < db->l_on_time_s ? db->h_on_time_s : db->l_on_time_s;
    }
    if (db->pending_h) {
        return db->h_on_time_s;
    }
    if (db->pending_l) {
        return db->l_on_time_s;
    }
    return -1.0;
}

void dsp_db_init(DspDeadband *db, DspDeadbandMode mode,
                 uint32_t red_counts, uint32_t fed_counts, int init_raw)
{
    if (db == NULL) {
        return;
    }
    db->mode = mode;
    db->red_counts = red_counts;
    db->fed_counts = fed_counts;
    db->red_shadow = red_counts;
    db->fed_shadow = fed_counts;
    db->raw_cmd = init_raw ? 1 : 0;
    db->post_db_off = 0;
    db->pending_h = 0;
    db->pending_l = 0;
    db->h_on_time_s = -1.0;
    db->l_on_time_s = -1.0;
    db_targets(mode, db->raw_cmd, &db->out_h, &db->out_l);
    db_enforce_mutex(db);
}

void dsp_db_set_shadow(DspDeadband *db, uint32_t red_counts, uint32_t fed_counts)
{
    if (db == NULL) {
        return;
    }
    db->red_shadow = red_counts;
    db->fed_shadow = fed_counts;
}

void dsp_db_commit_shadow(DspDeadband *db)
{
    if (db == NULL) {
        return;
    }
    db->red_counts = db->red_shadow;
    db->fed_counts = db->fed_shadow;
}

static int db_apply_raw_internal(DspDeadband *db, double t_now, double count_s,
                                 int raw_cmd, double *next_edge_t_out)
{
    if (next_edge_t_out != NULL) {
        *next_edge_t_out = -1.0;
    }
    int prev_h = db->out_h;
    int prev_l = db->out_l;
    db->raw_cmd = raw_cmd ? 1 : 0;

    if (db->post_db_off) {
        db->out_h = 0;
        db->out_l = 0;
        db->pending_h = 0;
        db->pending_l = 0;
        return (db->out_h != prev_h || db->out_l != prev_l) ? 1 : 0;
    }

    int target_h = 0;
    int target_l = 0;
    db_targets(db->mode, db->raw_cmd, &target_h, &target_l);

    if (!target_h) {
        db->out_h = 0;
        db->pending_h = 0;
    }
    if (!target_l) {
        db->out_l = 0;
        db->pending_l = 0;
    }

    if (target_h && !db->out_h && !db->out_l) {
        double delay_s = (double)db->red_counts * count_s;
        if (delay_s <= 0.0) {
            db->out_h = 1;
            db->pending_h = 0;
        } else {
            double sched_t = t_now + delay_s;
            if (!db->pending_h || sched_t < db->h_on_time_s) {
                db->pending_h = 1;
                db->h_on_time_s = sched_t;
            }
        }
    }
    if (target_l && !db->out_l && !db->out_h) {
        double delay_s = (double)db->fed_counts * count_s;
        if (delay_s <= 0.0) {
            db->out_l = 1;
            db->pending_l = 0;
        } else {
            double sched_t = t_now + delay_s;
            if (!db->pending_l || sched_t < db->l_on_time_s) {
                db->pending_l = 1;
                db->l_on_time_s = sched_t;
            }
        }
    }

    db_enforce_mutex(db);
    if (next_edge_t_out != NULL) {
        *next_edge_t_out = db_next_pending_time(db);
    }
    return (db->out_h != prev_h || db->out_l != prev_l) ? 1 : 0;
}

int dsp_db_set_post_off(DspDeadband *db, double t_now, double count_s,
                        int post_off, double *next_edge_t_out)
{
    if (next_edge_t_out != NULL) {
        *next_edge_t_out = -1.0;
    }
    if (db == NULL) {
        return 0;
    }
    int flag = post_off ? 1 : 0;
    if (flag == db->post_db_off) {
        if (next_edge_t_out != NULL) {
            *next_edge_t_out = db_next_pending_time(db);
        }
        return 0;
    }
    db->post_db_off = flag;
    return db_apply_raw_internal(db, t_now, count_s, db->raw_cmd, next_edge_t_out);
}

int dsp_db_set_raw(DspDeadband *db, double t_now, double count_s,
                   int raw_cmd, double *next_edge_t_out)
{
    if (next_edge_t_out != NULL) {
        *next_edge_t_out = -1.0;
    }
    if (db == NULL) {
        return 0;
    }
    return db_apply_raw_internal(db, t_now, count_s, raw_cmd, next_edge_t_out);
}

int dsp_db_step_timer(DspDeadband *db, double t_now, double *next_edge_t_out)
{
    if (next_edge_t_out != NULL) {
        *next_edge_t_out = -1.0;
    }
    if (db == NULL) {
        return 0;
    }
    if (db->post_db_off) {
        db->pending_h = 0;
        db->pending_l = 0;
        db->out_h = 0;
        db->out_l = 0;
        return 0;
    }

    int prev_h = db->out_h;
    int prev_l = db->out_l;
    int target_h = 0;
    int target_l = 0;
    db_targets(db->mode, db->raw_cmd, &target_h, &target_l);

    if (db->pending_h && t_now + 1e-15 >= db->h_on_time_s) {
        db->pending_h = 0;
        if (target_h && !db->out_l) {
            db->out_h = 1;
        }
    }
    if (db->pending_l && t_now + 1e-15 >= db->l_on_time_s) {
        db->pending_l = 0;
        if (target_l && !db->out_h) {
            db->out_l = 1;
        }
    }

    db_enforce_mutex(db);
    if (next_edge_t_out != NULL) {
        *next_edge_t_out = db_next_pending_time(db);
    }
    return (db->out_h != prev_h || db->out_l != prev_l) ? 1 : 0;
}
