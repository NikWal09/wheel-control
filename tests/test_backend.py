import time

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QUrl  # noqa: E402

from ddcontrol.backend import Backend  # noqa: E402
from ddcontrol.ffbeast.driver import BUILTIN_PROFILES  # noqa: E402
from ddcontrol.storage import Store  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QCoreApplication.instance() or QCoreApplication([])


def spin(app, cond, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def backend(app, tmp_path):
    b = Backend(Store(tmp_path), simulate=True)
    b.start()
    assert spin(app, lambda: b.baseConnected and b.settings)
    yield b
    b.shutdown()


def test_connects_to_simulator_and_streams_state(app, backend):
    assert backend.baseSimulated and backend.firmware == "25.1.3"
    assert spin(app, lambda: abs(backend.angle) > 1.0)
    assert spin(app, lambda: backend.pedalsConnected and backend.wheelConnected)


def test_setting_change_reaches_base_and_save_persists(app, backend):
    sim = backend._active._sim
    backend.setSetting("totalStrength", 42)
    assert backend.dirty
    assert spin(app, lambda: sim.effects["totalStrength"] == 42)
    assert sim.flash_effects["totalStrength"] != 42
    backend.saveToBase()
    assert spin(app, lambda: not backend.dirty)
    assert sim.flash_effects["totalStrength"] == 42


def test_out_of_range_value_is_clamped(app, backend):
    sim = backend._active._sim
    backend.setSetting("powerLimit", 500)
    assert spin(app, lambda: sim.hardware["powerLimit"] == 100)


def test_apply_and_save_profile(app, backend):
    sim = backend._active._sim
    backend.applyProfile("F1 25")
    expected = BUILTIN_PROFILES["F1 25"]["settings"]
    assert spin(app, lambda: all(sim.effects[k] == v for k, v in expected.items()))
    assert backend.activeProfile == "F1 25" and not backend.profileModified

    backend.setSetting("totalStrength", 33)
    assert backend.profileModified
    backend.saveProfile("Moje F1", "F1")
    assert backend.activeProfile == "Moje F1" and not backend.profileModified
    assert any(p["name"] == "Moje F1" for p in backend.profiles)


def test_export_import_profile(app, backend, tmp_path):
    out = tmp_path / "f1.json"
    backend.exportProfile("F1 25", QUrl.fromLocalFile(str(out)))
    assert out.exists()
    backend.importProfile(QUrl.fromLocalFile(str(out)))
    assert any(p["name"] == "F1 25 (import)" for p in backend.profiles)


def test_reboot_reconnects_with_flash_settings(app, backend):
    sim = backend._active._sim
    backend.setSetting("motionRange", 540)
    assert spin(app, lambda: sim.effects["motionRange"] == 540)
    backend.runAction("reboot")  # niezapisane -> po restarcie wraca wartość z flash
    assert spin(app, lambda: not backend.baseConnected)
    assert spin(app, lambda: backend.baseConnected and backend.settings.get("motionRange") == 900)


def test_pedal_learning(app, backend):
    backend.learnPedal("brake")
    # symulator naciska pedały cyklicznie - prędzej czy później któraś oś ruszy
    assert spin(app, lambda: backend.learning == "", timeout=9)


@pytest.fixture
def offb_backend(app, tmp_path):
    store = Store(tmp_path)
    store.set("demoFirmware", "openffboard")
    b = Backend(store, simulate=True)
    b.start()
    assert spin(app, lambda: b.baseConnected and b.settings)
    yield b
    b.shutdown()


def test_openffboard_demo_uses_its_own_schema_and_profiles(app, offb_backend):
    b = offb_backend
    assert b.firmwareId == "openffboard" and b.firmware == "1.17.1"
    keys = {f["key"] for s in b.schema for f in s["fields"]}
    assert "axis.0.power" in keys and "totalStrength" not in keys
    assert b.strengthField["key"] == "axis.0.power" and b.motionRange == 900
    assert {a["id"] for a in b.actions} >= {"calibrate", "test", "zero", "dfu"}

    sim = b._active._sim
    b.applyProfile("F1 25")
    assert spin(app, lambda: sim.values["axis.0.degrees"] == 360)
    assert b.activeProfile == "F1 25"
    b.runAction("calibrate")
    assert spin(app, lambda: "xdrive.0.cal?" in sim.received)


def test_switching_demo_firmware_restarts_link(app, backend):
    assert backend.firmwareId == "ffbeast"
    backend.setDemoFirmware("openffboard")
    assert spin(app, lambda: backend.baseConnected and backend.firmwareId == "openffboard")
    assert "axis.0.degrees" in backend.settings


def test_center_wheel(app, offb_backend):
    assert offb_backend.canCenter
    sim = offb_backend._active._sim
    offb_backend.centerWheel()
    assert spin(app, lambda: "axis.0.zeroenc?" in sim.received)


def test_ffbeast_has_no_center_command(app, backend):
    assert backend.firmwareId == "ffbeast" and not backend.canCenter


def test_calibration_banner_flag(app, offb_backend):
    sim = offb_backend._active._sim
    assert not offb_backend.needsCalibration and not offb_backend.needsXdrive
    sim.values["xdrive.0.errors"] = 512  # firmware: brak kalibracji
    assert spin(app, lambda: offb_backend.needsCalibration, timeout=3)
    offb_backend.sendConsole("xdrive.0.errors?")
    assert spin(app, lambda: any("512" in line for line in offb_backend.consoleLog), timeout=3)


def test_force_budget_follows_settings_and_kt(app, offb_backend):
    b = offb_backend
    assert spin(app, lambda: b.forceBudget.get("available"))
    b.setSetting("xdrive.0.ilimit", 20000)
    b.setSetting("axis.0.power", 0x7FFF // 2)
    b.setSetting("axis.0.fxratio", 255)
    budget = b.forceBudget
    assert budget["endstopA"] == pytest.approx(20.0)
    assert budget["gameA"] == pytest.approx(10.0, abs=0.01)
    assert budget["gameNm"] == pytest.approx(10.0 * b.motorKt, abs=0.01)
    b.setMotorKt(0.8)
    assert b.forceBudget["endstopNm"] == pytest.approx(16.0)
    assert b._store.get("motorKt") == 0.8  # zapamiętane w ustawieniach aplikacji


def test_ffbeast_has_no_force_budget(app, backend):
    assert backend.forceBudget == {"available": False}


def test_clipping_indicator(app, offb_backend):
    from ddcontrol.core import LiveState
    b = offb_backend
    link = b._active
    link._poll = lambda dev: (time.sleep(0.01), None)[1]  # wątek nie nadpisuje stanu - podajemy go ręcznie
    link.latest_state = LiveState(0.1, 0.8, clipping=True)
    b._tick()
    assert b.clipping and b.clipPercent > 0
    link.latest_state = LiveState(0.1, 0.2, clipping=False)
    for _ in range(b._clip_hist.maxlen):
        b._tick()
    assert b.clipPercent == 0
    assert spin(app, lambda: not b.clipping, timeout=1.0)


def test_openffboard_clipping_detection():
    from ddcontrol.openffboard.driver import OpenFFBoardLink
    link = OpenFFBoardLink(simulate=True)
    link._settings = {"axis.0.fxratio": 204}
    link._power = 10000

    class Dev:
        in_waiting = 0
        def write(self, data): pass

    def state(pos, torque):
        link._pos, link._torque = pos, torque
        link._last_poll = time.monotonic() + 10  # bez nowego zapytania
        return link._poll(Dev())

    assert state(1000, int(10000 * 0.8)).clipping          # efekty na maksimum (80% mocy)
    assert not state(1000, int(10000 * 0.5)).clipping
    assert not state(0x7FFF + 500, 10000).clipping         # w blokadzie to nie clipping gry


def test_button_map_from_u_order_version_is_restored(app, tmp_path):
    """Wersja 2 miała prawą kolumnę od dołu - po powrocie do układu z wersji 1 przypisania zostają na miejscu."""
    store = Store(tmp_path)
    v2 = list(range(20, 34))
    store.set("wheelButtonMap", v2)
    store.set("wheelButtonMapVersion", 2)
    m = Backend(store, simulate=True, links=[]).wheelButtonMap
    assert m[:6] == v2[:6] and m[12:] == v2[12:] and m[6:12] == v2[6:12][::-1]
    Backend(store, simulate=True, links=[])  # drugie uruchomienie nic nie zmienia
    assert store.get("wheelButtonMap") == m


def test_button_map_from_first_version_is_kept(app, tmp_path):
    store = Store(tmp_path)
    v1 = list(range(20, 34))
    store.set("wheelButtonMap", v1)
    assert Backend(store, simulate=True, links=[]).wheelButtonMap == v1


def test_pedal_config_over_com_port(app, backend):
    assert spin(app, lambda: backend.pedalConfigConnected and backend.pedalParams)
    sim = backend._pedal_link.sim
    assert backend.pedalConfigPort == "symulacja"
    assert backend.pedalParams["brake.avg"] == 1
    assert spin(app, lambda: backend.pedalStats.get("hx711_hz") == 80.0)
    assert [f["key"] for f in backend.pedalParamFields][0] == "brake.range"

    backend.setPedalParam("brake.avg", 6)
    assert backend.pedalConfigDirty
    assert spin(app, lambda: sim.params["brake.avg"] == 6)
    backend.savePedals()
    assert spin(app, lambda: not backend.pedalConfigDirty)
    assert sim.nvs["brake.avg"] == 6


def test_pedal_config_rejected_value_is_restored(app, backend):
    assert spin(app, lambda: backend.pedalConfigConnected and backend.pedalParams)
    toasts = []
    backend.toast.connect(lambda m, k: toasts.append((m, k)))
    backend.setPedalParam("gas.deadzone", 2000)
    assert backend.pedalParams["gas.deadzone"] == 2000
    assert spin(app, lambda: backend.pedalParams["gas.deadzone"] == 15)
    assert any(k == "error" and "martwej strefy" in m for m, k in toasts)


def test_pedal_calibration_and_stream(app, backend):
    assert spin(app, lambda: backend.pedalConfigConnected and backend.pedalParams)
    sim = backend._pedal_link.sim
    sim.press.update(brake=0.0, gas=0.0)
    backend.calibratePedals("zero")
    assert spin(app, lambda: sim.commands[-1] == "cal zero" and not backend.pedalBusy)
    sim.press.update(brake=1.0, gas=1.0)
    backend.calibratePedals("gas.max")
    assert spin(app, lambda: backend.pedalParams["gas.range"] == 350)
    assert backend.pedalConfigDirty

    backend.setPedalStream(True)
    assert spin(app, lambda: backend.pedalStream and backend.pedalSample)
    assert backend.pedalSample["gas"] == 1.0
    backend.setPedalStream(False)
    assert spin(app, lambda: not backend.pedalStream and not backend.pedalSample)
