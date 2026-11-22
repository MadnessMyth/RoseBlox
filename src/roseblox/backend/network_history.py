"""Roblox server connections the activity watcher has seen, for the Networking tab.

The watcher runs as its own process; this store is the shared record between it and
the Networking tab in the main window. The watcher appends on every GameJoined, the log
marker that says the Player connected to a server, and the tab reads. Only public server
addresses are kept: an IP, the place it served, where it is, and the round-trip latency
the watcher measured.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .activity import public_address
from .library import default_data_directory

_DEFAULT_MAX_SERVERS = 200
_VERSION = 1
_DAY_SECONDS = 86_400


@dataclass
class ConnectionRecord:
    """One public Roblox server IP the watcher has seen the Player connect to."""

    address: str
    region: str | None
    best_ping_ms: int | None
    last_ping_ms: int | None
    connections: int
    last_seen: float
    place_id: int | None
    job_id: str | None


@dataclass
class RegionStat:
    """A region aggregated across every server the watcher has located there."""

    region: str
    best_ping_ms: int | None
    connections: int
    last_seen: float


_EXPORT_VERSION = 1


def default_network_history_path() -> Path:
    return default_data_directory() / "network_history.json"


class NetworkHistoryStore:
    """Public Roblox servers the Player connected to, keyed by address.

    Repeated connections to the same server bump its count and refresh last_seen rather
    than adding a row, so the Networking tab reads one entry per IP. ``retention_days``
    and ``max_servers`` cap growth: pass them to record() to prune on write, and to
    load() to hide stale entries from the view without deleting them.
    """

    def __init__(self, path: Path | None = None, *, clock=time.time) -> None:
        self.path = Path(path) if path is not None else default_network_history_path()
        self._clock = clock

    def load(self, *, retention_days: int | None = None) -> list[ConnectionRecord]:
        """Recorded servers, newest first; stale ones are hidden when retention is set."""
        cutoff = self._retention_cutoff(retention_days)
        servers = self._read().get("servers")
        records: list[ConnectionRecord] = []
        if isinstance(servers, dict):
            for address, raw in servers.items():
                record = _record_from(address, raw)
                if record is not None and (cutoff is None or record.last_seen >= cutoff):
                    records.append(record)
        records.sort(key=lambda item: item.last_seen, reverse=True)
        return records

    def best_regions(self, *, retention_days: int | None = None) -> list[RegionStat]:
        """Regions the watcher has located a server in, ranked by their best ping."""
        grouped: dict[str, RegionStat] = {}
        for record in self.load(retention_days=retention_days):
            if not record.region:
                continue
            stat = grouped.get(record.region)
            if stat is None:
                grouped[record.region] = RegionStat(
                    region=record.region,
                    best_ping_ms=record.best_ping_ms,
                    connections=record.connections,
                    last_seen=record.last_seen,
                )
            else:
                stat.connections += record.connections
                stat.last_seen = max(stat.last_seen, record.last_seen)
                if record.best_ping_ms is not None and (
                    stat.best_ping_ms is None or record.best_ping_ms < stat.best_ping_ms
                ):
                    stat.best_ping_ms = record.best_ping_ms
        return sorted(grouped.values(), key=_region_sort_key)

    def record(
        self,
        address: str,
        *,
        place_id: int | None = None,
        job_id: str | None = None,
        region: str | None = None,
        ping_ms: int | None = None,
        timestamp: float | None = None,
        retention_days: int | None = None,
        max_servers: int | None = None,
    ) -> None:
        """Note a connection to ``address``; private or malformed addresses are ignored."""
        checked = public_address(address)
        if checked is None:
            return
        when = timestamp if timestamp is not None else self._clock()
        with self._file_lock():
            document = self._read()
            servers = document.setdefault("servers", {})
            existing = _record_from(checked, servers.get(checked)) or ConnectionRecord(
                address=checked, region=None, best_ping_ms=None, last_ping_ms=None,
                connections=0, last_seen=0.0, place_id=None, job_id=None,
            )
            existing.connections += 1
            existing.last_seen = when
            if ping_ms is not None:
                existing.last_ping_ms = ping_ms
                if existing.best_ping_ms is None or ping_ms < existing.best_ping_ms:
                    existing.best_ping_ms = ping_ms
            if region:
                existing.region = region
            if place_id is not None:
                existing.place_id = place_id
            if job_id is not None:
                existing.job_id = job_id
            servers[checked] = _record_to_dict(existing)
            _prune(
                servers,
                max_servers=max_servers,
                retention_days=retention_days,
                min_connections=None,
                now=when,
            )
            self._write(document)

    def update_ping(
        self, address: str, *, region: str | None = None, ping_ms: int | None = None
    ) -> None:
        """Refresh a known server's ping (and region if it was missing) without bumping its count."""
        checked = public_address(address)
        if checked is None:
            return
        with self._file_lock():
            document = self._read()
            servers = document.setdefault("servers", {})
            existing = _record_from(checked, servers.get(checked))
            if existing is None:
                return
            if ping_ms is not None:
                existing.last_ping_ms = ping_ms
                if existing.best_ping_ms is None or ping_ms < existing.best_ping_ms:
                    existing.best_ping_ms = ping_ms
            if region:
                existing.region = region
            servers[checked] = _record_to_dict(existing)
            self._write(document)

    def delete(self, address: str) -> bool:
        """Remove one server by address; returns whether it was present."""
        checked = public_address(address)
        if checked is None:
            return False
        with self._file_lock():
            document = self._read()
            servers = document.get("servers")
            if not isinstance(servers, dict) or checked not in servers:
                return False
            del servers[checked]
            self._write(document)
            return True

    def clear(self) -> None:
        """Remove every recorded server."""
        with self._file_lock():
            document = self._read()
            if not document.get("servers"):
                return
            document["servers"] = {}
            self._write(document)

    def prune(
        self,
        *,
        retention_days: int | None = None,
        max_servers: int | None = None,
        min_connections: int | None = None,
    ) -> int:
        """Physically delete stale, over-cap and rarely-joined servers.

        ``load`` only hides stale entries from the view; the history file keeps them.
        Without this call the store grows without bound between joins, because
        ``record`` is the only other path that prunes, and it runs only when the
        watcher logs a new connection. Call this on startup so the caps take effect
        every time the tab opens. Returns the number of servers removed.
        """
        with self._file_lock():
            document = self._read()
            servers = document.get("servers")
            if not isinstance(servers, dict) or not servers:
                return 0
            before = len(servers)
            _prune(
                servers,
                max_servers=max_servers,
                retention_days=retention_days,
                min_connections=min_connections,
                now=self._clock(),
            )
            removed = before - len(servers)
            if removed:
                self._write(document)
            return removed

    def _retention_cutoff(self, retention_days: int | None) -> float | None:
        if retention_days is None or retention_days <= 0:
            return None
        return self._clock() - retention_days * _DAY_SECONDS

    @contextlib.contextmanager
    def _file_lock(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            stream = open(self.path.with_name(self.path.name + ".lock"), "a")
        except OSError:
            # A store that cannot be locked still loads and records; only the read-modify-write
            # is then not guarded against a concurrent writer, which the atomic replace absorbs.
            yield
            return
        with stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": _VERSION, "servers": {}}
        except (OSError, UnicodeError, json.JSONDecodeError):
            # A corrupted history is rebuilt from scratch rather than blocking the watcher.
            return {"version": _VERSION, "servers": {}}

    def _write(self, document: dict) -> None:
        temporary_path: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as stream:
                temporary_path = Path(stream.name)
                json.dump(document, stream, indent=2, sort_keys=True)
                stream.write("\n")
            os.replace(temporary_path, self.path)
        except OSError:
            if temporary_path is not None:
                with contextlib.suppress(OSError):
                    temporary_path.unlink(missing_ok=True)
            raise


def _record_from(address: str, raw: object) -> ConnectionRecord | None:
    if not isinstance(raw, dict):
        return None
    try:
        return ConnectionRecord(
            address=str(address),
            region=_opt_str(raw.get("region")),
            best_ping_ms=_opt_int(raw.get("best_ping_ms")),
            last_ping_ms=_opt_int(raw.get("last_ping_ms")),
            connections=int(raw.get("connections", 0)),
            last_seen=float(raw.get("last_seen", 0.0)),
            place_id=_opt_int(raw.get("place_id")),
            job_id=_opt_str(raw.get("job_id")),
        )
    except (TypeError, ValueError):
        return None


def _record_to_dict(record: ConnectionRecord) -> dict:
    return {
        "region": record.region,
        "best_ping_ms": record.best_ping_ms,
        "last_ping_ms": record.last_ping_ms,
        "connections": record.connections,
        "last_seen": record.last_seen,
        "place_id": record.place_id,
        "job_id": record.job_id,
    }


def _opt_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _opt_str(value: object) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return None


def _region_sort_key(stat: RegionStat):
    # A measured ping sorts the region by it; an unknown ping sits last, then by name.
    return (stat.best_ping_ms if stat.best_ping_ms is not None else 1_000_000, stat.region)


def _prune(
    servers: dict, *, max_servers: int | None, retention_days: int | None,
    min_connections: int | None, now: float,
) -> None:
    cap = max_servers if max_servers and max_servers > 0 else _DEFAULT_MAX_SERVERS
    if retention_days and retention_days > 0:
        cutoff = now - retention_days * _DAY_SECONDS
        for address in [a for a, raw in servers.items() if _is_stale(raw, cutoff)]:
            del servers[address]
    if min_connections and min_connections > 1:
        for address in [a for a, raw in servers.items() if _connections_below(raw, min_connections)]:
            del servers[address]
    if len(servers) <= cap:
        return
    aging = []
    for address, raw in servers.items():
        record = _record_from(address, raw)
        if record is not None:
            aging.append((record.last_seen, address))
    aging.sort()
    for _seen, address in aging[: len(aging) - cap]:
        del servers[address]


def _is_stale(raw: object, cutoff: float) -> bool:
    if not isinstance(raw, dict):
        return True
    try:
        return float(raw.get("last_seen", 0.0)) < cutoff
    except (TypeError, ValueError):
        return True


def _connections_below(raw: object, minimum: int) -> bool:
    if not isinstance(raw, dict):
        return True
    try:
        return int(raw.get("connections", 0)) < minimum
    except (TypeError, ValueError):
        return True


def to_export_dict(
    records: list[ConnectionRecord],
    regions: list[RegionStat],
    *,
    record_connections: bool,
    retention_days: int,
    max_servers: int,
    prune_on_startup: bool,
    min_connections: int,
    exported_at: float,
) -> dict:
    """Assemble the Networking tab's current view into a JSON-serializable dict.

    The page passes the values it already read from the store and settings; this
    function only shapes them, so it stays testable without GTK.
    """
    best = regions[0] if regions else None
    return {
        "format_version": _EXPORT_VERSION,
        "exported_at": _format_iso(exported_at),
        "settings": {
            "record_connections": record_connections,
            "retention_days": retention_days,
            "max_servers": max_servers,
            "prune_on_startup": prune_on_startup,
            "min_connections": min_connections,
        },
        "summary": {
            "servers": len(records),
            "total_connections": sum(r.connections for r in records),
            "best_region": best.region if best else None,
            "best_ping_ms": best.best_ping_ms if best else None,
        },
        "regions": [
            {
                "region": s.region,
                "best_ping_ms": s.best_ping_ms,
                "connections": s.connections,
                "last_seen": _format_iso(s.last_seen),
            }
            for s in regions
        ],
        "servers": [
            {
                "address": r.address,
                "region": r.region,
                "best_ping_ms": r.best_ping_ms,
                "last_ping_ms": r.last_ping_ms,
                "connections": r.connections,
                "last_seen": _format_iso(r.last_seen),
                "place_id": r.place_id,
                "job_id": r.job_id,
            }
            for r in records
        ],
    }


def to_markdown(
    records: list[ConnectionRecord],
    regions: list[RegionStat],
    *,
    record_connections: bool,
    retention_days: int,
    max_servers: int,
    prune_on_startup: bool,
    min_connections: int,
    exported_at: float,
) -> str:
    """Render the Networking tab's view as Markdown an LLM or person can read."""
    best = regions[0] if regions else None
    lines: list[str] = [
        "# Roseblox network stats",
        "",
        f"Exported: {_format_iso(exported_at) or 'unknown'}",
        "",
        "## Settings",
        "",
        f"- Record connections: {'on' if record_connections else 'off'}",
        f"- Keep servers for: {retention_days} days",
        f"- Maximum servers: {max_servers}",
        f"- Prune on startup: {'on' if prune_on_startup else 'off'}",
        f"- Minimum joins to keep: {min_connections}",
        "",
        "## Summary",
        "",
        f"- Servers recorded: {len(records)}",
        f"- Total connections: {sum(r.connections for r in records)}",
    ]
    if best:
        ping = f"{best.best_ping_ms} ms" if best.best_ping_ms is not None else "unknown"
        lines.append(f"- Best region: {best.region} ({ping})")
    lines.append("")
    if regions:
        lines += [
            "## Best regions",
            "",
            "| Region | Best ping | Connections | Last seen |",
            "| --- | --- | --- | --- |",
        ]
        for s in regions:
            ping = str(s.best_ping_ms) if s.best_ping_ms is not None else "—"
            lines.append(f"| {s.region} | {ping} ms | {s.connections} | {_format_iso(s.last_seen) or 'unknown'} |")
        lines.append("")
    if records:
        lines += [
            "## Servers",
            "",
            "| Address | Region | Last ping | Best ping | Joins | Last seen | Place |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for r in records:
            region = r.region or "—"
            last = str(r.last_ping_ms) if r.last_ping_ms is not None else "—"
            best_ping = str(r.best_ping_ms) if r.best_ping_ms is not None else "—"
            place = str(r.place_id) if r.place_id is not None else "—"
            lines.append(
                f"| {r.address} | {region} | {last} ms | {best_ping} ms | {r.connections} "
                f"| {_format_iso(r.last_seen) or 'unknown'} | {place} |"
            )
        lines.append("")
    return "\n".join(lines)


def _format_iso(timestamp: float) -> str | None:
    if not timestamp:
        return None
    try:
        return datetime.fromtimestamp(timestamp).astimezone().isoformat()
    except (OSError, ValueError, OverflowError):
        return None
