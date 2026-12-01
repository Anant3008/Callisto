import csv
import gzip
import socket
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from io import StringIO
from math import isfinite
from urllib import request
from urllib.error import HTTPError
from zlib import error as DecompressionError

from skyfield.api import EarthSatellite, load

_ISS_CATALOG_NUMBER = 25544
_ISS_URL = f"https://celestrak.org/NORAD/elements/gp.php?CATNR={_ISS_CATALOG_NUMBER}&FORMAT=csv"
_TIMEOUT_SECONDS = 10
_MAX_CSV_BYTES = 8192
_TIMESCALE = load.timescale(builtin=True)
_ORBITAL_FIELDS = (
    "MEAN_MOTION", "ECCENTRICITY", "INCLINATION", "RA_OF_ASC_NODE",
    "ARG_OF_PERICENTER", "MEAN_ANOMALY", "BSTAR", "MEAN_MOTION_DOT", "MEAN_MOTION_DDOT",
)


class OrbitalDataError(ValueError):
    """The provider response does not contain usable ISS orbital elements."""


class OrbitalDataUnavailableError(RuntimeError):
    """The orbital elements could not be fetched from CelesTrak."""

    def __init__(self, message: str = "", *, retry_at: datetime | None = None) -> None:
        super().__init__(message)
        self.retry_at = retry_at


def _parse_retry_after(header: str) -> datetime | None:
    value = header.strip()
    try:
        if value.isascii() and value.isdecimal():
            return datetime.now(timezone.utc) + timedelta(seconds=int(value))
        retry_at = parsedate_to_datetime(value)
        return retry_at.astimezone(timezone.utc) if retry_at.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


class _RejectRedirects(request.HTTPRedirectHandler):
    # The provider requires callers to stop on any non-200 response.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _connect_with_family_fallback(
    address: tuple[str, int], timeout: float | None, source_address: tuple[str, int] | None = None,
) -> socket.socket:
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError("getaddrinfo returns an empty list")
    # Try IPv4 first when multiple address families exist to avoid blackholed IPv6 hangs.
    ordered = sorted(infos, key=lambda info: 0 if info[0] == socket.AF_INET else 1)
    last_error: OSError | None = None
    for index, (family, socktype, proto, _, sockaddr) in enumerate(ordered):
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socktype, proto)
            if timeout is not None:
                per_attempt = min(timeout, 3.0) if index < len(ordered) - 1 else timeout
                sock.settimeout(per_attempt)
            if source_address is not None:
                sock.bind(source_address)
            sock.connect(sockaddr)
            sock.settimeout(timeout)
            return sock
        except OSError as exc:
            last_error = exc
            if sock is not None:
                sock.close()
    assert last_error is not None
    raise last_error


class _ResilientHTTPSConnection(HTTPSConnection):
    def connect(self) -> None:
        timeout = None if self.timeout is socket._GLOBAL_DEFAULT_TIMEOUT else self.timeout
        sock = _connect_with_family_fallback((self.host, self.port), timeout, self.source_address)
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class ResilientHTTPSHandler(request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_ResilientHTTPSConnection, req, context=self._context)


_OPENER = request.build_opener(ResilientHTTPSHandler(), _RejectRedirects())


def download_iss_csv() -> bytes:
    """Fetch one ISS GP snapshot for a manual or scheduled refresh."""
    orbital_request = request.Request(_ISS_URL, headers={"Accept-Encoding": "gzip"})
    try:
        with _OPENER.open(orbital_request, timeout=_TIMEOUT_SECONDS) as response:
            encoding = response.headers.get("Content-Encoding", "identity").lower()
            if encoding == "gzip":
                with gzip.GzipFile(fileobj=response) as stream:
                    body = stream.read(_MAX_CSV_BYTES + 1)
            elif encoding == "identity":
                body = response.read(_MAX_CSV_BYTES + 1)
            else:
                raise OrbitalDataError("Unsupported CelesTrak content encoding")
    except HTTPError as error:
        header = error.headers.get("Retry-After", "") if error.headers is not None else ""
        error.close()
        raise OrbitalDataUnavailableError(
            f"CelesTrak returned HTTP {error.code}", retry_at=_parse_retry_after(header)
        ) from error
    except (gzip.BadGzipFile, EOFError, DecompressionError) as error:
        raise OrbitalDataError("CelesTrak returned invalid gzip data") from error
    except (OSError, HTTPException) as error:
        raise OrbitalDataUnavailableError("Could not fetch ISS elements from CelesTrak") from error

    if len(body) > _MAX_CSV_BYTES:
        raise OrbitalDataError("CelesTrak returned more data than expected for one ISS record")
    return body


def fetch_iss() -> EarthSatellite:
    return parse_iss_csv(download_iss_csv())


def parse_iss_csv(body: bytes) -> EarthSatellite:
    try:
        rows = list(csv.DictReader(StringIO(body.decode("utf-8-sig")), strict=True))
        if len(rows) != 1 or None in rows[0] or int(rows[0]["NORAD_CAT_ID"]) != _ISS_CATALOG_NUMBER:
            raise ValueError("Expected one ISS record")
        fields = rows[0]
        if not all(isfinite(float(fields[key])) for key in _ORBITAL_FIELDS):
            raise ValueError("Orbital fields must be finite")
        if float(fields["MEAN_MOTION"]) <= 0 or not 0 <= float(fields["ECCENTRICITY"]) < 1:
            raise ValueError("Invalid mean motion or eccentricity")
        satellite = EarthSatellite.from_omm(_TIMESCALE, fields)
        position = satellite.at(satellite.epoch)
        if position.message or not all(isfinite(component) for component in position.xyz.km):
            raise ValueError("SGP4 failed to propagate the supplied epoch")
        return satellite
    except (csv.Error, KeyError, TypeError, ValueError, OverflowError) as error:
        raise OrbitalDataError("CelesTrak returned invalid ISS elements") from error
