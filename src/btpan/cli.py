"""Click CLI for the bt-pan tool."""
from __future__ import annotations
import sys
import time

import click

from . import __version__, config, daemon, install as install_mod, pair as pair_mod, services, status, stats
from .bluez import Adapter, Device, all_devices, has_nap_uuid, system_bus
from .util import B, D, G, N, R, Y, Fail, normalize_mac, require_root, run


def _run(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Fail as e:
        click.echo(f"{R}error:{N} {e}", err=True)
        sys.exit(2)


@click.group(
    help="Bluetooth PAN gateway/client management.",
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.version_option(__version__, prog_name="btpan")
def main():
    pass


# -------- install --------

@main.group(help="Install the server or client role.")
def install():
    pass


@install.command("server")
@click.option("--bridge",   default="pan0",           show_default=True)
@click.option("--cidr",     default="192.168.44.1/24", show_default=True)
@click.option("--upstream", default="auto",            show_default=True,
              help="Upstream interface (default: auto-detect from default route)")
@click.option("--alias",    default="",                help="Adapter alias (default: <hostname>-pan)")
@click.option("--dns",      default="1.1.1.1,8.8.8.8", show_default=True)
@click.option("--dhcp-start", default="192.168.44.10", show_default=True)
@click.option("--dhcp-end",   default="192.168.44.100", show_default=True)
@click.option("--start/--no-start", default=True, help="Enable + start units now")
def install_server(bridge, cidr, upstream, alias, dns, dhcp_start, dhcp_end, start):
    """Install the NAP gateway role on this host."""
    require_root()
    srv = config.ServerConfig(
        bridge=bridge, cidr=cidr, upstream=upstream, alias=alias,
        dns=dns, dhcp_start=dhcp_start, dhcp_end=dhcp_end,
    )
    _run(install_mod.install_server, srv, start=start)
    bus = system_bus()
    mac = Adapter(bus).address
    click.echo(f"\n{G}Server installed.{N}  MAC: {B}{mac}{N}")
    click.echo(f"On the client, run:  sudo btpan install client {mac}")


@install.command("client")
@click.argument("server_mac", required=False)
@click.option("--pair", "do_pair", is_flag=True,
              help="Scan + interactive pair before installing.")
@click.option("--retry-max",      default=12, show_default=True)
@click.option("--retry-interval", default=5,  show_default=True)
@click.option("--start/--no-start", default=True)
def install_client(server_mac, do_pair, retry_max, retry_interval, start):
    """Install the NAP client role and connect to SERVER_MAC."""
    require_root()

    if do_pair and not server_mac:
        server_mac = _interactive_pair_pick()
    if not server_mac:
        raise click.UsageError("provide SERVER_MAC, or use --pair to scan + choose")

    server_mac = normalize_mac(server_mac)

    # ensure paired before bringing up the service
    bus = system_bus()
    path = None
    try:
        from .bluez import device_path_for
        path = device_path_for(bus, server_mac)
    except Exception:
        pass
    if not path or not Device(bus, path).paired:
        click.echo(f"[install] {server_mac} not paired yet — pairing now")
        _run(pair_mod.pair_and_trust, server_mac)

    _run(install_mod.install_client, server_mac,
         retry_max=retry_max, retry_interval=retry_interval, start=start)
    click.echo(f"\n{G}Client installed.{N}  Verify with:  btpan status")


def _interactive_pair_pick() -> str:
    click.echo("[pair] scanning 10 s...")
    rows = pair_mod.scan(seconds=10, only_nap=False)
    click.echo(pair_mod.render_scan(rows))
    if not rows:
        raise click.ClickException("no devices visible")
    nap_rows = [r for r in rows if r["nap"]]
    if nap_rows and len(nap_rows) == 1:
        click.echo(f"\n{Y}only one NAP-capable device:{N} {nap_rows[0]['address']} ({nap_rows[0]['alias']})")
    idx = click.prompt("pick #", type=int)
    if idx < 0 or idx >= len(rows):
        raise click.ClickException("out of range")
    chosen = rows[idx]
    click.echo(f"chose: {B}{chosen['address']}{N}  alias={chosen['alias']}")
    if not click.confirm(f"confirm pairing with {chosen['address']}?", default=False):
        raise click.Abort()
    return chosen["address"]


# -------- uninstall --------

@main.command(help="Tear down installed server and/or client role.")
@click.option("--role", type=click.Choice(["auto", "server", "client", "all"]), default="auto")
def uninstall(role):
    require_root()
    _run(install_mod.uninstall, role)


# -------- daemons (used by systemd units) --------

@main.command(hidden=False, help="Run the NAP server daemon (foreground).")
@click.option("--bridge", default="pan0", show_default=True)
@click.option("--alias", default="")
def serve(bridge, alias):
    require_root()
    sys.exit(_run(daemon.serve, bridge=bridge, alias=alias) or 0)


@main.command(help="Run the NAP client connection (foreground).")
@click.option("--server", "server_mac", required=True)
@click.option("--retry-max", default=12, show_default=True)
@click.option("--retry-interval", default=5, show_default=True)
def connect(server_mac, retry_max, retry_interval):
    require_root()
    sys.exit(_run(daemon.connect, server_mac, retry_max=retry_max,
                  retry_interval=retry_interval) or 0)


@main.command(help="Disconnect a one-shot NAP connection (does not stop the systemd service).")
@click.argument("server_mac", required=False)
def disconnect(server_mac):
    require_root()
    if not server_mac:
        server_mac = services.get_unit_exec_arg("bt-pan-client.service", "--server")
    if not server_mac:
        raise click.UsageError("provide SERVER_MAC or have bt-pan-client.service installed")
    bus = system_bus()
    Device.by_mac(bus, server_mac).disconnect_nap()
    click.echo(f"disconnected {server_mac}")


# -------- pairing / device management --------

@main.command(help="Scan for nearby Bluetooth devices.")
@click.option("--seconds", default=10, show_default=True)
@click.option("--nap-only", is_flag=True, help="Only show devices advertising NAP.")
def scan(seconds, nap_only):
    rows = _run(pair_mod.scan, seconds=seconds, only_nap=nap_only)
    click.echo(pair_mod.render_scan(rows))


@main.command(help="Pair (and trust) a device.")
@click.argument("mac", required=False)
@click.option("--alias", default="", help="Require this alias (defends against MAC-spoofing).")
def pair(mac, alias):
    require_root()
    if not mac:
        mac = _interactive_pair_pick()
    _run(pair_mod.pair_and_trust, mac, expect_alias=alias)


@main.command(help="Remove pairing for a device.")
@click.argument("mac")
def unpair(mac):
    require_root()
    _run(pair_mod.unpair, mac)
    click.echo(f"unpaired {mac}")


@main.command(help="List paired devices known to BlueZ.")
def devices():
    bus = system_bus()
    rows = []
    for d in all_devices(bus):
        if not d.get("Paired"):
            continue
        uuids = [str(u) for u in (d.get("UUIDs") or [])]
        rows.append({
            "address":   str(d.get("Address", "")),
            "alias":     str(d.get("Alias", "")),
            "trusted":   bool(d.get("Trusted")),
            "connected": bool(d.get("Connected")),
            "nap":       has_nap_uuid(uuids),
        })
    if not rows:
        click.echo(f"{D}no paired devices{N}")
        return
    click.echo(f"  {'address':<17}  {'flags':<28}  alias")
    for r in rows:
        flags = []
        flags.append(f"{G}connected{N}" if r["connected"] else f"{D}offline{N}")
        if r["trusted"]: flags.append("trusted")
        if r["nap"]:     flags.append(f"{G}nap{N}")
        click.echo(f"  {r['address']}  {' '.join(flags):<28}  {r['alias']}")


# -------- status & stats --------

@main.command(name="status", help="Show health and broadcast state.")
@click.argument("role", type=click.Choice(["auto", "server", "client"]), default="auto")
@click.option("--json", "as_json", is_flag=True)
def status_cmd(role, as_json):
    if role == "auto":
        role = status.detect_role()
    checks = status.server_checks() if role == "server" else status.client_checks()
    if as_json:
        click.echo(status.render_json(checks))
    else:
        click.echo(f"{B}role: {role}{N}")
        click.echo(status.render(checks))
    sys.exit(status.overall_exit_code(checks))


@main.command(name="stats", help="Show bandwidth and connection stats.")
@click.argument("role", type=click.Choice(["auto", "server", "client"]), default="auto")
@click.option("--json", "as_json", is_flag=True)
@click.option("--watch", is_flag=True, help="Repeat every 2 s until Ctrl-C.")
def stats_cmd(role, as_json, watch):
    if not watch:
        snap = stats.snapshot(role)
        click.echo(stats.render_json(snap) if as_json else stats.render(snap))
        return
    try:
        while True:
            snap = stats.snapshot(role)
            click.clear()
            click.echo(stats.render(snap))
            time.sleep(2)
    except KeyboardInterrupt:
        pass


# -------- logs / tail --------

@main.command(help="Follow journal output for bt-pan units.")
@click.option("--since", default="", help="e.g. '1h', '10min', '2025-05-04 12:00'")
def tail(since):
    args = ["journalctl", "-f"]
    for u in (*config.SERVER_UNITS, *config.CLIENT_UNITS):
        args.extend(["-u", u])
    if since:
        args.extend(["--since", since])
    run(args, check=False, quiet=True)


@main.command(help="Print recent journal output for bt-pan units.")
@click.option("--since", default="1h", show_default=True)
@click.option("--lines", default=200, show_default=True)
def logs(since, lines):
    args = ["journalctl", "--no-pager", "-n", str(lines), "--since", since]
    for u in (*config.SERVER_UNITS, *config.CLIENT_UNITS):
        args.extend(["-u", u])
    run(args, check=False, quiet=True)


# -------- doctor --------

@main.command(help="Deeper diagnostics with suggested fixes.")
def doctor():
    click.echo(f"{B}== environment =={N}")
    for c in ("bluetoothctl", "nft", "dnsmasq", "ip", "systemctl", "nmcli"):
        from shutil import which
        path = which(c) or "MISSING"
        sev = G + "OK" + N if path != "MISSING" else R + "XX" + N
        click.echo(f" {sev}  {c:<14}  {path}")

    click.echo(f"\n{B}== bnep module =={N}")
    rc = run(["lsmod"], capture=True, check=False, quiet=True)
    has_bnep = any(line.startswith("bnep ") for line in rc.stdout.splitlines())
    click.echo(f" {'OK' if has_bnep else 'XX'}  bnep loaded: {has_bnep}")

    click.echo(f"\n{B}== rfkill =={N}")
    rc = run(["rfkill", "list", "bluetooth"], capture=True, check=False, quiet=True)
    click.echo(rc.stdout.rstrip() or "(no bluetooth in rfkill)")

    role = status.detect_role()
    click.echo(f"\n{B}== status ({role}) =={N}")
    checks = status.server_checks() if role == "server" else status.client_checks()
    click.echo(status.render(checks))

    fails = [c for c in checks if c.severity == "fail"]
    if fails:
        click.echo(f"\n{B}== suggested fixes =={N}")
        for c in fails:
            click.echo(f"  - {c.label}: {c.detail}")


# -------- service control conveniences --------

@main.command(help="Restart all bt-pan services for the active role.")
def reload():
    require_root()
    role = status.detect_role()
    units = config.SERVER_UNITS if role == "server" else config.CLIENT_UNITS
    run(["systemctl", "restart", *units])
    click.echo(f"restarted: {', '.join(units)}")


if __name__ == "__main__":
    main()
