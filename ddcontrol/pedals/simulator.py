"""Symulowane pedały ESP32-S3 udające port szeregowy (interfejs pyserial).

Odpowiada dokładnie jak `pedals/pedals.ino` (esp32-firmware): te same komendy, kolejność
rozstrzygania, komunikaty błędów, zakresy i zapis do NVS dopiero po `save`. Używane w trybie
demo i w testach - każda zmiana protokołu w firmware musi trafić też tutaj.
"""
from __future__ import annotations

import math
import threading
import time

from . import protocol as p

LIMITS = {f.key: (f.minimum, f.maximum) for f in p.PARAMS}
HX711_HZ = 80.0
BRAKE_ZERO = 123_456      # surowa wartość HX711 bez nacisku (maleje przy nacisku)
GAS_ZERO = 1012           # ADC gazu w spoczynku


def _axis(v: float, lo: float, hi: float) -> int:
    """Jak axisValue w firmware: constrain + map na -127..127."""
    if hi == lo:
        return -127
    x = max(0.0, min(1.0, (v - lo) / (hi - lo)))
    return int(round(-127 + 254 * x))


class SimulatedPedals:
    def __init__(self, hx711_ok: bool = True) -> None:
        self.params = dict(p.DEFAULTS)
        self.nvs: dict[str, int] = {}
        self.hx711_ok = hx711_ok
        self.brake_zero: int | None = BRAKE_ZERO if hx711_ok else None
        self.gas_zero = GAS_ZERO
        self.press = {"brake": None, "gas": None}   # stałe wciśnięcie 0..1 (testy); None = ruch demo
        self.stream = False
        self.closed = False
        self.commands: list[str] = []
        self._out = bytearray()
        self._in = ""
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self._last_sample = 0.0

    # --- interfejs pyserial ----------------------------------------------------------

    @property
    def in_waiting(self) -> int:
        self._check_open()
        self._tick_stream()
        with self._lock:
            return len(self._out)

    def read(self, size: int = 1) -> bytes:
        self._check_open()
        self._tick_stream()
        with self._lock:
            data, self._out[:] = bytes(self._out[:size]), self._out[size:]
            return data

    def write(self, data: bytes) -> int:
        self._check_open()
        self._in += data.decode("ascii", errors="replace")
        while True:
            cut = min((i for i in (self._in.find("\n"), self._in.find("\r")) if i >= 0), default=-1)
            if cut < 0:
                break
            line, self._in = self._in[:cut], self._in[cut + 1:]
            if line.strip():
                self._handle(line)
        return len(data)

    def reset_input_buffer(self) -> None:
        with self._lock:
            self._out.clear()

    def close(self) -> None:
        # zamknięcie portu (DTR 1 -> 0) wyłącza strumień, tak jak updatePortState()
        self.closed = True
        self.stream = False
        self._in = ""
        with self._lock:
            self._out.clear()

    def unplug(self) -> None:
        self.closed = True

    def _check_open(self) -> None:
        if self.closed:
            raise OSError("port zamknięty (symulacja)")

    # --- czujniki --------------------------------------------------------------------

    def _pressure(self, pedal: str) -> float:
        fixed = self.press[pedal]
        if fixed is not None:
            return fixed
        t = time.monotonic() - self._t0
        if pedal == "gas":
            return max(0.0, math.sin(t * 0.9)) ** 0.7
        return max(0.0, -math.sin(t * 0.9 - 0.3)) ** 1.5

    def raw_brake(self) -> int:
        return int(BRAKE_ZERO - self._pressure("brake") * 640_000)

    def raw_gas(self) -> int:
        return int(GAS_ZERO + self._pressure("gas") * 350)

    def axes(self) -> tuple[int, int]:
        gas = _axis(self.raw_gas(), self.gas_zero + self.params["gas.deadzone"],
                    self.gas_zero + self.params["gas.range"])
        if self.brake_zero is None:
            return gas, -127
        brake = _axis(self.brake_zero - self.raw_brake(), self.params["brake.deadzone"],
                      self.params["brake.range"])
        return gas, brake

    def _tick_stream(self) -> None:
        if not self.stream or not self.hx711_ok:
            return
        now = time.monotonic()
        n = int((now - self._last_sample) * HX711_HZ)
        if n <= 0:
            return
        self._last_sample = now
        gas, brake = self.axes()
        t_ms = int((now - self._t0) * 1000)
        for _ in range(min(n, 4)):
            self._emit(f"{t_ms},{self.raw_brake()},{gas},{brake}")

    # --- komendy (kolejność jak handleCommand) ----------------------------------------

    def _emit(self, line: str) -> None:
        with self._lock:
            self._out += (line + "\r\n").encode()

    def _handle(self, line: str) -> None:
        self.commands.append(line)
        if len(line) > p.MAX_LINE:
            self._emit("ERR line_too_long")
            return
        tokens = line.split()
        if not tokens:
            return
        if len(tokens) > 3:
            self._emit("ERR too_many_arguments")
            return
        cmd, args = tokens[0], tokens[1:]
        if cmd == "set":
            self._emit(self._set(*args) if len(args) == 2 else "ERR usage: set <name> <value>")
        elif cmd == "cal" and len(args) == 1 and args[0] in p.CAL_TARGETS:
            self._emit(self._cal(args[0]))
        elif cmd == "stream" and len(args) == 1 and args[0] in ("on", "off"):
            self.stream = args[0] == "on"
            self._last_sample = time.monotonic()
            self._emit(f"OK stream {args[0]}")
        elif cmd == "cal":
            self._emit("ERR usage: cal zero|brake.max|gas.max")
        elif cmd == "stream":
            self._emit("ERR usage: stream on|off")
        elif args:
            self._emit("ERR unknown_command")
        elif cmd == "get":
            self._emit("OK " + " ".join(f"{k}={self.params[k]}" for k in p.PARAM_NAMES))
        elif cmd == "save":
            self.nvs.update(self.params)
            self._emit("OK saved")
        elif cmd == "reset":
            self.params = dict(p.DEFAULTS)
            self._emit("OK reset")
        elif cmd == "stats":
            hz = HX711_HZ if self.hx711_ok else 0.0
            self._emit(f"OK hx711_hz={hz:.1f} loop_hz=180.3 hid_hz=180.3")
        else:
            self._emit("ERR unknown_command")

    def _set(self, name: str, value: str) -> str:
        if name not in LIMITS:
            return "ERR unknown_param"
        try:
            v = int(value, 10)
        except ValueError:
            return "ERR bad_value"
        return self._apply(name, v)

    def _apply(self, name: str, v: int) -> str:
        lo, hi = LIMITS[name]
        if not lo <= v <= hi:
            return f"ERR out_of_range {name} {lo}..{hi}"
        new = {**self.params, name: v}
        if p.check(new):
            return "ERR range_must_exceed_deadzone"
        self.params = new
        return f"OK {name}={v}"

    def _cal(self, target: str) -> str:
        if target != "gas.max" and not self.hx711_ok:
            return "ERR hx711_timeout"
        if target == "zero":
            self.brake_zero, self.gas_zero = self.raw_brake(), self.raw_gas()
            return f"OK cal zero brake={self.brake_zero} gas={self.gas_zero}"
        if target == "brake.max":
            if self.brake_zero is None:
                return "ERR no_brake_zero"
            return self._apply("brake.range", self.brake_zero - self.raw_brake())
        return self._apply("gas.range", self.raw_gas() - self.gas_zero)

    def reboot(self) -> None:
        """Restart płytki: parametry z NVS, zero od nowa."""
        self.params = {**p.DEFAULTS, **self.nvs}
        self.brake_zero = BRAKE_ZERO if self.hx711_ok else None
        self.gas_zero = GAS_ZERO
