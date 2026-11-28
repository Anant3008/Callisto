from datetime import datetime, timedelta, timezone
from os import environ
from pathlib import Path
from tempfile import NamedTemporaryFile

from filelock import FileLock, Timeout

from callisto.celestrak import (
    OrbitalDataError,
    OrbitalDataUnavailableError,
    download_iss_csv,
    parse_iss_csv,
)

_REFRESH_INTERVAL = timedelta(hours=2)


def iss_cache_path() -> Path:
    configured = environ.get("CALLISTO_ISS_CACHE")
    return Path(configured).expanduser() if configured else Path.home() / ".cache/callisto/iss.csv"


def refresh_iss_cache(path: Path) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(path.with_name(f"{path.name}.lock"), timeout=0):
            return _refresh_locked(path)
    except Timeout:
        return False


def _refresh_locked(path: Path) -> bool:
    attempt = path.with_name(f"{path.name}.checked")
    now = datetime.now(timezone.utc)
    for timestamp_source in (attempt, path):
        try:
            fetched_at = datetime.fromtimestamp(timestamp_source.stat().st_mtime, timezone.utc)
        except FileNotFoundError:
            continue
        if now - fetched_at < _REFRESH_INTERVAL:
            return False
        break

    # Older versions left an empty marker. Its timestamp still supplies the cooldown.
    if attempt.exists():
        try:
            retry_at = datetime.fromisoformat(attempt.read_text(encoding="ascii").strip())
        except ValueError:
            pass
        else:
            if retry_at.tzinfo is not None and now < retry_at:
                return False

    attempt.write_text("", encoding="ascii")
    try:
        body = download_iss_csv()
    except OrbitalDataUnavailableError as error:
        if error.retry_at is not None:
            attempt.write_text(error.retry_at.isoformat(), encoding="ascii")
        raise
    incoming = parse_iss_csv(body)
    try:
        current = parse_iss_csv(path.read_bytes())
    except (FileNotFoundError, OrbitalDataError):
        pass
    else:
        if incoming.epoch.utc_datetime() <= current.epoch.utc_datetime():
            return False

    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(body)
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return True


def main() -> None:
    path = iss_cache_path()
    try:
        updated = refresh_iss_cache(path)
    except (OrbitalDataError, OrbitalDataUnavailableError, OSError) as error:
        raise SystemExit(str(error)) from error
    print(f"ISS snapshot refreshed at {path}" if updated else "No new ISS snapshot published")


if __name__ == "__main__":
    main()
