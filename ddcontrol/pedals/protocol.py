"""Tekstowy protokół konfiguracji pedałów (repo esp32-firmware, pedals/README.md).

- jedna komenda na linię (``\\n``), wielkość liter ma znaczenie, maks. 64 znaki,
- każda komenda daje dokładnie jedną linię ``OK ...`` albo ``ERR ...`` (``\\r\\n``), w kolejności komend,
- linie strumienia (``stream on``) zaczynają się od cyfry: ``t_ms,raw,gas,brake``,
- port trzeba otwierać z DTR (pyserial robi to domyślnie), nie wolno używać 1200 bodów,
- pedały poznaje się po numerze seryjnym USB ``PEDALS-01`` i odpowiedzi ``get`` od ``OK brake.range=``.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..core import Field

SERIAL_NUMBER = "PEDALS-01"
USB_VID = 0x303A           # Espressif (TinyUSB na ESP32-S3)
BAUD = 115200              # dowolna poza 1200 (ta przełącza płytkę w tryb wgrywania)
MAX_LINE = 64
REPLY_TIMEOUT = 4.0        # kalibracja trwa do ~1 s przy 10 Hz; README: co najmniej 4 s
GET_PREFIX = "OK brake.range="

# Kolejność jak w odpowiedzi na `get`. Zakresy i wartości domyślne z tablicy params[] w pedals.ino.
PARAMS: tuple[Field, ...] = (
    Field("brake.range", "Zakres hamulca", 1, 8_000_000, kind="stepper", unit="", step=10_000,
          description="Spadek surowej wartości HX711 od zera do pełnego hamulca. Najprościej ustawić "
                      "go kalibracją „Pełny hamulec” (brake.range)."),
    Field("brake.deadzone", "Martwa strefa hamulca", 0, 7_999_999, kind="stepper", unit="", step=1_000,
          description="Nacisk w jednostkach HX711, poniżej którego hamulec zostaje na 0% (brake.deadzone)."),
    Field("brake.avg", "Wygładzanie hamulca", 1, 32, unit="próbek",
          description="Średnia z N ostatnich próbek HX711. 1 = bez wygładzania; każda próbka więcej "
                      "opóźnia hamulec o ok. 6 ms przy 80 Hz (brake.avg)."),
    Field("gas.range", "Zakres gazu", 1, 4095, unit="", slider_max=1500,
          description="Wzrost odczytu ADC od zera do pełnego gazu. Najprościej ustawić go kalibracją "
                      "„Pełny gaz” (gas.range)."),
    Field("gas.deadzone", "Martwa strefa gazu", 0, 4094, unit="", slider_max=300,
          description="Ruch pedału w jednostkach ADC, poniżej którego gaz zostaje na 0% (gas.deadzone)."),
)
PARAM_NAMES = ("brake.range", "brake.deadzone", "gas.range", "gas.deadzone", "brake.avg")
DEFAULTS = {"brake.range": 800_000, "brake.deadzone": 5_000, "gas.range": 360, "gas.deadzone": 15,
            "brake.avg": 1}
CAL_TARGETS = ("zero", "brake.max", "gas.max")

ERRORS = {
    "unknown_command": "Pedały nie znają tej komendy",
    "too_many_arguments": "Za dużo argumentów komendy",
    "unknown_param": "Pedały nie znają tego parametru",
    "bad_value": "Wartość musi być liczbą całkowitą",
    "out_of_range": "Wartość poza zakresem",
    "range_must_exceed_deadzone": "Zakres musi być większy od martwej strefy",
    "no_brake_zero": "Brak zera hamulca – najpierw zrób kalibrację zera",
    "hx711_timeout": "Czujnik hamulca (HX711) nie odpowiada",
    "nvs_write_failed": "Nie udało się zapisać ustawień w pamięci pedałów",
    "line_too_long": "Komenda dłuższa niż 64 znaki",
    "usage": "Zła postać komendy",
}


@dataclass(frozen=True)
class Reply:
    ok: bool
    text: str      # reszta linii po "OK " / "ERR "

    @property
    def values(self) -> dict[str, str]:
        """Pary ``nazwa=wartość`` z odpowiedzi, np. ``OK brake.avg=4`` -> {"brake.avg": "4"}."""
        return parse_pairs(self.text)

    @property
    def error_code(self) -> str:
        head = self.text.split(" ", 1)[0]
        return head.rstrip(":")

    def message(self) -> str:
        """Komunikat błędu po polsku (z pozostałą treścią z firmware, np. zakresem)."""
        if self.ok:
            return self.text
        code = self.error_code
        rest = self.text[len(code):].strip(" :")
        if code == "out_of_range" and rest:   # "out_of_range brake.avg 1..32"
            parts = rest.split()
            if len(parts) == 2:
                return f"{ERRORS[code]}: {parts[0]} musi być w zakresie {parts[1].replace('..', '…')}"
        text = ERRORS.get(code, self.text)
        return f"{text} ({rest})" if rest and code in ERRORS else text


@dataclass(frozen=True)
class Sample:
    t_ms: int
    raw: int       # surowa próbka HX711 przed uśrednianiem
    gas: int       # wysłana oś gazu -127..127
    brake: int     # wysłana oś hamulca -127..127


def parse_pairs(text: str) -> dict[str, str]:
    out = {}
    for token in text.split():
        if "=" in token:
            k, v = token.split("=", 1)
            out[k] = v
    return out


def int_pairs(text: str) -> dict[str, int]:
    out = {}
    for k, v in parse_pairs(text).items():
        try:
            out[k] = int(v)
        except ValueError:
            pass
    return out


def float_pairs(text: str) -> dict[str, float]:
    out = {}
    for k, v in parse_pairs(text).items():
        try:
            out[k] = float(v)
        except ValueError:
            pass
    return out


def parse_line(line: str) -> Reply | Sample | None:
    """Jedna odebrana linia -> odpowiedź, próbka strumienia albo None (śmieci, pusta linia)."""
    line = line.strip()
    if not line:
        return None
    if line[0].isdigit():
        parts = line.split(",")
        if len(parts) != 4:
            return None
        try:
            return Sample(*(int(x) for x in parts))
        except ValueError:
            return None
    if line == "OK" or line.startswith("OK "):
        return Reply(True, line[3:])
    if line == "ERR" or line.startswith("ERR "):
        return Reply(False, line[4:])
    return None


def is_get_reply(reply: Reply) -> bool:
    return reply.ok and ("OK " + reply.text).startswith(GET_PREFIX)


def set_cmd(name: str, value: int) -> str:
    return f"set {name} {int(value)}"


def check(params: dict[str, int]) -> str | None:
    """Ten sam warunek co firmware: zakres osi większy od jej martwej strefy."""
    if params.get("brake.range", 1) <= params.get("brake.deadzone", 0):
        return ERRORS["range_must_exceed_deadzone"]
    if params.get("gas.range", 1) <= params.get("gas.deadzone", 0):
        return ERRORS["range_must_exceed_deadzone"]
    return None


class LineSplitter:
    """Składa linie z kawałków danych z portu (koniec linii \\r, \\n albo \\r\\n)."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, data: bytes | str) -> list[str]:
        if isinstance(data, bytes):
            data = data.decode("ascii", errors="replace")
        self._buf += data.replace("\r", "\n")
        *lines, self._buf = self._buf.split("\n")
        if len(self._buf) > 4096:
            self._buf = ""
        return [ln for ln in lines if ln.strip()]
