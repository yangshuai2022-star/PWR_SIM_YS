#!/usr/bin/env python3
"""
virtual_uart_bridge.py — Phase 2 POSIX PTY / local TCP bridge for SIM_YS DspVirtualUart.

Exposes a real OS PTY slave device (e.g. /dev/ttysXXX) or local TCP socket that connects
unmodified external PC host software (Modbus Poll, pyserial, minicom) to a running
SIM_YS binary launched with `--live-pipe`.

Usage:
    python3 tools/virtual_uart_bridge.py --sim-bin <path> [--tcp 127.0.0.1:15020]
    python3 tools/virtual_uart_bridge.py --self-test --sim-bin <path>
"""

from __future__ import annotations

import argparse
import os
import pty
import select
import socket
import struct
import subprocess
import sys
import termios
import time
import tty


def modbus_crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def build_fc03(slave: int, reg_addr: int, count: int) -> bytes:
    body = struct.pack(">BBHH", slave, 0x03, reg_addr, count)
    crc = modbus_crc16(body)
    return body + struct.pack("<H", crc)


def build_fc06(slave: int, reg_addr: int, value: int) -> bytes:
    body = struct.pack(">BBHH", slave, 0x06, reg_addr, value)
    crc = modbus_crc16(body)
    return body + struct.pack("<H", crc)


def verify_crc(frame: bytes) -> bool:
    if len(frame) < 4:
        return False
    calc = modbus_crc16(frame[:-2])
    recv = struct.unpack("<H", frame[-2:])[0]
    return calc == recv


def _read_exact(fd: int, n: int, timeout_s: float = 2.0) -> bytes:
    buf = bytearray()
    deadline = time.monotonic() + timeout_s
    while len(buf) < n and time.monotonic() < deadline:
        rem = max(0.01, deadline - time.monotonic())
        r, _, _ = select.select([fd], [], [], rem)
        if r:
            chunk = os.read(fd, n - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
    return bytes(buf)


def _configure_raw_pty(fd: int) -> None:
    attrs = termios.tcgetattr(fd)
    tty.setraw(fd)
    attrs = termios.tcgetattr(fd)
    attrs[3] &= ~(termios.ECHO | termios.ICANON | termios.ISIG)
    termios.tcsetattr(fd, termios.TCSANOW, attrs)


def _pump_pty(proc: subprocess.Popen[bytes], master_fd: int, done_flag: list[bool]) -> None:
    assert proc.stdin is not None and proc.stdout is not None
    sim_out_fd = proc.stdout.fileno()
    os.set_blocking(sim_out_fd, False)
    os.set_blocking(master_fd, False)
    sim_buf = bytearray()
    start = time.monotonic()
    while time.monotonic() - start < 20.0:
        rlist = [master_fd, sim_out_fd]
        r, _, _ = select.select(rlist, [], [], 0.02)
        if master_fd in r:
            try:
                data = os.read(master_fd, 256)
                if data:
                    proc.stdin.write(f"RX:{data.hex()}\n".encode("ascii"))
                    proc.stdin.flush()
            except BlockingIOError:
                pass
            except OSError:
                break
        if sim_out_fd in r:
            try:
                chunk = os.read(sim_out_fd, 4096)
                if not chunk:
                    done_flag[0] = True
                    break
                sim_buf.extend(chunk)
            except BlockingIOError:
                pass
        while b"\n" in sim_buf:
            idx = sim_buf.index(b"\n")
            line = bytes(sim_buf[:idx]).decode("utf-8", errors="replace").strip()
            del sim_buf[: idx + 1]
            if line.startswith("TX:"):
                raw = bytes.fromhex(line[3:])
                os.write(master_fd, raw)
            elif line.startswith("DONE"):
                print(f"[bridge] {line}", flush=True)
                done_flag[0] = True
                return
        if proc.poll() is not None and not sim_buf:
            done_flag[0] = True
            return


def run_self_test(sim_bin: str) -> int:
    import threading

    master_fd, slave_fd = pty.openpty()
    _configure_raw_pty(slave_fd)
    try:
        slave_name = os.ttyname(slave_fd)
    except OSError:
        slave_name = f"<pty-fd:{slave_fd}>"
    print(f"[self-test] PTY_SLAVE={slave_name}", flush=True)

    proc = subprocess.Popen(
        [sim_bin, "--live-pipe", "--t-stop-ms", "14"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    done_flag = [False]
    pump = threading.Thread(target=_pump_pty, args=(proc, master_fd, done_flag), daemon=True)
    pump.start()

    try:
        # 1. FC03 read telemetry (~48 V)
        time.sleep(0.05)
        os.write(slave_fd, build_fc03(1, 0x0010, 4))
        resp1 = _read_exact(slave_fd, 13, 3.0)
        assert len(resp1) == 13 and verify_crc(resp1) and resp1[1] == 0x03, f"Bad FC03 #1: {resp1.hex()}"
        v48 = struct.unpack(">H", resp1[3:5])[0] / 100.0
        assert 46.5 <= v48 <= 49.5, f"Unexpected Vout #1: {v48}"
        print(f"[self-test] FC03 #1 PASS: Vout={v48:.2f} V", flush=True)

        # 2. FC06 write VOUT_REF = 5200 (52.00 V)
        os.write(slave_fd, build_fc06(1, 0x0001, 5200))
        resp2 = _read_exact(slave_fd, 8, 3.0)
        assert len(resp2) == 8 and verify_crc(resp2) and resp2[1] == 0x06, f"Bad FC06 52V: {resp2.hex()}"
        print("[self-test] FC06 52V PASS", flush=True)

        # 3. Allow sim time to ramp to 52 V, then inject bad-CRC FC06 (30.00 V)
        time.sleep(0.15)
        bad = bytearray(build_fc06(1, 0x0001, 3000))
        bad[-1] ^= 0xFF
        os.write(slave_fd, bytes(bad))
        time.sleep(0.05)

        # 4. FC03 read telemetry (expect ~52 V and bad_crc_cnt == 1)
        os.write(slave_fd, build_fc03(1, 0x0010, 4))
        resp3 = _read_exact(slave_fd, 13, 3.0)
        assert len(resp3) == 13 and verify_crc(resp3) and resp3[1] == 0x03, f"Bad FC03 #2: {resp3.hex()}"
        v52 = struct.unpack(">H", resp3[3:5])[0] / 100.0
        bcrc = struct.unpack(">H", resp3[9:11])[0]
        assert 50.5 <= v52 <= 53.5 and bcrc == 1, f"Unexpected FC03 #2: V={v52}, bad_crc={bcrc}"
        print(f"[self-test] FC03 #2 PASS: Vout={v52:.2f} V, bad_crc_cnt={bcrc}", flush=True)

        # 5. FC06 shutdown RUN_CMD = 0
        os.write(slave_fd, build_fc06(1, 0x0002, 0))
        resp4 = _read_exact(slave_fd, 8, 3.0)
        assert len(resp4) == 8 and verify_crc(resp4) and resp4[1] == 0x06, f"Bad FC06 STOP: {resp4.hex()}"
        print("[self-test] FC06 STOP PASS", flush=True)

        if proc.stdin:
            proc.stdin.write(b"STOP\n")
            proc.stdin.flush()
        proc.wait(timeout=5.0)
        pump.join(timeout=2.0)
        print("[self-test] PTY_MODBUS_SIL ALL PASS", flush=True)
        return 0
    finally:
        if proc.poll() is None:
            proc.kill()
        os.close(slave_fd)
        os.close(master_fd)


def run_interactive(sim_bin: str, tcp_addr: str | None) -> int:
    if tcp_addr:
        host, port_s = tcp_addr.rsplit(":", 1)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, int(port_s)))
        srv.listen(1)
        print(f"[bridge] Listening TCP {host}:{port_s}", flush=True)
        conn, addr = srv.accept()
        print(f"[bridge] Client connected from {addr}", flush=True)
        proc = subprocess.Popen(
            [sim_bin, "--live-pipe", "--t-stop-ms", "1000"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None
        sim_out_fd = proc.stdout.fileno()
        os.set_blocking(sim_out_fd, False)
        conn.setblocking(False)
        sim_buf = bytearray()
        try:
            while proc.poll() is None:
                r, _, _ = select.select([conn, sim_out_fd], [], [], 0.02)
                if conn in r:
                    data = conn.recv(256)
                    if not data:
                        break
                    proc.stdin.write(f"RX:{data.hex()}\n".encode("ascii"))
                    proc.stdin.flush()
                if sim_out_fd in r:
                    chunk = os.read(sim_out_fd, 4096)
                    if not chunk:
                        break
                    sim_buf.extend(chunk)
                    while b"\n" in sim_buf:
                        idx = sim_buf.index(b"\n")
                        line = bytes(sim_buf[:idx]).decode("utf-8", errors="replace").strip()
                        del sim_buf[: idx + 1]
                        if line.startswith("TX:"):
                            conn.sendall(bytes.fromhex(line[3:]))
                        elif line.startswith("DONE"):
                            print(f"[bridge] {line}", flush=True)
                            return 0
        finally:
            conn.close()
            srv.close()
            if proc.poll() is None:
                proc.terminate()
        return 0

    master_fd, slave_fd = pty.openpty()
    _configure_raw_pty(slave_fd)
    try:
        slave_name = os.ttyname(slave_fd)
    except OSError:
        slave_name = f"<pty-fd:{slave_fd}>"
    print(f"PTY_SLAVE={slave_name}", flush=True)
    proc = subprocess.Popen(
        [sim_bin, "--live-pipe", "--t-stop-ms", "1000"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    done_flag = [False]
    try:
        _pump_pty(proc, master_fd, done_flag)
    finally:
        if proc.poll() is None:
            proc.terminate()
        os.close(slave_fd)
        os.close(master_fd)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="SIM_YS Phase 2 PTY/TCP Virtual UART Bridge")
    parser.add_argument("--sim-bin", required=True, help="Path to SIM_YS binary supporting --live-pipe")
    parser.add_argument("--tcp", default=None, help="Bind local TCP socket host:port instead of PTY")
    parser.add_argument("--self-test", action="store_true", help="Run automated PTY Modbus-RTU self-test")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test(args.sim_bin)
    return run_interactive(args.sim_bin, args.tcp)


if __name__ == "__main__":
    raise SystemExit(main())
