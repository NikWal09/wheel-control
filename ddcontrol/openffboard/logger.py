"""Rejestrator pomiarów bazy OpenFFBoard / XDrive do CSV (pomiary do pracy, zadanie N4).

    python -m ddcontrol.openffboard.logger --seconds 60 --out pomiar.csv
    python -m ddcontrol.openffboard.logger --demo --seconds 5      # bez sprzętu

Szybkie odczyty w każdym cyklu: pozycja (`axis.curpos`), moment (`axis.curtorque`), prąd (`xdrive.iq`).
Wolne odczyty co `--slow` s: napięcie, rezystor hamujący, temperatura układu, stan, błędy, grzybek.
Każdy wiersz ma czas wysłania zapytania i czas odpowiedzi, więc z CSV da się policzyć faktyczną
częstotliwość odczytu i opóźnienie odpowiedzi. Na koniec wypisuje podsumowanie.

DD Control nie może mieć wtedy otwartego portu (jeden port COM = jeden program).
"""
from __future__ import annotations

import argparse
import csv
import statistics
import sys
import time
from pathlib import Path

from . import protocol as p
from .simulator import SimulatedOpenFFBoard

FAST = ("axis.0.curpos", "axis.0.curtorque", "xdrive.0.iq")
SLOW = ("xdrive.0.vbus", "xdrive.0.brake", "sys.0.temp", "xdrive.0.state", "xdrive.0.errors", "main.0.estop")
COLUMNS = ("t_s", "reply_ms", "pos_raw", "pos_deg", "torque_raw", "iq_mA",
           "vbus_mV", "brake_pct", "temp_C", "state", "errors", "estop")


def open_device(port: str | None, demo: bool):
    if demo:
        return SimulatedOpenFFBoard(), "symulacja"
    import serial  # noqa: PLC0415 - tylko dla sprzętu
    from .driver import find_port  # noqa: PLC0415
    port = port or find_port()
    if port is None:
        raise SystemExit("Nie znaleziono płytki OpenFFBoard (USB 1209:FFB0). Zamknij DD Control i podłącz bazę.")
    return serial.Serial(port, 115200, timeout=0, write_timeout=0.5), port


class Reader:
    def __init__(self, dev) -> None:
        self.dev = dev
        self.parser = p.ReplyParser()

    def ask(self, keys: tuple[str, ...], timeout: float) -> dict[str, int | None]:
        for chunk in p.batches([p.get(k) for k in keys]):
            self.dev.write(chunk)
        got: dict[str, int | None] = {}
        end = time.perf_counter() + timeout
        while len(got) < len(keys) and time.perf_counter() < end:
            n = self.dev.in_waiting
            data = self.dev.read(n) if n else b""
            if not data:
                time.sleep(0.0005)
                continue
            for reply in self.parser.feed(data):
                if reply.key in keys and not reply.is_set:
                    got[reply.key] = reply.int_value()
        return got


def summarize(times: list[float], replies_ms: list[float]) -> str:
    if len(times) < 3:
        return "Za mało próbek do podsumowania."
    periods = [(b - a) * 1000 for a, b in zip(times, times[1:])]
    periods_sorted = sorted(periods)
    p99 = periods_sorted[min(len(periods_sorted) - 1, int(0.99 * len(periods_sorted)))]
    rate = (len(times) - 1) / (times[-1] - times[0])
    return (f"Próbek: {len(times)}, częstotliwość: {rate:.1f} Hz, okres: śr. {statistics.mean(periods):.2f} ms, "
            f"odch. std {statistics.pstdev(periods):.2f} ms, p99 {p99:.2f} ms, maks. {max(periods):.2f} ms; "
            f"odpowiedź płytki: śr. {statistics.mean(replies_ms):.2f} ms, maks. {max(replies_ms):.2f} ms")


def run(dev, out: Path, seconds: float, rate: float, slow: float, timeout: float = 0.05) -> str:
    reader = Reader(dev)
    degrees = reader.ask(("axis.0.degrees",), 0.5).get("axis.0.degrees") or 900
    period = 1.0 / rate if rate > 0 else 0.0
    last: dict[str, int | None] = {}
    times: list[float] = []
    replies_ms: list[float] = []
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(COLUMNS)
        t0 = time.perf_counter()
        next_slow = t0
        next_tick = t0
        while (now := time.perf_counter()) - t0 < seconds:
            if now >= next_slow:
                last.update(reader.ask(SLOW, 0.2))
                next_slow = now + slow
            sent = time.perf_counter()
            fast = reader.ask(FAST, timeout)
            answered = time.perf_counter()
            if fast.get("axis.0.curpos") is not None:
                pos = fast["axis.0.curpos"]
                times.append(sent - t0)
                replies_ms.append((answered - sent) * 1000)
                writer.writerow((f"{sent - t0:.6f}", f"{(answered - sent) * 1000:.3f}", pos,
                                 f"{pos / 0x7FFF * degrees / 2:.3f}", fast.get("axis.0.curtorque"),
                                 fast.get("xdrive.0.iq"), last.get("xdrive.0.vbus"), last.get("xdrive.0.brake"),
                                 last.get("sys.0.temp"), last.get("xdrive.0.state"), last.get("xdrive.0.errors"),
                                 last.get("main.0.estop")))
            if period:
                next_tick += period
                delay = next_tick - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_tick = time.perf_counter()
    return summarize(times, replies_ms)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zapis pomiarów bazy OpenFFBoard/XDrive do CSV")
    ap.add_argument("--port", help="port COM (domyślnie wykrywany po USB 1209:FFB0)")
    ap.add_argument("--demo", action="store_true", help="symulowana płytka zamiast sprzętu")
    ap.add_argument("--seconds", type=float, default=30.0, help="czas pomiaru [s]")
    ap.add_argument("--rate", type=float, default=0.0, help="docelowa częstotliwość [Hz], 0 = najszybciej")
    ap.add_argument("--slow", type=float, default=1.0, help="co ile sekund wolne odczyty (napięcie, temperatura)")
    ap.add_argument("--out", type=Path, default=Path(time.strftime("pomiar_%Y%m%d_%H%M%S.csv")))
    args = ap.parse_args(argv)
    dev, name = open_device(args.port, args.demo)
    print(f"Pomiar {args.seconds:.0f} s z {name} → {args.out}", file=sys.stderr)
    try:
        summary = run(dev, args.out, args.seconds, args.rate, args.slow)
    finally:
        dev.close()
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
