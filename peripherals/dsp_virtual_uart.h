#ifndef SIM_PERIPHERALS_DSP_VIRTUAL_UART_H
#define SIM_PERIPHERALS_DSP_VIRTUAL_UART_H

/*
 * SIM_YS Virtual Host UART / RS485 Byte-Stream & Modbus-RTU Protocol SIL
 *
 * Pure C99, zero dynamic allocation. Provides:
 *   - Fixed 256-byte RX/TX ring buffers with baud-rate byte timing
 *   - RS485 half-duplex DE/RE direction-turnaround timing & early-drop detection
 *   - Fault injection: drop next N RX bytes, XOR-corrupt next RX byte
 *   - Communication watchdog timeout tracking
 *   - Standard Modbus-RTU CRC16 (poly 0xA001, init 0xFFFF) & FC03/FC06 helpers
 */

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    DSP_UART_RING_CAP = 256
};

typedef struct {
    double baud_hz;            /* Default 115200.0 */
    uint8_t bits_per_byte;     /* Default 10 (8N1) */
    int rs485_half_duplex;     /* 1 = enforce DE/RE turnaround */
    double rs485_turnaround_s; /* Guard time after DE de-assert [s] */
    double watchdog_timeout_s; /* <=0 disables bus timeout watchdog */
} DspVirtualUartCfg;

typedef struct {
    uint8_t data[DSP_UART_RING_CAP];
    double ready_t[DSP_UART_RING_CAP];
    size_t head;
    size_t tail;
    size_t count;
} DspUartRing;

typedef struct {
    DspVirtualUartCfg cfg;
    double byte_time_s;

    /* Host -> MCU wire queue (with per-byte arrival timestamps) */
    DspUartRing rx_wire;
    /* Bytes that have arrived in MCU RX FIFO */
    DspUartRing mcu_rx;

    /* MCU -> Host wire queue (with per-byte completion timestamps) */
    DspUartRing tx_wire;

    double last_rx_schedule_t;
    double last_tx_schedule_t;
    double last_rx_arrival_t;
    double last_now_t;

    int rs485_de;
    double rs485_de_change_t;
    int watchdog_expired;
    int has_seen_rx;

    /* Fault injection state */
    uint32_t drop_next_rx_count;
    int corrupt_next_rx_pending;
    uint8_t corrupt_next_rx_xor;

    /* Diagnostic counters */
    uint32_t rx_bytes_delivered;
    uint32_t tx_bytes_sent;
    uint32_t rx_bytes_dropped;
    uint32_t rx_bytes_corrupted;
    uint32_t rs485_tx_truncated_count;
    uint32_t rx_overrun_count;
    uint32_t tx_overrun_count;
} DspVirtualUart;

DspVirtualUartCfg dsp_uart_default_cfg(void);
void dsp_uart_init(DspVirtualUart *u, const DspVirtualUartCfg *cfg);
void dsp_uart_set_baud(DspVirtualUart *u, double baud_hz, uint8_t bits_per_byte);

/* Host-side transport API */
size_t dsp_uart_host_send_bytes(DspVirtualUart *u, const uint8_t *data,
                                size_t len, double t_now_s);
size_t dsp_uart_host_poll_tx(DspVirtualUart *u, uint8_t *out, size_t cap);
void dsp_uart_step(DspVirtualUart *u, double t_now_s);

/* Fault injection helpers */
void dsp_uart_inject_drop_next_rx(DspVirtualUart *u, uint32_t count);
void dsp_uart_inject_corrupt_next_rx_xor(DspVirtualUart *u, uint8_t xor_mask);

/* MCU-side peripheral API */
size_t dsp_uart_mcu_rx_count(const DspVirtualUart *u);
int dsp_uart_mcu_read_byte(DspVirtualUart *u, uint8_t *out);
int dsp_uart_mcu_write_byte(DspVirtualUart *u, uint8_t byte);
int dsp_uart_mcu_tx_busy(const DspVirtualUart *u);
void dsp_uart_mcu_set_rs485_de(DspVirtualUart *u, int de_high);

/* Modbus-RTU / CRC16 helpers (pure C99, zero-malloc) */
uint16_t dsp_modbus_crc16(const uint8_t *buf, size_t len);
size_t dsp_modbus_build_fc03_req(uint8_t *out, size_t cap, uint8_t slave,
                                 uint16_t reg_addr, uint16_t reg_count);
size_t dsp_modbus_build_fc06_req(uint8_t *out, size_t cap, uint8_t slave,
                                 uint16_t reg_addr, uint16_t value);
int dsp_modbus_verify_crc(const uint8_t *frame, size_t len);

#ifdef __cplusplus
}
#endif

#endif /* SIM_PERIPHERALS_DSP_VIRTUAL_UART_H */
