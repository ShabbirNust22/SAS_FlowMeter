"""Modbus RTU access for the flowmeter: port detection, register decoding,
a real reader (PyModbus) and a simulator with the same interface."""
from __future__ import annotations

import json
import math
import random
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

import serial.tools.list_ports as list_ports

BASE = Path(__file__).parent
CONFIG_FILE = BASE / "config.json"


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- ports ----
def available_ports() -> list[dict]:
    """All serial ports, USB-RS485 adapters (FTDI/CH340/CP210x/PL2303) first."""
    hints = ("usb", "ch340", "ch341", "cp210", "ftdi", "ft232", "pl2303", "serial", "rs485")
    out = []
    for p in list_ports.comports():
        text = f"{p.description} {p.manufacturer or ''} {p.hwid}".lower()
        out.append({"port": p.device, "description": p.description,
                    "likely_usb_serial": any(h in text for h in hints)})
    out.sort(key=lambda d: (not d["likely_usb_serial"], d["port"]))
    return out


# ------------------------------------------------------------- decoding ----
def _client(port, baud, parity, stopbits, bytesize, timeout):
    from pymodbus.client import ModbusSerialClient
    return ModbusSerialClient(port=port, baudrate=baud, parity=parity,
                              stopbits=stopbits, bytesize=bytesize, timeout=timeout)


def _read(client, function: int, address: int, count: int, slave: int):
    """Read registers; works with pymodbus 3.x before and after the slave -> device_id rename."""
    fn = client.read_holding_registers if function == 3 else client.read_input_registers
    try:
        return fn(address, count=count, device_id=slave)
    except TypeError:
        return fn(address, count=count, slave=slave)


def decode(regs: list[int], dtype: str, word_order: str = "big") -> float:
    if dtype in ("uint16", "int16"):
        v = regs[0]
        return float(v - 65536 if dtype == "int16" and v > 32767 else v)
    hi, lo = (regs[0], regs[1]) if word_order == "big" else (regs[1], regs[0])
    raw = struct.pack(">HH", hi, lo)
    fmt = {"float32": ">f", "uint32": ">I", "int32": ">i"}[dtype]
    return float(struct.unpack(fmt, raw)[0])


def _words(dtype: str) -> int:
    return 1 if dtype in ("uint16", "int16") else 2


def decode_status(word: int, bit_names: dict) -> list[str]:
    return [name for bit, name in bit_names.items() if int(word) >> int(bit) & 1]


# --------------------------------------------------------------- readers ---
@dataclass
class Diagnostics:
    connected: bool = False
    port: str = ""
    baudrate: int = 0
    parity: str = "N"
    slave_id: int = 0
    poll_interval_s: float = 0.0
    polls_ok: int = 0
    polls_failed: int = 0
    last_error: str = ""
    last_poll_ms: float = 0.0
    last_ok_ts: float = 0.0


class ModbusReader:
    """Reads the register map in config.json from a real meter."""

    def __init__(self, cfg: dict, port: str, baud: int, parity: str, slave_id: int, interval: float):
        s = cfg["serial"]
        self.cfg = cfg
        self.client = _client(port, baud, parity, s["stopbits"], s["bytesize"], s["timeout"])
        self.slave = slave_id
        self.diag = Diagnostics(port=port, baudrate=baud, parity=parity,
                                slave_id=slave_id, poll_interval_s=interval)

    def connect(self) -> bool:
        ok = bool(self.client.connect())
        self.diag.connected = ok
        if not ok:
            self.diag.last_error = f"Cannot open {self.diag.port}"
        return ok

    def close(self):
        try:
            self.client.close()
        finally:
            self.diag.connected = False

    def read(self) -> dict | None:
        """One poll. Returns {name: value, ...} or None on failure."""
        t0 = time.perf_counter()
        values: dict = {}
        try:
            for name, r in self.cfg["registers"].items():
                rr = _read(self.client, r["function"], r["address"], _words(r["type"]), self.slave)
                if rr.isError():
                    raise IOError(f"{name} @addr {r['address']}: meter replied with error {rr}")
                need = _words(r["type"])
                got = len(getattr(rr, "registers", []) or [])
                if got < need:
                    raise IOError(f"{name} @addr {r['address']}: asked {need} register(s), meter returned {got}. "
                                  "Wrong address/type in config.json, or meter does not support this read.")
                values[name] = decode(rr.registers, r["type"], r.get("word_order", "big")) * r.get("scale", 1.0)
        except Exception as e:  # noqa: BLE001 - any link problem counts as a failed poll
            self.diag.polls_failed += 1
            self.diag.last_error = str(e)[:160]
            self.diag.last_poll_ms = (time.perf_counter() - t0) * 1000
            return None
        self.diag.polls_ok += 1
        self.diag.last_ok_ts = time.time()
        self.diag.last_poll_ms = (time.perf_counter() - t0) * 1000
        self.diag.last_error = ""
        return values


class SimulatedReader:
    """Same interface as ModbusReader, no hardware needed (demo / development)."""

    def __init__(self, cfg: dict, interval: float):
        self.cfg = cfg
        self.t0 = time.time()
        self.total = 1250.0
        self.last = time.time()
        self.noise = 0.0
        self.diag = Diagnostics(connected=True, port="SIMULATOR", baudrate=9600,
                                slave_id=1, poll_interval_s=interval)

    def connect(self) -> bool:
        return True

    def close(self):
        self.diag.connected = False

    def read(self) -> dict:
        now = time.time()
        dt = now - self.last
        self.last = now
        self.noise = 0.85 * self.noise + random.gauss(0, 0.9)
        q = 45 + 30 * math.tanh(3 * math.sin(2 * math.pi * (now - self.t0) / 300)) + self.noise
        q = min(max(q, 0.0), 100.0)
        self.total += q * dt / 3600
        qmax = self.cfg["meter"]["q_max_m3h"]
        status = 0b10 if q > qmax else 0
        self.diag.polls_ok += 1
        self.diag.last_ok_ts = now
        self.diag.last_poll_ms = random.uniform(18, 35)
        return {"flow_m3h": q, "totalizer_m3": self.total,
                "current_mA": 4 + 16 * q / qmax, "status_word": float(status)}


# ------------------------------------------------------------ autodetect ---
def autodetect(cfg: dict, ports: list[str] | None = None, progress=None) -> dict | None:
    """Try every port / baud / parity / slave id until the probe register answers.
    Returns {'port','baud','parity','slave'} or None."""
    ad = cfg["autodetect"]
    probe = cfg["registers"][ad["probe_register"]]
    ports = ports or [p["port"] for p in available_ports() if p["likely_usb_serial"]] \
        or [p["port"] for p in available_ports()]
    s = cfg["serial"]
    for port in ports:
        for baud in ad["baudrates"]:
            for parity in ad["parities"]:
                c = _client(port, baud, parity, s["stopbits"], s["bytesize"], 0.35)
                if not c.connect():
                    continue
                try:
                    for sid in ad["slave_ids"]:
                        if progress:
                            progress(f"{port}  {baud} {parity}  slave {sid}")
                        try:
                            rr = _read(c, probe["function"], probe["address"], _words(probe["type"]), sid)
                            if not rr.isError():
                                return {"port": port, "baud": baud, "parity": parity, "slave": sid}
                        except Exception:  # noqa: BLE001
                            pass
                finally:
                    c.close()
    return None
