import csv

from ddcontrol.openffboard.logger import COLUMNS, main


def test_logger_writes_csv_from_simulator(tmp_path, capsys):
    out = tmp_path / "pomiar.csv"
    assert main(["--demo", "--seconds", "1", "--rate", "100", "--out", str(out)]) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert tuple(rows[0]) == COLUMNS
    assert len(rows) > 50  # ~100 Hz przez 1 s
    assert rows[-1]["vbus_mV"] == "24000" and rows[-1]["temp_C"] == "35" and rows[-1]["estop"] == "0"
    assert "Hz" in capsys.readouterr().out
