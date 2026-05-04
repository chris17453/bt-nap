"""System-level configuration: bridge, sysctl, NetworkManager, nftables, dnsmasq."""
from __future__ import annotations
from pathlib import Path

from . import config
from .util import Fail, run, write_file, remove_file


# ---------- sysctl ----------

def sysctl_enable_forwarding() -> None:
    write_file(config.SYSCTL_DROPIN, "net.ipv4.ip_forward = 1\n")
    run(["sysctl", "--system"], capture=True)


def sysctl_remove() -> None:
    remove_file(config.SYSCTL_DROPIN)
    run(["sysctl", "--system"], capture=True, check=False)


# ---------- NetworkManager ----------

def nm_set_unmanaged(interfaces: list[str]) -> None:
    body = "[keyfile]\nunmanaged-devices=" + ";".join(f"interface-name:{i}" for i in interfaces) + "\n"
    write_file(config.NM_DROPIN, body)
    run(["systemctl", "reload", "NetworkManager"], check=False, capture=True, quiet=True)


def nm_remove_unmanaged() -> None:
    remove_file(config.NM_DROPIN)
    run(["systemctl", "reload", "NetworkManager"], check=False, capture=True, quiet=True)


def nm_add_bnep_profile(con_name: str = "bt-pan") -> None:
    """Idempotently create a NetworkManager DHCP profile for bnep0 on the client."""
    res = run(["nmcli", "-t", "-f", "NAME", "connection", "show"], capture=True, check=False, quiet=True)
    if any(line.strip() == con_name for line in res.stdout.splitlines()):
        return
    run([
        "nmcli", "connection", "add",
        "type", "ethernet",
        "con-name", con_name,
        "ifname", "bnep0",
        "ipv4.method", "auto",
        "ipv6.method", "auto",
        "autoconnect", "yes",
    ], capture=True)


def nm_remove_bnep_profile(con_name: str = "bt-pan") -> None:
    run(["nmcli", "connection", "delete", con_name], check=False, capture=True, quiet=True)


# ---------- bridge ----------

def bridge_exists(name: str) -> bool:
    return run(["ip", "link", "show", name], check=False, capture=True, quiet=True).returncode == 0


def bridge_create(name: str, cidr: str) -> None:
    if not bridge_exists(name):
        run(["ip", "link", "add", "name", name, "type", "bridge"])
    run(["ip", "addr", "replace", cidr, "dev", name])
    run(["ip", "link", "set", name, "up"])


def bridge_destroy(name: str) -> None:
    if bridge_exists(name):
        run(["ip", "link", "del", name], check=False, capture=True, quiet=True)


def bridge_slaves(name: str) -> list[str]:
    p = Path(f"/sys/class/net/{name}/brif")
    if not p.is_dir():
        return []
    return sorted(x.name for x in p.iterdir())


# ---------- nftables ----------

NFT_TEMPLATE = """\
#!/usr/sbin/nft -f
add table inet bt-pan
delete table inet bt-pan
table inet bt-pan {{
    chain postrouting {{
        type nat hook postrouting priority srcnat;
        ip saddr {subnet} oifname "{upstream}" masquerade
    }}
    chain forward {{
        type filter hook forward priority filter; policy accept;
        iifname "{bridge}" oifname "{upstream}" accept
        iifname "{upstream}" oifname "{bridge}" ct state related,established accept
    }}
}}
"""


def nft_write(bridge: str, subnet: str, upstream: str) -> Path:
    if not upstream:
        raise Fail("no upstream interface (set --upstream <iface>)")
    body = NFT_TEMPLATE.format(bridge=bridge, subnet=subnet, upstream=upstream)
    write_file(config.NFTABLES_FILE, body)
    return config.NFTABLES_FILE


def nft_load() -> None:
    run(["nft", "-f", str(config.NFTABLES_FILE)])


def nft_unload() -> None:
    run(["nft", "delete", "table", "inet", "bt-pan"], check=False, capture=True, quiet=True)


def nft_loaded() -> bool:
    res = run(["nft", "list", "table", "inet", "bt-pan"], check=False, capture=True, quiet=True)
    return res.returncode == 0


# ---------- dnsmasq ----------

def dnsmasq_argv(bridge: str, ip: str, dhcp_start: str, dhcp_end: str, dns: str) -> list[str]:
    return [
        "/usr/sbin/dnsmasq",
        "--keep-in-foreground",
        f"--interface={bridge}",
        "--bind-interfaces",
        f"--dhcp-range={dhcp_start},{dhcp_end},12h",
        f"--dhcp-option=option:router,{ip}",
        f"--dhcp-option=option:dns-server,{dns}",
        "--except-interface=lo",
        "--no-resolv",
        "--log-dhcp",
        f"--dhcp-leasefile={config.DNSMASQ_LEASES}",
        "--pid-file=/run/bt-pan-dnsmasq.pid",
    ]


# ---------- modprobe ----------

def modprobe_persist_bnep() -> None:
    write_file(Path("/etc/modules-load.d/bt-pan-bnep.conf"), "bnep\n")
    run(["modprobe", "bnep"], check=False, capture=True, quiet=True)


def modprobe_remove_bnep_pin() -> None:
    remove_file(Path("/etc/modules-load.d/bt-pan-bnep.conf"))


# ---------- state dir ----------

def state_dir_init() -> None:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)


# ---------- net stats ----------

def iface_bytes(iface: str) -> tuple[int, int]:
    """Return (rx_bytes, tx_bytes) or (0, 0) if interface doesn't exist."""
    base = Path(f"/sys/class/net/{iface}/statistics")
    try:
        rx = int((base / "rx_bytes").read_text().strip())
        tx = int((base / "tx_bytes").read_text().strip())
        return rx, tx
    except FileNotFoundError:
        return 0, 0
