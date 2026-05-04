"""Bandwidth, lease, and device telemetry."""
from __future__ import annotations
import json as _json
import time
from dataclasses import dataclass, asdict
from pathlib import Path

from . import config, services
from .bluez import Adapter, Device, all_devices, has_nap_uuid, system_bus
from . import system as sysmod
from .util import B, D, G, N, Y, fmt_bytes, hr, kv


@dataclass
class Snapshot:
    role: str
    bridge: str
    bridge_addr: str
    rx_bytes: int
    tx_bytes: int
    rx_rate: float       # bytes/sec since prior sample (0 on first call)
    tx_rate: float
    paired_devices: list[dict]
    bridge_slaves: list[str]
    leases: list[dict]
    server_mac: str = ""
    server_state: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)


_PRIOR: dict[str, tuple[float, int, int]] = {}  # iface -> (ts, rx, tx)


def _rate_for(iface: str) -> tuple[int, int, float, float]:
    rx, tx = sysmod.iface_bytes(iface)
    now = time.time()
    prior = _PRIOR.get(iface)
    _PRIOR[iface] = (now, rx, tx)
    if not prior:
        return rx, tx, 0.0, 0.0
    dt = max(now - prior[0], 1e-3)
    return rx, tx, max(0, (rx - prior[1]) / dt), max(0, (tx - prior[2]) / dt)


def _read_leases() -> list[dict]:
    out = []
    for p in (config.DNSMASQ_LEASES, Path("/var/lib/misc/dnsmasq.leases")):
        if not p.exists() or p.stat().st_size == 0:
            continue
        for line in p.read_text().splitlines():
            parts = line.split()
            if len(parts) >= 4:
                out.append({"expires": parts[0], "mac": parts[1], "ip": parts[2], "name": parts[3]})
        break
    return out


def _paired_summary(server_mac: str = "") -> list[dict]:
    bus = system_bus()
    rows = []
    for d in all_devices(bus):
        if not d.get("Paired"):
            continue
        rows.append({
            "address": str(d.get("Address", "")),
            "alias":   str(d.get("Alias", "")),
            "trusted": bool(d.get("Trusted", False)),
            "connected": bool(d.get("Connected", False)),
            "nap_advertised": has_nap_uuid([str(u) for u in d.get("UUIDs", []) or []]),
        })
    return rows


def snapshot(role: str = "auto") -> Snapshot:
    if role == "auto":
        from .status import detect_role
        role = detect_role()

    bus = system_bus()
    if role == "server":
        bridge = services.get_unit_exec_arg("bt-pan-server.service", "--bridge") or "pan0"
    else:
        bridge = "bnep0"

    rx, tx, rxr, txr = _rate_for(bridge)
    addr = ""
    if Path(f"/sys/class/net/{bridge}").exists():
        from .util import run
        rc = run(["ip", "-4", "-br", "addr", "show", bridge], capture=True, check=False, quiet=True)
        parts = rc.stdout.split()
        if len(parts) >= 3:
            addr = parts[2]

    leases = _read_leases() if role == "server" else []
    slaves = sysmod.bridge_slaves(bridge) if role == "server" else []

    server_mac = ""
    server_state = None
    if role == "client":
        server_mac = services.get_unit_exec_arg("bt-pan-client.service", "--server")
        if server_mac:
            try:
                dev = Device.by_mac(bus, server_mac)
                server_state = {
                    "paired": dev.paired,
                    "trusted": dev.trusted,
                    "connected": dev.connected,
                    "alias": dev.alias,
                    "nap_advertised": has_nap_uuid(dev.uuids),
                }
            except Exception as e:
                server_state = {"error": str(e)}

    return Snapshot(
        role=role,
        bridge=bridge,
        bridge_addr=addr,
        rx_bytes=rx, tx_bytes=tx, rx_rate=rxr, tx_rate=txr,
        paired_devices=_paired_summary(),
        bridge_slaves=slaves,
        leases=leases,
        server_mac=server_mac,
        server_state=server_state,
    )


def render(snap: Snapshot) -> str:
    parts = []
    parts.append(hr(f"bt-pan stats — role={snap.role}"))
    parts.append(kv([
        ("interface", snap.bridge + (f" ({snap.bridge_addr})" if snap.bridge_addr else "")),
        ("rx total",  fmt_bytes(snap.rx_bytes)),
        ("tx total",  fmt_bytes(snap.tx_bytes)),
        ("rx rate",   f"{fmt_bytes(int(snap.rx_rate))}/s"),
        ("tx rate",   f"{fmt_bytes(int(snap.tx_rate))}/s"),
    ]))

    if snap.role == "server":
        parts.append(hr("active client links"))
        if snap.bridge_slaves:
            for s in snap.bridge_slaves:
                rx, tx = sysmod.iface_bytes(s)
                parts.append(f"  {s:<8}  rx={fmt_bytes(rx)}  tx={fmt_bytes(tx)}")
        else:
            parts.append(f"  {D}none{N}")

        parts.append(hr("DHCP leases"))
        if snap.leases:
            for L in snap.leases:
                parts.append(f"  {L['ip']:<15}  {L['mac']}  {L['name']}")
        else:
            parts.append(f"  {D}none yet{N}")

        parts.append(hr("paired devices"))
        if snap.paired_devices:
            for d in snap.paired_devices:
                flags = []
                flags.append(f"{G}connected{N}" if d["connected"] else f"{D}offline{N}")
                if d["trusted"]: flags.append("trusted")
                if d["nap_advertised"]: flags.append("nap-cap")
                parts.append(f"  {d['address']}  {d['alias']:<24}  {' '.join(flags)}")
        else:
            parts.append(f"  {D}none{N}")

    else:  # client
        parts.append(hr("server"))
        if snap.server_state:
            ss = snap.server_state
            if "error" in ss:
                parts.append(f"  {Y}{ss['error']}{N}")
            else:
                connected = f"{G}connected{N}" if ss["connected"] else f"{R}offline{N}"
                trusted = "trusted" if ss["trusted"] else f"{Y}NOT trusted{N}"
                paired  = "paired"  if ss["paired"]  else f"{R}NOT paired{N}"
                bcast   = "broadcasting NAP" if ss["nap_advertised"] else f"{Y}NAP not advertised{N}"
                parts.append(kv([
                    ("address",    snap.server_mac),
                    ("alias",      ss["alias"]),
                    ("state",      f"{paired}, {trusted}, {connected}"),
                    ("broadcast",  bcast),
                ]))
        else:
            parts.append(f"  {D}no server configured{N}")

    return "\n".join(parts)


def render_json(snap: Snapshot) -> str:
    return _json.dumps(snap.to_dict(), indent=2)
