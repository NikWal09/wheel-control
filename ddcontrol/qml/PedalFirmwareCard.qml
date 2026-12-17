import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Ustawienia firmware pedałów przez port COM (komendy tekstowe z esp32-firmware, pedals/README.md).
Card {
    id: root
    property bool wide: true
    readonly property bool live: backend.pedalConfigConnected
    readonly property bool busy: backend.pedalBusy !== ""
    readonly property var fields: backend.pedalParamFields

    function field(key) { return fields.find(f => f.key === key) || ({}) }

    title: "Firmware pedałów"
    subtitle: live ? "Port konfiguracyjny " + backend.pedalConfigPort
                     + (backend.pedalConfigDirty ? " · niezapisane zmiany" : " · zapisane w pedałach")
                   : "Szukam portu COM pedałów (numer seryjny PEDALS-01)…"
    icon: Theme.icPedals

    actions: [
        AppButton {
            text: "Domyślne"
            glyph: Theme.icUndo
            variant: "ghost"
            enabled: root.live && !root.busy
            ToolTip.visible: hovered
            ToolTip.delay: 400
            ToolTip.text: "Przywraca wartości fabryczne parametrów (reset). Zostaną po odłączeniu dopiero po zapisie."
            onClicked: backend.resetPedals()
        },
        AppButton {
            text: "Zapisz w pedałach"
            glyph: Theme.icSave
            variant: "primary"
            enabled: root.live && !root.busy && backend.pedalConfigDirty
            ToolTip.visible: hovered
            ToolTip.delay: 400
            ToolTip.text: "Zapis do pamięci płytki (save). Nie zapisuj w trakcie jazdy – pętla na chwilę staje."
            onClicked: backend.savePedals()
        }
    ]

    Text {
        visible: !root.live
        Layout.fillWidth: true
        wrapMode: Text.WordWrap
        font.pixelSize: 13
        color: Theme.textDim
        text: "Pedały z nowym firmware (gamepad + port COM) pojawią się tu same po podłączeniu. "
              + "Starsze firmware ma tylko gamepad – wtedy działa jedynie podgląd osi poniżej. "
              + "Jeśli port jest otwarty w innym programie (np. monitor portu Arduino), zamknij go."
    }

    // --- kalibracja -----------------------------------------------------------------
    ColumnLayout {
        Layout.fillWidth: true
        spacing: 10
        opacity: root.live ? 1 : 0.45

        Text {
            text: "Kalibracja"
            font.pixelSize: 14
            font.weight: Font.Medium
            color: Theme.text
        }
        Text {
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            font.pixelSize: 12
            color: Theme.textDim
            text: root.busy ? "Trwa pomiar (" + backend.pedalBusy + ") – trzymaj pedał nieruchomo…"
                  : "1. Zdejmij nogi z pedałów i kliknij „Zero”. 2. Wciśnij hamulec do oporu, trzymaj i kliknij "
                    + "„Pełny hamulec”. 3. To samo z gazem. Zero powstaje przy każdym starcie, zakresy trzeba zapisać."
        }
        Flow {
            Layout.fillWidth: true
            spacing: 10
            AppButton {
                text: "Zero (nogi zdjęte)"
                glyph: Theme.icCenter
                enabled: root.live && !root.busy
                onClicked: backend.calibratePedals("zero")
            }
            AppButton {
                text: "Pełny hamulec"
                glyph: Theme.icDetect
                enabled: root.live && !root.busy
                onClicked: backend.calibratePedals("brake.max")
            }
            AppButton {
                text: "Pełny gaz"
                glyph: Theme.icDetect
                enabled: root.live && !root.busy
                onClicked: backend.calibratePedals("gas.max")
            }
        }
    }

    // --- parametry ------------------------------------------------------------------
    GridLayout {
        Layout.fillWidth: true
        columns: root.wide ? 2 : 1
        columnSpacing: 40
        rowSpacing: 22

        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            Layout.preferredWidth: 1
            spacing: 22
            Text {
                text: "HAMULEC"
                font.family: Theme.fontDisplay
                font.pixelSize: 12
                font.letterSpacing: 1.5
                color: Theme.brake
            }
            Repeater {
                model: ["brake.range", "brake.deadzone", "brake.avg"]
                delegate: param
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            Layout.preferredWidth: 1
            spacing: 22
            Text {
                text: "GAZ"
                font.family: Theme.fontDisplay
                font.pixelSize: 12
                font.letterSpacing: 1.5
                color: Theme.throttle
            }
            Repeater {
                model: ["gas.range", "gas.deadzone"]
                delegate: param
            }
        }
    }

    Component {
        id: param
        Loader {
            required property string modelData
            readonly property var f: root.field(modelData)
            Layout.fillWidth: true
            sourceComponent: f.kind === "stepper" ? stepper : slider
            Component {
                id: stepper
                NumberStepper {
                    field: f
                    values: backend.pedalParams
                    connected: root.live && !root.busy
                    setter: (k, v) => backend.setPedalParam(k, v)
                }
            }
            Component {
                id: slider
                SettingSlider {
                    field: f
                    values: backend.pedalParams
                    connected: root.live && !root.busy
                    setter: (k, v) => backend.setPedalParam(k, v)
                }
            }
        }
    }

    // --- diagnostyka ----------------------------------------------------------------
    Rectangle {
        Layout.fillWidth: true
        height: 1
        color: Theme.border
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 14
        opacity: root.live ? 1 : 0.45

        Text {
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            font.family: Theme.fontDisplay
            font.pixelSize: 13
            color: backend.pedalStats.hx711_hz === 0 ? Theme.danger : Theme.textDim
            text: {
                const s = backend.pedalStats
                if (s.hx711_hz === undefined)
                    return "Częstotliwości: –"
                if (s.hx711_hz === 0)
                    return "HX711 nie odpowiada – sprawdź przewody belki tensometrycznej"
                return "HX711 " + s.hx711_hz.toFixed(1) + " Hz · pętla " + s.loop_hz.toFixed(1)
                       + " Hz · HID " + s.hid_hz.toFixed(1) + " Hz"
                       + (s.hx711_hz < 20 ? "  (tryb 10 Hz – pin RATE HX711 w stanie niskim)" : "")
            }
        }
        AppButton {
            text: "Odśwież"
            glyph: Theme.icRefresh
            variant: "ghost"
            enabled: root.live && !root.busy
            onClicked: backend.refreshPedalStats()
        }
    }

    ToggleRow {
        Layout.fillWidth: true
        label: "Podgląd z firmware (strumień)"
        description: backend.pedalStream && backend.pedalSample.raw !== undefined
                     ? "Surowy HX711: " + backend.pedalSample.raw
                       + " · gaz " + Math.round(backend.pedalSample.gas * 100) + "%"
                       + " · hamulec " + Math.round(backend.pedalSample.brake * 100) + "%"
                     : "Surowa wartość HX711 i osie wysyłane przez firmware (stream on/off)."
        enabled: root.live
        opacity: enabled ? 1 : 0.45
        checked: backend.pedalStream
        onToggled: c => backend.setPedalStream(c)
    }
}
