#ifndef SIM_CORE_CONFIG_JSON_H
#define SIM_CORE_CONFIG_JSON_H

#include <stddef.h>

typedef enum {
    SIM_JSON_NULL = 0,
    SIM_JSON_BOOL = 1,
    SIM_JSON_NUMBER = 2,
    SIM_JSON_STRING = 3,
    SIM_JSON_ARRAY = 4,
    SIM_JSON_OBJECT = 5
} SimJsonType;

typedef struct SimJsonValue {
    SimJsonType type;
    int bool_val;
    double num_val;
    char *str_val;
    struct SimJsonValue *items;
    char **keys;
    size_t count;
} SimJsonValue;

int sim_json_parse(const char *text, SimJsonValue **out,
                   char *err_buf, size_t err_cap);
int sim_json_load_file(const char *path, SimJsonValue **out,
                       char *err_buf, size_t err_cap);
void sim_json_free(SimJsonValue *v);

const SimJsonValue *sim_json_get(const SimJsonValue *obj, const char *key);
const SimJsonValue *sim_json_path(const SimJsonValue *root, const char *dot_path);

/* Return 1 if key exists and matches type (updates *out), 0 if missing, -1 on type error. */
int sim_json_get_double(const SimJsonValue *obj, const char *key, double *out);
int sim_json_get_int(const SimJsonValue *obj, const char *key, int *out);
int sim_json_get_bool(const SimJsonValue *obj, const char *key, int *out);
int sim_json_get_string(const SimJsonValue *obj, const char *key, const char **out);

#endif
