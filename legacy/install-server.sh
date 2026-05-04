#!/usr/bin/env bash
# install-server.sh — Bluetooth NAP gateway for Fedora/RHEL.
# Brings up a pan0 bridge, registers an "always-accept" pairing agent,
# advertises NAP, NATs traffic out the default-route interface, hands
# DHCP/DNS to clients via dnsmasq. Persistent across reboots.
set -euo pipefail

# ---------------- Tunables ----------------
BRIDGE=pan0
BRIDGE_CIDR=192.168.44.1/24
DHCP_RANGE_START=192.168.44.10
DHCP_RANGE_END=192.168.44.100
DNS_SERVERS="1.1.1.1,8.8.8.8"
UPSTREAM_IF="${UPSTREAM_IF:-$(ip -4 route show default | awk '/default/ {print $5; exit}')}"
ADAPTER_ALIAS="${ADAPTER_ALIAS:-$(hostname -s)-pan}"
# ------------------------------------------

[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
[[ -n "$UPSTREAM_IF" ]] || { echo "no default route — set UPSTREAM_IF=<iface> and re-run" >&2; exit 1; }

BRIDGE_IP="${BRIDGE_CIDR%/*}"

echo ">> upstream:  $UPSTREAM_IF"
echo ">> bridge:    $BRIDGE ($BRIDGE_CIDR)"
echo ">> alias:     $ADAPTER_ALIAS"

echo ">> installing packages"
dnf install -y bluez bluez-libs dnsmasq nftables python3-dbus python3-gobject iproute >/dev/null

echo ">> enabling IPv4 forwarding"
cat >/etc/sysctl.d/99-bt-pan.conf <<EOF
net.ipv4.ip_forward = 1
EOF
sysctl --system >/dev/null

echo ">> excluding $BRIDGE and bnep* from NetworkManager"
mkdir -p /etc/NetworkManager/conf.d
cat >/etc/NetworkManager/conf.d/99-bt-pan.conf <<EOF
[keyfile]
unmanaged-devices=interface-name:$BRIDGE;interface-name:bnep*
EOF
systemctl reload NetworkManager 2>/dev/null || true

echo ">> writing nftables rules"
mkdir -p /etc/nftables
cat >/etc/nftables/bt-pan.nft <<EOF
#!/usr/sbin/nft -f
add table inet bt-pan
delete table inet bt-pan
table inet bt-pan {
    chain postrouting {
        type nat hook postrouting priority srcnat;
        ip saddr ${BRIDGE_CIDR} oifname "${UPSTREAM_IF}" masquerade
    }
    chain forward {
        type filter hook forward priority filter; policy accept;
        iifname "${BRIDGE}" oifname "${UPSTREAM_IF}" accept
        iifname "${UPSTREAM_IF}" oifname "${BRIDGE}" ct state related,established accept
    }
}
EOF
chmod 0644 /etc/nftables/bt-pan.nft

echo ">> installing NAP server helper"
install -D -m 0755 /dev/stdin /usr/local/sbin/bt-nap-server <<'PYEOF'
#!/usr/bin/env python3
"""bt-nap-server: register BlueZ NAP profile + a NoInputNoOutput pairing agent.
Holds the D-Bus connection for the lifetime of the process. Unregisters on
SIGTERM/SIGINT."""
import os, sys, signal
import dbus, dbus.service, dbus.mainloop.glib
from gi.repository import GLib

BRIDGE = sys.argv[1] if len(sys.argv) > 1 else "pan0"
ALIAS  = os.environ.get("BT_ALIAS", "")

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SystemBus()

omgr = dbus.Interface(bus.get_object("org.bluez", "/"),
                      "org.freedesktop.DBus.ObjectManager")
adapter_path = next((p for p, ifs in omgr.GetManagedObjects().items()
                     if "org.bluez.NetworkServer1" in ifs), None)
if not adapter_path:
    sys.exit("no NAP-capable adapter present")

server = dbus.Interface(bus.get_object("org.bluez", adapter_path),
                        "org.bluez.NetworkServer1")
props  = dbus.Interface(bus.get_object("org.bluez", adapter_path),
                        "org.freedesktop.DBus.Properties")

class Agent(dbus.service.Object):
    @dbus.service.method("org.bluez.Agent1", in_signature="",   out_signature="")
    def Release(self): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def AuthorizeService(self, device, uuid): return
    @dbus.service.method("org.bluez.Agent1", in_signature="o",  out_signature="s")
    def RequestPinCode(self, device): return "0000"
    @dbus.service.method("org.bluez.Agent1", in_signature="o",  out_signature="u")
    def RequestPasskey(self, device): return dbus.UInt32(0)
    @dbus.service.method("org.bluez.Agent1", in_signature="ouq",out_signature="")
    def DisplayPasskey(self, device, passkey, entered): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def DisplayPinCode(self, device, pincode): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
    def RequestConfirmation(self, device, passkey): return
    @dbus.service.method("org.bluez.Agent1", in_signature="o",  out_signature="")
    def RequestAuthorization(self, device): return
    @dbus.service.method("org.bluez.Agent1", in_signature="",   out_signature="")
    def Cancel(self): pass

AGENT_PATH = "/com/btpan/agent"
agent = Agent(bus, AGENT_PATH)
amgr  = dbus.Interface(bus.get_object("org.bluez", "/org/bluez"),
                       "org.bluez.AgentManager1")
amgr.RegisterAgent(AGENT_PATH, "NoInputNoOutput")
amgr.RequestDefaultAgent(AGENT_PATH)

props.Set("org.bluez.Adapter1", "Powered",              True)
props.Set("org.bluez.Adapter1", "Pairable",             True)
props.Set("org.bluez.Adapter1", "Discoverable",         True)
props.Set("org.bluez.Adapter1", "DiscoverableTimeout",  dbus.UInt32(0))
props.Set("org.bluez.Adapter1", "PairableTimeout",      dbus.UInt32(0))
if ALIAS:
    props.Set("org.bluez.Adapter1", "Alias", ALIAS)

server.Register("nap", BRIDGE)
print(f"NAP registered: {adapter_path} -> {BRIDGE}", flush=True)

loop = GLib.MainLoop()
def shutdown(*_):
    try: server.Unregister("nap")
    except Exception: pass
    try: amgr.UnregisterAgent(AGENT_PATH)
    except Exception: pass
    loop.quit()
signal.signal(signal.SIGTERM, shutdown)
signal.signal(signal.SIGINT,  shutdown)
loop.run()
PYEOF

echo ">> writing systemd units"
cat >/etc/systemd/system/bt-pan-bridge.service <<EOF
[Unit]
Description=Bluetooth PAN bridge ($BRIDGE)
After=network-pre.target
Before=network.target NetworkManager.service
DefaultDependencies=no

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/ip link add name $BRIDGE type bridge
ExecStart=/usr/sbin/ip addr add $BRIDGE_CIDR dev $BRIDGE
ExecStart=/usr/sbin/ip link set $BRIDGE up
ExecStop=-/usr/sbin/ip link del $BRIDGE

[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/bt-pan-nft.service <<EOF
[Unit]
Description=Bluetooth PAN nftables (NAT + forward)
After=bt-pan-bridge.service
Requires=bt-pan-bridge.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/nftables/bt-pan.nft
ExecStop=-/usr/sbin/nft delete table inet bt-pan

[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/bt-pan-dnsmasq.service <<EOF
[Unit]
Description=Bluetooth PAN DHCP/DNS
After=bt-pan-bridge.service
Requires=bt-pan-bridge.service

[Service]
Type=simple
ExecStart=/usr/sbin/dnsmasq --keep-in-foreground \\
    --interface=$BRIDGE --bind-interfaces \\
    --dhcp-range=$DHCP_RANGE_START,$DHCP_RANGE_END,12h \\
    --dhcp-option=option:router,$BRIDGE_IP \\
    --dhcp-option=option:dns-server,$DNS_SERVERS \\
    --except-interface=lo --no-resolv --log-dhcp \\
    --pid-file=/run/bt-pan-dnsmasq.pid
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/bt-nap-server.service <<EOF
[Unit]
Description=Bluetooth NAP server (BlueZ)
After=bluetooth.service bt-pan-bridge.service
Requires=bluetooth.service bt-pan-bridge.service

[Service]
Type=simple
Environment=BT_ALIAS=$ADAPTER_ALIAS
ExecStart=/usr/local/sbin/bt-nap-server $BRIDGE
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

echo ">> installing bt-pan-status"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [[ -f "$SCRIPT_DIR/bt-pan-status" ]]; then
    install -m 0755 "$SCRIPT_DIR/bt-pan-status" /usr/local/sbin/bt-pan-status
else
    echo "   (skipped: bt-pan-status not next to install-server.sh)"
fi

echo ">> reloading + enabling units"
systemctl daemon-reload
systemctl enable --now \
    bt-pan-bridge.service \
    bt-pan-nft.service \
    bt-pan-dnsmasq.service \
    bt-nap-server.service

# bake firewalld rules in case it's switched on later (no-op while inactive)
if command -v firewall-cmd >/dev/null; then
    echo ">> seeding firewalld permanent rules (for if/when firewalld is enabled)"
    firewall-cmd --permanent --new-zone=btpan 2>/dev/null || true
    firewall-cmd --permanent --zone=btpan --set-target=ACCEPT 2>/dev/null || true
    firewall-cmd --permanent --zone=btpan --add-interface="$BRIDGE" 2>/dev/null || true
    firewall-cmd --permanent --zone=btpan --add-masquerade 2>/dev/null || true
    firewall-cmd --permanent --add-masquerade 2>/dev/null || true
    if systemctl is-active --quiet firewalld; then
        firewall-cmd --reload >/dev/null || true
    fi
fi

MAC="$(bluetoothctl show | awk '/^Controller/ {print $2; exit}')"
cat <<EOF

==========================================================
  Bluetooth NAP gateway is up.
    Adapter MAC : $MAC
    Alias       : $ADAPTER_ALIAS
    Bridge      : $BRIDGE ($BRIDGE_CIDR)
    Upstream    : $UPSTREAM_IF
    DHCP range  : $DHCP_RANGE_START - $DHCP_RANGE_END

  On the Fedora client, run:
      sudo ./install-client.sh $MAC

  Health check (one command, sums it up):
      sudo bt-pan-status

  Or piecemeal:
      systemctl status bt-pan-bridge bt-pan-nft bt-pan-dnsmasq bt-nap-server
      bluetoothctl show           # look for "Network Access Point" UUID
      ip -br addr show $BRIDGE
      nft list table inet bt-pan
==========================================================
EOF
