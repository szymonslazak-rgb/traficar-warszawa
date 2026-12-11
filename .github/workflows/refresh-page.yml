"""Przebudowuje strone z danych zapisanych przez kolektor, bez czytania mapy."""
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from bolt import BoltData
from report import write_report
from traficar_collector import git_push

WARSAW = ZoneInfo("Europe/Warsaw")


def main() -> int:
    data_root = Path(os.environ.get("DATA_ROOT", "_data"))
    report = Path("docs/index.html")
    password = os.environ.get("PAGE_PASSWORD") or None
    if not password:
        print("brak PAGE_PASSWORD: nie publikuje strony", file=sys.stderr)
        return 1
    now = datetime.now(WARSAW)
    bolt = BoltData(data_root / "bolt.json")
    write_report(data_root, report, bolt.snapshot(), now, password)
    git_push([str(report.parent)], f"Traficar Warszawa {now:%Y-%m-%d %H:%M} · odswiezona strona")
    return 0


if __name__ == "__main__":
    sys.exit(main())
