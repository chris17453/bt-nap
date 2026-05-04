"""Defaults and well-known paths."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path

# install paths
SYSTEMD_DIR = Path("/etc/systemd/system")
SYSCTL_DROPIN = Path("/etc/sysctl.d/99-bt-pan.conf")
NM_DROPIN = Path("/etc/NetworkManager/conf.d/99-bt-pan.conf")
NFTABLES_DIR = Path("/etc/nftables")
NFTABLES_FILE = NFTABLES_DIR / "bt-pan.nft"
STATE_DIR = Path("/var/lib/bt-pan")
DNSMASQ_LEASES = STATE_DIR / "dnsmasq.leases"

# unit names
SERVER_UNITS = (
    "bt-pan-bridge.service",
    "bt-pan-nft.service",
    "bt-pan-dnsmasq.service",
    "bt-pan-server.service",
)
CLIENT_UNITS = ("bt-pan-client.service",)
NAP_UUID = "00001116-0000-1000-8000-00805f9b34fb"
NAP_HUMAN = "Network Access Point"


@dataclass
class ServerConfig:
    bridge: str = "pan0"
    cidr: str = "192.168.44.1/24"
    dhcp_start: str = "192.168.44.10"
    dhcp_end: str = "192.168.44.100"
    dns: str = "1.1.1.1,8.8.8.8"
    upstream: str = "auto"
    alias: str = ""

    @property
    def bridge_ip(self) -> str:
        return self.cidr.split("/")[0]

    @property
    def bridge_subnet(self) -> str:
        return self.cidr


@dataclass
class ClientConfig:
    server_mac: str = ""
    autoconnect: bool = True
    retry_max: int = 12
    retry_interval: int = 5
