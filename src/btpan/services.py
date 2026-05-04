"""systemd unit templates and install/remove logic."""
from __future__ import annotations

from . import config
from .util import run, write_file, remove_file, btpan_path


def _bridge_unit(srv: "config.ServerConfig") -> str:
    return f"""[Unit]
Description=Bluetooth PAN bridge ({srv.bridge})
After=network-pre.target
Before=network.target NetworkManager.service
DefaultDependencies=no

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/ip link add name {srv.bridge} type bridge
ExecStart=/usr/sbin/ip addr replace {srv.cidr} dev {srv.bridge}
ExecStart=/usr/sbin/ip link set {srv.bridge} up
ExecStop=-/usr/sbin/ip link del {srv.bridge}

[Install]
WantedBy=multi-user.target
"""


def _nft_unit() -> str:
    return f"""[Unit]
Description=Bluetooth PAN nftables (NAT + forward)
After=bt-pan-bridge.service
Requires=bt-pan-bridge.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f {config.NFTABLES_FILE}
ExecStop=-/usr/sbin/nft delete table inet bt-pan

[Install]
WantedBy=multi-user.target
"""


def _dnsmasq_unit(srv: "config.ServerConfig") -> str:
    args = " \\\n    ".join([
        "--keep-in-foreground",
        f"--interface={srv.bridge}",
        "--bind-interfaces",
        f"--dhcp-range={srv.dhcp_start},{srv.dhcp_end},12h",
        f"--dhcp-option=option:router,{srv.bridge_ip}",
        f"--dhcp-option=option:dns-server,{srv.dns}",
        "--except-interface=lo",
        "--no-resolv",
        "--log-dhcp",
        f"--dhcp-leasefile={config.DNSMASQ_LEASES}",
        "--pid-file=/run/bt-pan-dnsmasq.pid",
    ])
    return f"""[Unit]
Description=Bluetooth PAN DHCP/DNS
After=bt-pan-bridge.service
Requires=bt-pan-bridge.service

[Service]
Type=simple
ExecStartPre=/usr/bin/install -d {config.STATE_DIR}
ExecStart=/usr/sbin/dnsmasq \\
    {args}
Restart=on-failure
RestartSec=2s
SyslogIdentifier=bt-pan-dnsmasq

[Install]
WantedBy=multi-user.target
"""


def _server_unit(srv: "config.ServerConfig", btpan: str) -> str:
    alias_arg = f' --alias "{srv.alias}"' if srv.alias else ""
    return f"""[Unit]
Description=Bluetooth NAP server (BlueZ NetworkServer1)
After=bluetooth.service bt-pan-bridge.service
Requires=bluetooth.service bt-pan-bridge.service

[Service]
Type=simple
ExecStart={btpan} serve --bridge {srv.bridge}{alias_arg}
Restart=on-failure
RestartSec=3s
SyslogIdentifier=bt-pan-server

[Install]
WantedBy=multi-user.target
"""


def _client_unit(server_mac: str, retry_max: int, retry_interval: int, btpan: str) -> str:
    return f"""[Unit]
Description=Bluetooth NAP client -> {server_mac}
After=bluetooth.service NetworkManager.service
Wants=bluetooth.service

[Service]
Type=simple
ExecStart={btpan} connect --server {server_mac} --retry-max {retry_max} --retry-interval {retry_interval}
Restart=on-failure
RestartSec=5s
SyslogIdentifier=bt-pan-client

[Install]
WantedBy=multi-user.target
"""


def install_server_units(srv: "config.ServerConfig") -> None:
    btpan = btpan_path()
    write_file(config.SYSTEMD_DIR / "bt-pan-bridge.service",  _bridge_unit(srv))
    write_file(config.SYSTEMD_DIR / "bt-pan-nft.service",     _nft_unit())
    write_file(config.SYSTEMD_DIR / "bt-pan-dnsmasq.service", _dnsmasq_unit(srv))
    write_file(config.SYSTEMD_DIR / "bt-pan-server.service",  _server_unit(srv, btpan))
    run(["systemctl", "daemon-reload"], capture=True)


def install_client_unit(server_mac: str, retry_max: int = 12, retry_interval: int = 5) -> None:
    btpan = btpan_path()
    write_file(
        config.SYSTEMD_DIR / "bt-pan-client.service",
        _client_unit(server_mac, retry_max, retry_interval, btpan),
    )
    run(["systemctl", "daemon-reload"], capture=True)


def enable_now(units: tuple[str, ...]) -> None:
    run(["systemctl", "enable", "--now", *units])


def disable_stop(units: tuple[str, ...]) -> None:
    run(["systemctl", "disable", "--now", *units], check=False, capture=True, quiet=True)


def remove_units(units: tuple[str, ...]) -> None:
    for u in units:
        remove_file(config.SYSTEMD_DIR / u)
    run(["systemctl", "daemon-reload"], capture=True, quiet=True)


def get_unit_exec_arg(unit: str, flag: str) -> str:
    """Read an --foo BAR style argument from a unit's ExecStart line."""
    p = config.SYSTEMD_DIR / unit
    if not p.exists():
        return ""
    for line in p.read_text().splitlines():
        if line.startswith("ExecStart="):
            tokens = line.split()
            for i, tok in enumerate(tokens):
                if tok == flag and i + 1 < len(tokens):
                    return tokens[i + 1]
    return ""
