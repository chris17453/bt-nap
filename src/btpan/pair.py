"""Interactive scan + pair flow with explicit MAC confirmation (anti-MITM)."""
from __future__ import annotations
import time

import click

from . import bluez
from .bluez import Adapter, Device, all_devices, has_nap_uuid, system_bus
from .util import B, D, G, N, R, Y, Fail, normalize_mac


def scan(seconds: int = 10, only_nap: bool = False) -> list[dict]:
    """Run a discovery cycle and return a deduped list of seen devices."""
    bus = system_bus()
    ad = Adapter(bus)
    ad.power_on()

    seen_before = {d["_path"] for d in all_devices(bus)}
    ad.start_discovery()
    try:
        time.sleep(seconds)
    finally:
        ad.stop_discovery()

    rows: list[dict] = []
    for d in all_devices(bus):
        is_new = d["_path"] not in seen_before
        uuids = [str(u) for u in (d.get("UUIDs") or [])]
        nap = has_nap_uuid(uuids)
        if only_nap and not nap:
            continue
        rows.append({
            "address":  str(d.get("Address", "")),
            "alias":    str(d.get("Alias", "")),
            "rssi":     int(d.get("RSSI", 0)) if d.get("RSSI") is not None else None,
            "paired":   bool(d.get("Paired", False)),
            "nap":      nap,
            "new":      is_new,
            "_path":    d["_path"],
        })
    rows.sort(key=lambda r: (-(r["rssi"] or -200), r["address"]))
    return rows


def render_scan(rows: list[dict]) -> str:
    if not rows:
        return f"{Y}no devices found{N}"
    out = [f"  {'#':<3} {'address':<17}  {'rssi':>4}  {'flags':<22}  alias"]
    for i, r in enumerate(rows):
        flags = []
        if r["nap"]:    flags.append(f"{G}nap{N}")
        if r["paired"]: flags.append("paired")
        if r["new"]:    flags.append(f"{D}new{N}")
        rssi = f"{r['rssi']}" if r["rssi"] is not None else "  ?"
        out.append(f"  {i:<3} {r['address']:<17}  {rssi:>4}  {' '.join(flags):<22}  {r['alias']}")
    return "\n".join(out)


def pair_and_trust(mac: str, expect_alias: str = "") -> Device:
    """Pair (if needed) and trust a device. Returns the Device wrapper."""
    mac = normalize_mac(mac)
    bus = system_bus()

    # ensure local agent so BlueZ can negotiate confirmation messages
    agent = bluez.JustWorksAgent(bus)
    try:
        agent.register("NoInputNoOutput")
    except Exception:
        pass

    path = bluez.device_path_for(bus, mac)
    if not path:
        # device not yet known — kick a brief discovery
        ad = Adapter(bus)
        ad.power_on()
        ad.start_discovery()
        try:
            for _ in range(15):
                time.sleep(1)
                path = bluez.device_path_for(bus, mac)
                if path:
                    break
        finally:
            ad.stop_discovery()
    if not path:
        agent.unregister()
        raise Fail(f"could not discover {mac} (out of range or wrong address)")

    dev = Device(bus, path)
    if expect_alias and expect_alias != dev.alias:
        agent.unregister()
        raise Fail(f"alias mismatch: expected {expect_alias!r}, got {dev.alias!r}")

    if not dev.paired:
        click.echo(f"[pair] pairing with {mac} ({dev.alias})...")
        try:
            dev.pair()
        except Exception as e:
            agent.unregister()
            raise Fail(f"pair failed: {e}")
    if not dev.trusted:
        dev.trust()
    click.echo(f"[pair] {G}paired and trusted{N} {mac} ({dev.alias})")
    agent.unregister()
    return dev


def unpair(mac: str) -> None:
    mac = normalize_mac(mac)
    bus = system_bus()
    path = bluez.device_path_for(bus, mac)
    if not path:
        return
    Adapter(bus).remove_device(path)
