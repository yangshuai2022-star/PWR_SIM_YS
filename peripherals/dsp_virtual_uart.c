#include "dsp_virtual_uart.h"

#include <string.h>

static int ring_push(DspUartRing *r, uint8_t b, double ready_t)
{
    if (r->count >= DSP_UART_RING_CAP) {
        return 0;
    }
    r->data[r->head] = b;
    r->ready_t[r->head] = ready_t;
    r->head = (r->head + 1u) % DSP_UART_RING_CAP;
    r->count++;
    return 1;
}

static int ring_peek_time(const DspUartRing *r, double *ready_t_out)
{
    if (r->count == 0u) return 0;
    if (ready_t_out != NULL) *ready_t_out = r->ready_t[r->tail];
    return 1;
}

static int ring_pop(DspUartRing *r, uint8_t *out, double *ready_t_out)
{
    if (r->count == 0u) return 0;
    if (out != NULL) *out = r->data[r->tail];
    if (ready_t_out != NULL) *ready_t_out = r->ready_t[r->tail];
    r->tail = (r->tail + 1u) % DSP_UART_RING_CAP;
    r->count--;
    return 1;
}

DspVirtualUartCfg dsp_uart_default_cfg(void)
{
    DspVirtualUartCfg cfg;
    cfg.baud_hz = 115200.0;
    cfg.bits_per_byte = 10u;
    cfg.rs485_half_duplex = 0;
    cfg.rs485_turnaround_s = 20.0e-6;
    cfg.watchdog_timeout_s = 0.0;
    return cfg;
}

void dsp_uart_set_baud(DspVirtualUart *u, double baud_hz, uint8_t bits_per_byte)
{
    double b = (baud_hz > 0.0) ? baud_hz : 115200.0;
    uint8_t nbits = (bits_per_byte >= 8u && bits_per_byte <= 12u) ? bits_per_byte : 10u;
    u->cfg.baud_hz = b;
    u->cfg.bits_per_byte = nbits;
    u->byte_time_s = (double)nbits / b;
}

void dsp_uart_init(DspVirtualUart *u, const DspVirtualUartCfg *cfg)
{
    memset(u, 0, sizeof(*u));
    if (cfg != NULL) {
        u->cfg = *cfg;
    } else {
        u->cfg = dsp_uart_default_cfg();
    }
    dsp_uart_set_baud(u, u->cfg.baud_hz, u->cfg.bits_per_byte);
}

void dsp_uart_inject_drop_next_rx(DspVirtualUart *u, uint32_t count)
{
    u->drop_next_rx_count += count;
}

void dsp_uart_inject_corrupt_next_rx_xor(DspVirtualUart *u, uint8_t xor_mask)
{
    u->corrupt_next_rx_pending = 1;
    u->corrupt_next_rx_xor = xor_mask;
}

size_t dsp_uart_host_send_bytes(DspVirtualUart *u, const uint8_t *data,
                                size_t len, double t_now_s)
{
    if (data == NULL || len == 0u) return 0u;
    size_t queued = 0u;
    double base_t = (t_now_s > u->last_rx_schedule_t) ? t_now_s : u->last_rx_schedule_t;
    u->last_now_t = (t_now_s > u->last_now_t) ? t_now_s : u->last_now_t;

    for (size_t i = 0u; i < len; ++i) {
        if (u->drop_next_rx_count > 0u) {
            u->drop_next_rx_count--;
            u->rx_bytes_dropped++;
            continue;
        }
        uint8_t b = data[i];
        if (u->corrupt_next_rx_pending) {
            b ^= u->corrupt_next_rx_xor;
            u->corrupt_next_rx_pending = 0;
            u->rx_bytes_corrupted++;
        }
        double arrive_t = base_t + (double)(queued + 1u) * u->byte_time_s;
        if (!ring_push(&u->rx_wire, b, arrive_t)) {
            u->rx_overrun_count++;
            break;
        }
        queued++;
        u->last_rx_schedule_t = arrive_t;
    }
    return queued;
}

void dsp_uart_step(DspVirtualUart *u, double t_now_s)
{
    if (t_now_s > u->last_now_t) {
        u->last_now_t = t_now_s;
    }

    double ready_t = 0.0;
    while (ring_peek_time(&u->rx_wire, &ready_t) && ready_t <= t_now_s) {
        uint8_t b = 0u;
        ring_pop(&u->rx_wire, &b, &ready_t);
        if (ring_push(&u->mcu_rx, b, ready_t)) {
            u->rx_bytes_delivered++;
            u->last_rx_arrival_t = ready_t;
            u->has_seen_rx = 1;
            u->watchdog_expired = 0;
        } else {
            u->rx_overrun_count++;
        }
    }

    if (u->cfg.watchdog_timeout_s > 0.0) {
        double ref_t = u->has_seen_rx ? u->last_rx_arrival_t : 0.0;
        if ((t_now_s - ref_t) >= u->cfg.watchdog_timeout_s) {
            u->watchdog_expired = 1;
        }
    }
}

size_t dsp_uart_host_poll_tx(DspVirtualUart *u, uint8_t *out, size_t cap)
{
    if (out == NULL || cap == 0u) return 0u;
    size_t read_n = 0u;
    double ready_t = 0.0;
    while (read_n < cap && ring_peek_time(&u->tx_wire, &ready_t) &&
           ready_t <= u->last_now_t) {
        uint8_t b = 0u;
        ring_pop(&u->tx_wire, &b, NULL);
        out[read_n++] = b;
    }
    return read_n;
}

size_t dsp_uart_mcu_rx_count(const DspVirtualUart *u)
{
    return u->mcu_rx.count;
}

int dsp_uart_mcu_read_byte(DspVirtualUart *u, uint8_t *out)
{
    return ring_pop(&u->mcu_rx, out, NULL);
}

int dsp_uart_mcu_write_byte(DspVirtualUart *u, uint8_t byte)
{
    double base_t = (u->last_now_t > u->last_tx_schedule_t)
                        ? u->last_now_t
                        : u->last_tx_schedule_t;
    if (u->cfg.rs485_half_duplex && u->rs485_de == 0) {
        u->rs485_tx_truncated_count++;
        return 0;
    }
    double done_t = base_t + u->byte_time_s;
    if (!ring_push(&u->tx_wire, byte, done_t)) {
        u->tx_overrun_count++;
        return 0;
    }
    u->last_tx_schedule_t = done_t;
    u->tx_bytes_sent++;
    return 1;
}

int dsp_uart_mcu_tx_busy(const DspVirtualUart *u)
{
    return (u->last_tx_schedule_t > u->last_now_t) ? 1 : 0;
}

void dsp_uart_mcu_set_rs485_de(DspVirtualUart *u, int de_high)
{
    int next_de = de_high ? 1 : 0;
    if (u->cfg.rs485_half_duplex && u->rs485_de == 1 && next_de == 0) {
        double min_release = u->last_tx_schedule_t + u->cfg.rs485_turnaround_s;
        if (u->last_now_t < min_release) {
            u->rs485_tx_truncated_count++;
        }
    }
    if (next_de != u->rs485_de) {
        u->rs485_de = next_de;
        u->rs485_de_change_t = u->last_now_t;
    }
}

/* ======================================================================
 * Modbus-RTU / CRC16 (poly 0xA001, init 0xFFFF)
 * ====================================================================== */
uint16_t dsp_modbus_crc16(const uint8_t *buf, size_t len)
{
    uint16_t crc = 0xFFFFu;
    for (size_t i = 0u; i < len; ++i) {
        crc ^= (uint16_t)buf[i];
        for (int b = 0; b < 8; ++b) {
            if ((crc & 0x0001u) != 0u) {
                crc = (uint16_t)((crc >> 1) ^ 0xA001u);
            } else {
                crc = (uint16_t)(crc >> 1);
            }
        }
    }
    return crc;
}

size_t dsp_modbus_build_fc03_req(uint8_t *out, size_t cap, uint8_t slave,
                                 uint16_t reg_addr, uint16_t reg_count)
{
    if (out == NULL || cap < 8u) return 0u;
    out[0] = slave;
    out[1] = 0x03u;
    out[2] = (uint8_t)((reg_addr >> 8) & 0xFFu);
    out[3] = (uint8_t)(reg_addr & 0xFFu);
    out[4] = (uint8_t)((reg_count >> 8) & 0xFFu);
    out[5] = (uint8_t)(reg_count & 0xFFu);
    uint16_t crc = dsp_modbus_crc16(out, 6u);
    out[6] = (uint8_t)(crc & 0xFFu);
    out[7] = (uint8_t)((crc >> 8) & 0xFFu);
    return 8u;
}

size_t dsp_modbus_build_fc06_req(uint8_t *out, size_t cap, uint8_t slave,
                                 uint16_t reg_addr, uint16_t value)
{
    if (out == NULL || cap < 8u) return 0u;
    out[0] = slave;
    out[1] = 0x06u;
    out[2] = (uint8_t)((reg_addr >> 8) & 0xFFu);
    out[3] = (uint8_t)(reg_addr & 0xFFu);
    out[4] = (uint8_t)((value >> 8) & 0xFFu);
    out[5] = (uint8_t)(value & 0xFFu);
    uint16_t crc = dsp_modbus_crc16(out, 6u);
    out[6] = (uint8_t)(crc & 0xFFu);
    out[7] = (uint8_t)((crc >> 8) & 0xFFu);
    return 8u;
}

int dsp_modbus_verify_crc(const uint8_t *frame, size_t len)
{
    if (frame == NULL || len < 4u) return 0;
    uint16_t calc = dsp_modbus_crc16(frame, len - 2u);
    uint16_t recv = (uint16_t)((uint16_t)frame[len - 2u] |
                               ((uint16_t)frame[len - 1u] << 8));
    return (calc == recv) ? 1 : 0;
}
