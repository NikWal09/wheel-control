"""Wątek połączenia z portem konfiguracyjnym pedałów (USB CDC ESP32-S3).

Tak jak `core.BaseLink`: wątek jest jedynym właścicielem portu, GUI wrzuca komendy
(`set_param` scala zmiany suwaka, `command` kolejkuje resztę) i czyta zdarzenia z `events`:

- ``connected`` (nazwa portu), ``disconnected``,
- ``params`` (dict wszystkich parametrów - po `get`) i ``param`` ((nazwa, wartość) - po `set`/`cal`),
- ``saved``, ``reset``, ``calibrated`` ((cel, tekst odpowiedzi)), ``stats`` (dict),
- ``busy`` (komenda w toku, "" gdy koniec), ``stream`` (bool), ``error`` (komunikat po polsku).

Ostatnia próbka strumienia jest w `latest_sample`.
"""
from __future__ import annotations

import logging
import queue
import threading
import time

from ..core import Event
from . import protocol as p
from .simulator import SimulatedPedals

log = logging.getLogger(__name__)

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # pragma: no cover
    serial = None
    list_ports = None

RECONNECT_INTERVAL = 1.5
READ_SLEEP = 0.005


def candidate_ports(ports=None) -> list[str]:
    """Porty, które mogą być pedałami: najpierw po numerze seryjnym, potem po VID Espressif."""
    if ports is None:
        if list_ports is None:
            return []
        ports = list_ports.comports()
    by_sn = [pt.device for pt in ports if (pt.serial_number or "").upper() == p.SERIAL_NUMBER]
    by_vid = [pt.device for pt in ports if pt.vid == p.USB_VID and pt.device not in by_sn]
    return by_sn + by_vid


class NoReply(OSError):
    pass


class PedalsLink:
    def __init__(self, simulate: bool = False, port_factory=None, list_ports_fn=None) -> None:
        self.simulate = simulate
        self._port_factory = port_factory
        self._list_ports = list_ports_fn
        self.sim: SimulatedPedals | None = None
        self.events: "queue.Queue[Event]" = queue.Queue()
        self.connected = False
        self.port_name = ""
        self.latest_sample: p.Sample | None = None
        self._lock = threading.Lock()
        self._pending: dict[str, int] = {}
        self._commands: list[str] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._splitter = p.LineSplitter()
        self._rejected: set[str] = set()   # porty Espressif, które nie odpowiedziały jak pedały
        self._first_get: p.Reply | None = None

    # --- API dla GUI -----------------------------------------------------------------

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="pedals-link", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def set_param(self, name: str, value: int) -> None:
        with self._lock:
            self._pending[name] = int(value)

    def command(self, text: str) -> None:
        with self._lock:
            self._commands.append(text)

    # --- port ------------------------------------------------------------------------

    def _open(self):
        self._splitter = p.LineSplitter()
        if self._port_factory:
            self.port_name = "SIM"
            return self._port_factory()
        if self.simulate:
            if self.sim is None:
                self.sim = SimulatedPedals()
            self.sim.closed = False
            self.port_name = "symulacja"
            return self.sim
        if serial is None:
            return None
        ports = self._list_ports() if self._list_ports else None
        candidates = candidate_ports(ports)
        self._rejected &= set(candidates)    # odłączone porty można sprawdzić znów
        for name in candidates:
            if name in self._rejected:
                continue
            try:
                # pyserial ustawia DTR przy otwarciu - bez niego płytka nic nie odpowiada
                dev = serial.Serial(name, p.BAUD, timeout=0, write_timeout=0.5)
            except OSError as exc:
                log.info("pedały: nie można otworzyć %s: %s", name, exc)
                continue
            try:
                reply = self._transact(dev, "get", timeout=1.5)
            except OSError:
                reply = None
            if reply is not None and p.is_get_reply(reply):
                self.port_name = name
                self._first_get = reply
                return dev
            self._rejected.add(name)
            self._close(dev)
        return None

    @staticmethod
    def _close(dev) -> None:
        try:
            dev.close()
        except Exception:  # noqa: BLE001
            pass

    def _read_lines(self, dev) -> list[str]:
        n = dev.in_waiting
        return self._splitter.feed(dev.read(n)) if n else []

    def _transact(self, dev, cmd: str, timeout: float = p.REPLY_TIMEOUT) -> p.Reply:
        """Wysyła komendę i czeka na jej odpowiedź; linie strumienia po drodze zapisuje."""
        dev.write((cmd + "\n").encode("ascii"))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for line in self._read_lines(dev):
                item = p.parse_line(line)
                if isinstance(item, p.Sample):
                    self.latest_sample = item
                elif isinstance(item, p.Reply):
                    return item
            time.sleep(READ_SLEEP)
        raise NoReply(f"pedały nie odpowiedziały na „{cmd}”")

    # --- pętla -----------------------------------------------------------------------

    def _run(self) -> None:
        while not self._stop.is_set():
            self._first_get = None
            try:
                dev = self._open()
            except OSError as exc:
                log.info("pedały: %s", exc)
                dev = None
            if dev is None:
                self._stop.wait(RECONNECT_INTERVAL)
                continue
            try:
                self._session(dev)
            except OSError as exc:
                log.info("pedały: rozłączono: %s", exc)
            finally:
                self._close(dev)
                self.latest_sample = None
                if self.connected:
                    self.connected = False
                    self.events.put(Event("disconnected"))
            self._stop.wait(RECONNECT_INTERVAL)

    def _session(self, dev) -> None:
        with self._lock:
            self._pending.clear()
            self._commands.clear()
        reply = self._first_get or self._transact(dev, "get")
        if not p.is_get_reply(reply):
            raise NoReply("to nie są pedały (zła odpowiedź na get)")
        self.connected = True
        self.events.put(Event("connected", self.port_name))
        self.events.put(Event("params", p.int_pairs(reply.text)))
        self._run_command(dev, "stats")

        while not self._stop.is_set():
            for line in self._read_lines(dev):
                item = p.parse_line(line)
                if isinstance(item, p.Sample):
                    self.latest_sample = item
            with self._lock:
                pending, self._pending = self._pending, {}
                commands, self._commands = self._commands, []
            resync = False
            for name, value in pending.items():
                reply = self._transact(dev, p.set_cmd(name, value))
                if reply.ok:
                    for k, v in p.int_pairs(reply.text).items():
                        self.events.put(Event("param", (k, v)))
                else:
                    self.events.put(Event("error", reply.message()))
                    resync = True
            for cmd in commands:
                resync |= self._run_command(dev, cmd)
            if resync:
                self._run_command(dev, "get")
            time.sleep(0.01)

    def _run_command(self, dev, cmd: str) -> bool:
        """Wykonuje komendę i zamienia odpowiedź na zdarzenie. Zwraca True, gdy trzeba odczytać `get`."""
        slow = cmd.startswith("cal ")
        if slow:
            self.events.put(Event("busy", cmd))
        try:
            reply = self._transact(dev, cmd)
        finally:
            if slow:
                self.events.put(Event("busy", ""))
        if not reply.ok:
            self.events.put(Event("error", reply.message()))
            return cmd.startswith("set ")
        if cmd == "get":
            self.events.put(Event("params", p.int_pairs(reply.text)))
        elif cmd == "save":
            self.events.put(Event("saved"))
        elif cmd == "reset":
            self.events.put(Event("reset"))
            return True
        elif cmd == "stats":
            self.events.put(Event("stats", p.float_pairs(reply.text)))
        elif cmd.startswith("stream "):
            self.events.put(Event("stream", cmd.endswith(" on")))
            if cmd.endswith(" off"):
                self.latest_sample = None
        elif slow:
            target = cmd.split()[1]
            for k, v in p.int_pairs(reply.text).items():
                if k in p.PARAM_NAMES:
                    self.events.put(Event("param", (k, v)))
            self.events.put(Event("calibrated", (target, reply.text)))
        elif cmd.startswith("set "):
            for k, v in p.int_pairs(reply.text).items():
                self.events.put(Event("param", (k, v)))
        return False
