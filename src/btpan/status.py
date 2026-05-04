"""Health checks for server and client roles."""
from __future__ import annotations
import json as _json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Literal

import dbus

from . import config, services
from .bluez import Adapter, Device, has_nap_uuid, system_bus
from . import system as sysmod
from .util import G, Y, R, B, D, N, is_active, run

Severity = Literal["ok", "warn", "fail", "info"]


@dataclass
class Check:
    severity: Severity
    label: str
    detail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def detect_role() -> str:
    if any((config.SYSTEMD_DIR / u).exists() for u in config.SERVER_UNITS):
        return "server"
    if any((config.SYSTEMD_DIR / u).exists() for u in config.CLIENT_UNITS):
        return "client"
    return "server"


def _adapter_checks(checks: list[Check]) -> Adapter | None:
    if not is_active("bluetooth"):
        checks.append(Check("fail", "bluetooth.service active", "service not running"))
        return None
    checks.append(Check("ok", "bluetooth.service active"))
    try:
        bus = system_bus()
        ad = Adapter(bus)
    except Exception as e:
        checks.append(Check("fail", "Bluetooth adapter present", str(e)))
        return None
    checks.append(Check("ok", f"adapter {ad.address} ({ad.alias})"))
    if ad.powered:
        checks.append(Check("ok", "Powered=yes"))
    else:
        checks.append(Check("fail", "Powered", "no — adapter is off"))
    return ad


def server_checks() -> list[Check]:
    out: list[Check] = []
    ad = _adapter_checks(out)

    if ad is not None:
        out.append(Check("ok" if ad.discoverable else "fail",
                         "Discoverable", "yes" if ad.discoverable else "no — clients can't see this device"))
        out.append(Check("ok" if ad.pairable else "fail",
                         "Pairable", "yes" if ad.pairable else "no"))
        if has_nap_uuid(ad.uuids):
            out.append(Check("ok", "NAP UUID advertised", "broadcasting NetworkAccessPoint"))
        else:
            out.append(Check("fail", "NAP UUID advertised", "missing — server is NOT broadcasting NAP"))

    for u in config.SERVER_UNITS:
        out.append(Check("ok" if is_active(u) else "fail", f"{u} active",
                         "" if is_active(u) else "not running"))

    bridge = services.get_unit_exec_arg("bt-pan-server.service", "--bridge") or "pan0"
    if sysmod.bridge_exists(bridge):
        rc = run(["ip", "-4", "-br", "addr", "show", bridge], capture=True, check=False, quiet=True)
        out.append(Check("ok", f"bridge {bridge}", rc.stdout.strip()))
    else:
        out.append(Check("fail", f"bridge {bridge}", "interface missing"))

    fwd = run(["sysctl", "-n", "net.ipv4.ip_forward"], capture=True, check=False, quiet=True)
    if fwd.stdout.strip() == "1":
        out.append(Check("ok", "net.ipv4.ip_forward=1"))
    else:
        out.append(Check("fail", "net.ipv4.ip_forward", fwd.stdout.strip() or "?"))

    if sysmod.nft_loaded():
        out.append(Check("ok", "nftables table inet bt-pan loaded"))
    else:
        out.append(Check("fail", "nftables table inet bt-pan", "missing — NAT/forward not in effect"))

    rc = run(["ss", "-lnup"], capture=True, check=False, quiet=True)
    if any(":67 " in ln or ":67\t" in ln for ln in rc.stdout.splitlines()):
        out.append(Check("ok", "DHCP server listening (UDP/67)"))
    else:
        out.append(Check("warn", "DHCP UDP/67", "no listener visible — clients can connect but get no lease"))

    slaves = sysmod.bridge_slaves(bridge)
    if slaves:
        out.append(Check("ok", "active client links", ", ".join(slaves)))
    else:
        out.append(Check("info", "active client links", "none — no clients connected right now"))

    return out


def client_checks() -> list[Check]:
    out: list[Check] = []
    ad = _adapter_checks(out)

    out.append(Check("ok" if is_active("bt-pan-client.service") else "fail",
                     "bt-pan-client.service active",
                     "" if is_active("bt-pan-client.service") else "not running"))

    server_mac = services.get_unit_exec_arg("bt-pan-client.service", "--server")
    if not server_mac:
        out.append(Check("warn", "client target", "could not parse server MAC from unit"))
        return out
    out.append(Check("info", "configured server", server_mac))

    if ad is not None:
        try:
            dev = Device.by_mac(system_bus(), server_mac)
            for label, val in (("Paired", dev.paired), ("Trusted", dev.trusted), ("Connected", dev.connected)):
                out.append(Check("ok" if val else "fail", label, "yes" if val else "no"))
            if has_nap_uuid(dev.uuids):
                out.append(Check("ok", "server advertises NAP", "gateway is broadcasting"))
            else:
                out.append(Check("warn", "server advertises NAP",
                                 "no — gateway not broadcasting (or stale SDP cache)"))
        except Exception as e:
            out.append(Check("fail", f"device {server_mac}", str(e)))

    if Path("/sys/class/net/bnep0").exists():
        rc = run(["ip", "-4", "-br", "addr", "show", "bnep0"], capture=True, check=False, quiet=True)
        line = rc.stdout.strip()
        out.append(Check("ok" if line and any(c.isdigit() for c in line.split()[-1]) else "warn",
                         "bnep0", line or "no IPv4"))
    else:
        out.append(Check("fail", "bnep0", "interface missing"))

    rc = run(["ping", "-c1", "-W2", "-I", "bnep0", "1.1.1.1"], capture=True, check=False, quiet=True)
    if rc.returncode == 0:
        out.append(Check("ok", "internet via bnep0", "ping 1.1.1.1 ok"))
    else:
        out.append(Check("warn", "internet via bnep0", "1.1.1.1 not reachable through bnep0"))

    return out


def render(checks: list[Check]) -> str:
    icons = {
        "ok":   f"{G}OK{N}",
        "warn": f"{Y}!!{N}",
        "fail": f"{R}XX{N}",
        "info": f"{D}..{N}",
    }
    lines = []
    for c in checks:
        det = f"  {D}{c.detail}{N}" if c.detail else ""
        lines.append(f" {icons[c.severity]} {c.label}{det}")
    return "\n".join(lines)


def render_json(checks: list[Check]) -> str:
    return _json.dumps([c.to_dict() for c in checks], indent=2)


def overall_exit_code(checks: list[Check]) -> int:
    return 1 if any(c.severity == "fail" for c in checks) else 0
