#include "sim_json.h"

#include <ctype.h>
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    const char *start;
    const char *cur;
    char *err_buf;
    size_t err_cap;
    int depth;
} Parser;

static void set_err(Parser *p, const char *msg)
{
    if (p->err_buf != NULL && p->err_cap > 0 && p->err_buf[0] == '\0') {
        size_t offset = (size_t)(p->cur - p->start);
        snprintf(p->err_buf, p->err_cap, "JSON error at byte %zu: %s", offset, msg);
    }
}

static void skip_ws(Parser *p)
{
    while (*p->cur == ' ' || *p->cur == '\t' || *p->cur == '\n' || *p->cur == '\r') {
        p->cur++;
    }
}

static void free_children(SimJsonValue *v)
{
    if (v == NULL) {
        return;
    }
    if (v->type == SIM_JSON_STRING) {
        free(v->str_val);
    } else if (v->type == SIM_JSON_ARRAY) {
        for (size_t i = 0; i < v->count; ++i) {
            free_children(&v->items[i]);
        }
        free(v->items);
    } else if (v->type == SIM_JSON_OBJECT) {
        for (size_t i = 0; i < v->count; ++i) {
            free(v->keys[i]);
            free_children(&v->items[i]);
        }
        free(v->keys);
        free(v->items);
    }
}

void sim_json_free(SimJsonValue *v)
{
    if (v == NULL) {
        return;
    }
    free_children(v);
    free(v);
}

static int parse_value(Parser *p, SimJsonValue *out);

static int parse_string_raw(Parser *p, char **str_out)
{
    if (*p->cur != '"') {
        set_err(p, "expected '\"'");
        return 0;
    }
    p->cur++;
    size_t cap = 32;
    size_t len = 0;
    char *buf = (char *)malloc(cap);
    if (!buf) {
        set_err(p, "out of memory");
        return 0;
    }
    while (*p->cur != '\0' && *p->cur != '"') {
        unsigned char c = (unsigned char)*p->cur++;
        if (c < 0x20) {
            free(buf);
            set_err(p, "unescaped control character in string");
            return 0;
        }
        if (c == '\\') {
            char esc = *p->cur++;
            switch (esc) {
            case '"':  c = '"'; break;
            case '\\': c = '\\'; break;
            case '/':  c = '/'; break;
            case 'b':  c = '\b'; break;
            case 'f':  c = '\f'; break;
            case 'n':  c = '\n'; break;
            case 'r':  c = '\r'; break;
            case 't':  c = '\t'; break;
            case 'u': {
                unsigned code = 0;
                for (int i = 0; i < 4; ++i) {
                    char hx = *p->cur++;
                    if (!isxdigit((unsigned char)hx)) {
                        free(buf);
                        set_err(p, "invalid \\uXXXX escape");
                        return 0;
                    }
                    code <<= 4;
                    if (hx >= '0' && hx <= '9') code |= (unsigned)(hx - '0');
                    else if (hx >= 'a' && hx <= 'f') code |= (unsigned)(hx - 'a' + 10);
                    else code |= (unsigned)(hx - 'A' + 10);
                }
                c = (unsigned char)(code & 0xffu);
                break;
            }
            default:
                free(buf);
                set_err(p, "invalid escape sequence");
                return 0;
            }
        }
        if (len + 2 > cap) {
            cap *= 2;
            char *nb = (char *)realloc(buf, cap);
            if (!nb) {
                free(buf);
                set_err(p, "out of memory");
                return 0;
            }
            buf = nb;
        }
        buf[len++] = (char)c;
    }
    if (*p->cur != '"') {
        free(buf);
        set_err(p, "unterminated string");
        return 0;
    }
    p->cur++;
    buf[len] = '\0';
    *str_out = buf;
    return 1;
}

static int parse_number(Parser *p, SimJsonValue *out)
{
    const char *start = p->cur;
    if (*p->cur == '-') {
        p->cur++;
    }
    if (*p->cur == '0') {
        p->cur++;
        if (isdigit((unsigned char)*p->cur)) {
            set_err(p, "leading zero in number");
            return 0;
        }
    } else if (isdigit((unsigned char)*p->cur)) {
        while (isdigit((unsigned char)*p->cur)) {
            p->cur++;
        }
    } else {
        set_err(p, "invalid number");
        return 0;
    }
    if (*p->cur == '.') {
        p->cur++;
        if (!isdigit((unsigned char)*p->cur)) {
            set_err(p, "expected digit after decimal point");
            return 0;
        }
        while (isdigit((unsigned char)*p->cur)) {
            p->cur++;
        }
    }
    if (*p->cur == 'e' || *p->cur == 'E') {
        p->cur++;
        if (*p->cur == '+' || *p->cur == '-') {
            p->cur++;
        }
        if (!isdigit((unsigned char)*p->cur)) {
            set_err(p, "expected digit in exponent");
            return 0;
        }
        while (isdigit((unsigned char)*p->cur)) {
            p->cur++;
        }
    }
    errno = 0;
    char *endptr = NULL;
    double val = strtod(start, &endptr);
    if (errno == ERANGE || endptr != p->cur || !isfinite(val)) {
        set_err(p, "number out of range");
        return 0;
    }
    out->type = SIM_JSON_NUMBER;
    out->num_val = val;
    return 1;
}

static int parse_array(Parser *p, SimJsonValue *out)
{
    p->cur++; /* skip '[' */
    skip_ws(p);
    out->type = SIM_JSON_ARRAY;
    if (*p->cur == ']') {
        p->cur++;
        return 1;
    }
    size_t cap = 4;
    out->items = (SimJsonValue *)calloc(cap, sizeof(SimJsonValue));
    if (!out->items) {
        set_err(p, "out of memory");
        return 0;
    }
    while (1) {
        skip_ws(p);
        if (out->count == cap) {
            size_t next_cap = cap * 2;
            SimJsonValue *ni = (SimJsonValue *)realloc(out->items, next_cap * sizeof(SimJsonValue));
            if (!ni) {
                set_err(p, "out of memory");
                return 0;
            }
            memset(ni + cap, 0, (next_cap - cap) * sizeof(SimJsonValue));
            out->items = ni;
            cap = next_cap;
        }
        if (!parse_value(p, &out->items[out->count])) {
            return 0;
        }
        out->count++;
        skip_ws(p);
        if (*p->cur == ',') {
            p->cur++;
            continue;
        }
        if (*p->cur == ']') {
            p->cur++;
            return 1;
        }
        set_err(p, "expected ',' or ']' in array");
        return 0;
    }
}

static int parse_object(Parser *p, SimJsonValue *out)
{
    p->cur++; /* skip '{' */
    skip_ws(p);
    out->type = SIM_JSON_OBJECT;
    if (*p->cur == '}') {
        p->cur++;
        return 1;
    }
    size_t cap = 8;
    out->keys = (char **)calloc(cap, sizeof(char *));
    out->items = (SimJsonValue *)calloc(cap, sizeof(SimJsonValue));
    if (!out->keys || !out->items) {
        set_err(p, "out of memory");
        return 0;
    }
    while (1) {
        skip_ws(p);
        if (out->count == cap) {
            size_t next_cap = cap * 2;
            char **nk = (char **)realloc(out->keys, next_cap * sizeof(char *));
            if (!nk) {
                set_err(p, "out of memory");
                return 0;
            }
            memset(nk + cap, 0, (next_cap - cap) * sizeof(char *));
            out->keys = nk;
            SimJsonValue *ni = (SimJsonValue *)realloc(out->items, next_cap * sizeof(SimJsonValue));
            if (!ni) {
                set_err(p, "out of memory");
                return 0;
            }
            memset(ni + cap, 0, (next_cap - cap) * sizeof(SimJsonValue));
            out->items = ni;
            cap = next_cap;
        }
        char *key = NULL;
        if (!parse_string_raw(p, &key)) {
            return 0;
        }
        out->keys[out->count] = key;
        skip_ws(p);
        if (*p->cur != ':') {
            out->count++;
            set_err(p, "expected ':' after object key");
            return 0;
        }
        p->cur++;
        skip_ws(p);
        if (!parse_value(p, &out->items[out->count])) {
            out->count++;
            return 0;
        }
        out->count++;
        skip_ws(p);
        if (*p->cur == ',') {
            p->cur++;
            continue;
        }
        if (*p->cur == '}') {
            p->cur++;
            return 1;
        }
        set_err(p, "expected ',' or '}' in object");
        return 0;
    }
}

static int parse_value(Parser *p, SimJsonValue *out)
{
    if (p->depth >= 64) {
        set_err(p, "maximum JSON nesting depth exceeded");
        return 0;
    }
    p->depth++;
    skip_ws(p);
    int ok = 0;
    char c = *p->cur;
    if (c == '"') {
        out->type = SIM_JSON_STRING;
        ok = parse_string_raw(p, &out->str_val);
    } else if (c == '{') {
        ok = parse_object(p, out);
    } else if (c == '[') {
        ok = parse_array(p, out);
    } else if (c == 't' && strncmp(p->cur, "true", 4) == 0) {
        p->cur += 4;
        out->type = SIM_JSON_BOOL;
        out->bool_val = 1;
        ok = 1;
    } else if (c == 'f' && strncmp(p->cur, "false", 5) == 0) {
        p->cur += 5;
        out->type = SIM_JSON_BOOL;
        out->bool_val = 0;
        ok = 1;
    } else if (c == 'n' && strncmp(p->cur, "null", 4) == 0) {
        p->cur += 4;
        out->type = SIM_JSON_NULL;
        ok = 1;
    } else if (c == '-' || isdigit((unsigned char)c)) {
        ok = parse_number(p, out);
    } else {
        set_err(p, "unexpected token");
    }
    p->depth--;
    return ok;
}

int sim_json_parse(const char *text, SimJsonValue **out,
                   char *err_buf, size_t err_cap)
{
    if (err_buf != NULL && err_cap > 0) {
        err_buf[0] = '\0';
    }
    if (text == NULL || out == NULL) {
        if (err_buf && err_cap) {
            snprintf(err_buf, err_cap, "null argument");
        }
        return 0;
    }
    SimJsonValue *root = (SimJsonValue *)calloc(1, sizeof(SimJsonValue));
    if (!root) {
        return 0;
    }
    Parser p = {.start = text, .cur = text, .err_buf = err_buf, .err_cap = err_cap, .depth = 0};
    if (!parse_value(&p, root)) {
        sim_json_free(root);
        return 0;
    }
    skip_ws(&p);
    if (*p.cur != '\0') {
        set_err(&p, "trailing characters after JSON root");
        sim_json_free(root);
        return 0;
    }
    *out = root;
    return 1;
}

int sim_json_load_file(const char *path, SimJsonValue **out,
                       char *err_buf, size_t err_cap)
{
    if (err_buf != NULL && err_cap > 0) {
        err_buf[0] = '\0';
    }
    if (path == NULL || out == NULL) {
        return 0;
    }
    FILE *fp = fopen(path, "rb");
    if (!fp) {
        if (err_buf && err_cap) {
            snprintf(err_buf, err_cap, "cannot open JSON file '%s': %s", path, strerror(errno));
        }
        return 0;
    }
    if (fseek(fp, 0, SEEK_END) != 0) {
        fclose(fp);
        return 0;
    }
    long size = ftell(fp);
    if (size < 0 || fseek(fp, 0, SEEK_SET) != 0) {
        fclose(fp);
        return 0;
    }
    char *buf = (char *)malloc((size_t)size + 1);
    if (!buf) {
        fclose(fp);
        return 0;
    }
    size_t nread = fread(buf, 1, (size_t)size, fp);
    fclose(fp);
    if (nread != (size_t)size) {
        free(buf);
        if (err_buf && err_cap) {
            snprintf(err_buf, err_cap, "failed to read JSON file '%s'", path);
        }
        return 0;
    }
    buf[size] = '\0';
    int ok = sim_json_parse(buf, out, err_buf, err_cap);
    free(buf);
    return ok;
}

const SimJsonValue *sim_json_get(const SimJsonValue *obj, const char *key)
{
    if (obj == NULL || obj->type != SIM_JSON_OBJECT || key == NULL) {
        return NULL;
    }
    for (size_t i = 0; i < obj->count; ++i) {
        if (strcmp(obj->keys[i], key) == 0) {
            return &obj->items[i];
        }
    }
    return NULL;
}

const SimJsonValue *sim_json_path(const SimJsonValue *root, const char *dot_path)
{
    if (root == NULL || dot_path == NULL || dot_path[0] == '\0') {
        return root;
    }
    const SimJsonValue *cur = root;
    const char *p = dot_path;
    while (*p != '\0' && cur != NULL) {
        const char *dot = strchr(p, '.');
        size_t seg_len = dot ? (size_t)(dot - p) : strlen(p);
        char key[128];
        if (seg_len == 0 || seg_len >= sizeof(key)) {
            return NULL;
        }
        memcpy(key, p, seg_len);
        key[seg_len] = '\0';
        cur = sim_json_get(cur, key);
        if (!dot) {
            break;
        }
        p = dot + 1;
    }
    return cur;
}

int sim_json_get_double(const SimJsonValue *obj, const char *key, double *out)
{
    const SimJsonValue *v = sim_json_get(obj, key);
    if (v == NULL) {
        return 0;
    }
    if (v->type != SIM_JSON_NUMBER || !isfinite(v->num_val)) {
        return -1;
    }
    *out = v->num_val;
    return 1;
}

int sim_json_get_int(const SimJsonValue *obj, const char *key, int *out)
{
    const SimJsonValue *v = sim_json_get(obj, key);
    if (v == NULL) {
        return 0;
    }
    if (v->type != SIM_JSON_NUMBER || !isfinite(v->num_val) ||
        floor(v->num_val) != v->num_val ||
        v->num_val < -2147483648.0 || v->num_val > 2147483647.0) {
        return -1;
    }
    *out = (int)v->num_val;
    return 1;
}

int sim_json_get_bool(const SimJsonValue *obj, const char *key, int *out)
{
    const SimJsonValue *v = sim_json_get(obj, key);
    if (v == NULL) {
        return 0;
    }
    if (v->type == SIM_JSON_BOOL) {
        *out = v->bool_val ? 1 : 0;
        return 1;
    }
    if (v->type == SIM_JSON_NUMBER && (v->num_val == 0.0 || v->num_val == 1.0)) {
        *out = v->num_val != 0.0 ? 1 : 0;
        return 1;
    }
    return -1;
}

int sim_json_get_string(const SimJsonValue *obj, const char *key, const char **out)
{
    const SimJsonValue *v = sim_json_get(obj, key);
    if (v == NULL) {
        return 0;
    }
    if (v->type != SIM_JSON_STRING) {
        return -1;
    }
    *out = v->str_val;
    return 1;
}
