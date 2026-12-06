"""RAW header stand-ins shared by injection timeline tests."""

from datetime import datetime, timedelta

from xic_extractor.samples.injection_timeline import InjectionHeader

BASE = datetime(2026, 1, 1, 12)


def header(
    name: str, minute: float, duration: float, *, folder: str = ""
) -> InjectionHeader:
    return InjectionHeader(
        raw_path=f"/batch/{folder}{name}.raw",
        acquisition_source=f"D:/acquired/{name}.raw",
        creation_date=BASE + timedelta(minutes=minute),
        start_time_min=0,
        end_time_min=duration,
        instrument_method=f"{duration}.meth",
    )
