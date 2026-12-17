import time
from types import SimpleNamespace

from ddcontrol.pedals import protocol as p
from ddcontrol.pedals.link import PedalsLink, candidate_ports
from ddcontrol.pedals.simulator import SimulatedPedals


# --- protokół ------------------------------------------------------------------------

def test_parse_replies_and_stream_lines():
    r = p.parse_line("OK brake.range=800000 brake.deadzone=5000 gas.range=360 gas.deadzone=15 brake.avg=1\r")
    assert r.ok and p.is_get_reply(r)
    assert p.int_pairs(r.text) == p.DEFAULTS
    s = p.parse_line("48224,98120,-127,-119")
    assert s == p.Sample(48224, 98120, -127, -119)
    assert p.parse_line("") is None and p.parse_line("HAMULEC zero: 1") is None
    assert p.float_pairs(p.parse_line("OK hx711_hz=80.1 loop_hz=180.3 hid_hz=180.3").text)["hx711_hz"] == 80.1
    assert not p.is_get_reply(p.parse_line("OK saved"))


def test_error_messages_are_polish():
    assert p.parse_line("ERR out_of_range brake.avg 1..32").message() == \
        "Wartość poza zakresem: brake.avg musi być w zakresie 1…32"
    assert p.parse_line("ERR no_brake_zero").message().startswith("Brak zera hamulca")
    assert p.parse_line("ERR usage: cal zero|brake.max|gas.max").error_code == "usage"
    assert p.parse_line("ERR something_new").message() == "something_new"


def test_line_splitter_handles_all_line_endings_and_chunks():
    sp = p.LineSplitter()
    assert sp.feed(b"OK sa") == []
    assert sp.feed(b"ved\r\nOK reset\rOK stream on\n12,3") == ["OK saved", "OK reset", "OK stream on"]
    assert sp.feed(b",4,5\r\n") == ["12,3,4,5"]


def test_param_table_matches_defaults():
    assert {f.key for f in p.PARAMS} == set(p.PARAM_NAMES) == set(p.DEFAULTS)
    for f in p.PARAMS:
        assert f.minimum <= p.DEFAULTS[f.key] <= f.maximum
        assert f"({f.key})" in f.description   # zasada: komenda firmware w opisie
    assert p.check(p.DEFAULTS) is None
    assert p.check({**p.DEFAULTS, "gas.deadzone": 360}) is not None


def test_candidate_ports_prefer_serial_number():
    ports = [SimpleNamespace(device="COM3", serial_number=None, vid=0x303A),
             SimpleNamespace(device="COM7", serial_number="pedals-01", vid=0x303A),
             SimpleNamespace(device="COM9", serial_number="X", vid=0x1209)]
    assert candidate_ports(ports) == ["COM7", "COM3"]


# --- symulator jak firmware ------------------------------------------------------------

def _ask(sim, cmd):
    sim.write((cmd + "\n").encode())
    return sim.read(sim.in_waiting).decode().strip()


def test_simulator_follows_firmware_rules():
    sim = SimulatedPedals()
    assert _ask(sim, "get").startswith(p.GET_PREFIX)
    assert _ask(sim, "set brake.avg 4") == "OK brake.avg=4"
    assert _ask(sim, "set brake.avg 40") == "ERR out_of_range brake.avg 1..32"
    assert _ask(sim, "set brake.avg x") == "ERR bad_value"
    assert _ask(sim, "set foo 1") == "ERR unknown_param"
    assert _ask(sim, "set gas.deadzone 400") == "ERR range_must_exceed_deadzone"
    assert _ask(sim, "set a b c d") == "ERR too_many_arguments"
    assert _ask(sim, "get now") == "ERR unknown_command"
    assert _ask(sim, "cal max") == "ERR usage: cal zero|brake.max|gas.max"
    assert _ask(sim, "x" * 70) == "ERR line_too_long"
    assert sim.params["brake.avg"] == 4 and sim.nvs == {}
    assert _ask(sim, "save") == "OK saved" and sim.nvs["brake.avg"] == 4
    assert _ask(sim, "reset") == "OK reset" and sim.params == p.DEFAULTS
    sim.reboot()
    assert sim.params["brake.avg"] == 4


def test_simulator_calibration():
    sim = SimulatedPedals()
    sim.press.update(brake=0.0, gas=0.0)
    assert _ask(sim, "cal zero").startswith("OK cal zero brake=")
    sim.press.update(brake=1.0, gas=1.0)
    assert _ask(sim, "cal brake.max") == "OK brake.range=640000"
    assert _ask(sim, "cal gas.max") == "OK gas.range=350"
    assert sim.axes() == (127, 127)
    no_hx = SimulatedPedals(hx711_ok=False)
    assert _ask(no_hx, "cal brake.max") == "ERR hx711_timeout"


# --- wątek połączenia ------------------------------------------------------------------

def _wait(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class _Collector:
    def __init__(self, link):
        self.link, self.events = link, []

    def drain(self):
        while not self.link.events.empty():
            self.events.append(self.link.events.get_nowait())
        return self.events

    def has(self, kind, data=None):
        return any(e.kind == kind and (data is None or e.data == data) for e in self.drain())


def _link(sim=None):
    sim = sim or SimulatedPedals()
    link = PedalsLink(port_factory=lambda: sim)
    link.start()
    ev = _Collector(link)
    assert _wait(lambda: ev.has("connected") and ev.has("params") and ev.has("stats"))
    return link, sim, ev


def test_link_connects_and_reads_everything():
    link, sim, ev = _link()
    try:
        params = next(e.data for e in ev.events if e.kind == "params")
        assert params == p.DEFAULTS
        stats = next(e.data for e in ev.events if e.kind == "stats")
        assert stats["hx711_hz"] == 80.0
    finally:
        link.stop()


def test_link_merges_slider_changes_and_saves():
    link, sim, ev = _link()
    try:
        for v in (2, 3, 4):
            link.set_param("brake.avg", v)
        assert _wait(lambda: ev.has("param", ("brake.avg", 4)))
        assert sim.params["brake.avg"] == 4
        assert sum(c.startswith("set brake.avg") for c in sim.commands) <= 3
        link.command("save")
        assert _wait(lambda: ev.has("saved"))
        assert sim.nvs["brake.avg"] == 4
    finally:
        link.stop()


def test_link_reports_error_and_resyncs():
    link, sim, ev = _link()
    try:
        ev.events.clear()
        link.set_param("gas.deadzone", 1000)
        assert _wait(lambda: ev.has("error", p.ERRORS["range_must_exceed_deadzone"]))
        assert _wait(lambda: sum(e.kind == "params" for e in ev.drain()) >= 1)
        assert sim.params["gas.deadzone"] == 15
    finally:
        link.stop()


def test_link_calibration_and_stream():
    sim = SimulatedPedals()
    sim.press.update(brake=0.0, gas=0.0)
    link, sim, ev = _link(sim)
    try:
        link.command("cal zero")
        assert _wait(lambda: ev.has("calibrated"))
        assert ev.has("busy", "cal zero") and ev.has("busy", "")
        sim.press.update(brake=0.5)
        link.command("cal brake.max")
        assert _wait(lambda: ev.has("param", ("brake.range", 320000)))
        link.command("stream on")
        assert _wait(lambda: ev.has("stream", True))
        assert _wait(lambda: link.latest_sample is not None)
        assert link.latest_sample.raw == sim.raw_brake()
        link.command("stream off")
        assert _wait(lambda: ev.has("stream", False))
    finally:
        link.stop()


def test_link_detects_unplug():
    link, sim, ev = _link()
    try:
        sim.unplug()
        assert _wait(lambda: ev.has("disconnected"))
    finally:
        link.stop()
