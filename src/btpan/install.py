"""Install/uninstall orchestration for server and client roles."""
from __future__ import annotations
import socket

from . import config, services, system
from .util import Fail, run, detect_default_iface, normalize_mac, remove_file


# Old unit names from the pre-package bash install. Cleaned up on install
# so a stale daemon doesn't fight the new one for the NAP D-Bus registration.
_LEGACY_UNITS = (
    "bt-nap-server.service",
    "bt-nap-client.service",
)


def _cleanup_legacy() -> None:
    for u in _LEGACY_UNITS:
        run(["systemctl", "disable", "--now", u], check=False, capture=True, quiet=True)
        remove_file(config.SYSTEMD_DIR / u)
    # legacy helpers in /usr/local/sbin
    for f in ("/usr/local/sbin/bt-nap-server", "/usr/local/sbin/bt-nap-client",
              "/usr/local/sbin/bt-pan-status"):
        from pathlib import Path
        try:
            Path(f).unlink()
        except FileNotFoundError:
            pass
    run(["systemctl", "daemon-reload"], capture=True, quiet=True)


def install_server(srv: "config.ServerConfig", start: bool = True) -> None:
    """Run the full server-side install. Idempotent."""
    if srv.upstream == "auto" or not srv.upstream:
        srv.upstream = detect_default_iface()
        if not srv.upstream:
            raise Fail("could not detect default-route interface; pass --upstream <iface>")
    if not srv.alias:
        srv.alias = f"{socket.gethostname().split('.')[0]}-pan"

    print(f"[install-server] bridge={srv.bridge} cidr={srv.cidr} upstream={srv.upstream} alias={srv.alias}")

    _cleanup_legacy()

    # packages — best effort; if pkgs are missing here, units will fail loudly later
    run([
        "dnf", "install", "-y",
        "bluez", "dnsmasq", "nftables", "iproute", "NetworkManager",
        "python3-dbus", "python3-gobject",
    ], check=False, capture=True)

    system.state_dir_init()
    system.modprobe_persist_bnep()
    system.sysctl_enable_forwarding()
    system.nm_set_unmanaged(["pan0", "bnep*"] if srv.bridge == "pan0" else [srv.bridge, "bnep*"])
    system.nft_write(srv.bridge, srv.cidr, srv.upstream)

    services.install_server_units(srv)

    run(["systemctl", "enable", "--now", "bluetooth.service"], capture=True)
    if start:
        services.enable_now(config.SERVER_UNITS)
    else:
        run(["systemctl", "enable", *config.SERVER_UNITS], capture=True)


def install_client(server_mac: str, retry_max: int = 12, retry_interval: int = 5, start: bool = True) -> None:
    server_mac = normalize_mac(server_mac)
    print(f"[install-client] server={server_mac}")

    _cleanup_legacy()

    run([
        "dnf", "install", "-y",
        "bluez", "iproute", "NetworkManager",
        "python3-dbus", "python3-gobject",
    ], check=False, capture=True)

    system.modprobe_persist_bnep()
    system.nm_add_bnep_profile()
    services.install_client_unit(server_mac, retry_max=retry_max, retry_interval=retry_interval)

    run(["systemctl", "enable", "--now", "bluetooth.service"], capture=True)
    if start:
        services.enable_now(config.CLIENT_UNITS)
    else:
        run(["systemctl", "enable", *config.CLIENT_UNITS], capture=True)


def uninstall(role: str = "auto") -> None:
    """Tear down whichever role is installed (or both if role='all')."""
    detected = []
    if role in ("auto", "server", "all") and any((config.SYSTEMD_DIR / u).exists() for u in config.SERVER_UNITS):
        detected.append("server")
    if role in ("auto", "client", "all") and any((config.SYSTEMD_DIR / u).exists() for u in config.CLIENT_UNITS):
        detected.append("client")
    if role in ("server", "client") and role not in detected:
        detected.append(role)
    if not detected:
        print("[uninstall] nothing to remove")
        return

    _cleanup_legacy()

    if "server" in detected:
        services.disable_stop(config.SERVER_UNITS)
        services.remove_units(config.SERVER_UNITS)
        system.nft_unload()
        remove_file(config.NFTABLES_FILE)
        system.bridge_destroy("pan0")
        system.sysctl_remove()
    if "client" in detected:
        services.disable_stop(config.CLIENT_UNITS)
        services.remove_units(config.CLIENT_UNITS)
        system.nm_remove_bnep_profile()

    system.nm_remove_unmanaged()
    system.modprobe_remove_bnep_pin()
    print(f"[uninstall] removed: {', '.join(detected)}")
