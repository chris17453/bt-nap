#!/usr/bin/env bash
# install-client.sh — Bluetooth NAP client for Fedora.
# Pairs + trusts the server, then installs a systemd unit that reconnects
# on every boot. NetworkManager handles DHCP on the resulting bnep0.
#
# usage: sudo ./install-client.sh AA:BB:CC:DD:EE:FF
set -euo pipefail

SERVER_MAC="${1:-}"
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
[[ -n "$SERVER_MAC" ]] || { echo "usage: $0 AA:BB:CC:DD:EE:FF" >&2; exit 1; }
[[ "$SERVER_MAC" =~ ^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$ ]] \
    || { echo "bad MAC: $SERVER_MAC" >&2; exit 1; }

SERVER_MAC="${SERVER_MAC^^}"

echo ">> installing packages"
dnf install -y bluez python3-dbus python3-gobject NetworkManager iproute >/dev/null

echo ">> ensuring bluetoothd is up + adapter powered"
systemctl enable --now bluetooth >/dev/null
bluetoothctl power on >/dev/null 2>&1 || true

if bluetoothctl info "$SERVER_MAC" 2>/dev/null | grep -q "Paired: yes"; then
    echo ">> already paired with $SERVER_MAC"
else
    echo ">> scanning for $SERVER_MAC (12s)"
    bluetoothctl --timeout 12 scan on >/dev/null 2>&1 || true

    echo ">> pairing + trusting"
    bluetoothctl <<EOF >/dev/null
power on
agent NoInputNoOutput
default-agent
pair $SERVER_MAC
trust $SERVER_MAC
EOF
    sleep 2
    if ! bluetoothctl info "$SERVER_MAC" 2>/dev/null | grep -q "Paired: yes"; then
        echo "!! pairing did not succeed automatically." >&2
        echo "   try manually: sudo bluetoothctl" >&2
        echo "                 power on; agent NoInputNoOutput; default-agent" >&2
        echo "                 scan on    (wait until you see $SERVER_MAC)" >&2
        echo "                 pair $SERVER_MAC; trust $SERVER_MAC" >&2
        exit 1
    fi
fi

echo ">> creating NetworkManager profile for bnep0 (DHCP)"
if ! nmcli -t -f NAME connection show | grep -qx "bt-pan"; then
    nmcli connection add type ethernet con-name bt-pan ifname bnep0 \
        ipv4.method auto ipv6.method auto autoconnect yes >/dev/null
fi

echo ">> installing client helper"
install -D -m 0755 /dev/stdin /usr/local/sbin/bt-nap-client <<'PYEOF'
#!/usr/bin/env python3
"""bt-nap-client: connect to a paired BlueZ NAP server and hold the D-Bus
connection. Disconnects cleanly on SIGTERM/SIGINT. NetworkManager handles
DHCP on the resulting bnep* interface."""
import sys, signal, time
import dbus, dbus.mainloop.glib
from gi.repository import GLib

if len(sys.argv) < 2:
    sys.exit("usage: bt-nap-client AA:BB:CC:DD:EE:FF")
mac      = sys.argv[1].upper()
mac_path = "dev_" + mac.replace(":", "_")

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus  = dbus.SystemBus()
omgr = dbus.Interface(bus.get_object("org.bluez", "/"),
                      "org.freedesktop.DBus.ObjectManager")

def find_device():
    return next((p for p, ifs in omgr.GetManagedObjects().items()
                 if "org.bluez.Network1" in ifs and p.endswith(mac_path)), None)

dev_path = None
for _ in range(60):  # up to 60 s — bluetoothd may still be initializing
    dev_path = find_device()
    if dev_path:
        break
    time.sleep(1)
if not dev_path:
    sys.exit(f"device {mac} not present — pair it first with bluetoothctl")

# adapter the device sits under, e.g. /org/bluez/hci0
adapter_path = "/" + "/".join(dev_path.strip("/").split("/")[:-1])
ap = dbus.Interface(bus.get_object("org.bluez", adapter_path),
                    "org.freedesktop.DBus.Properties")
ap.Set("org.bluez.Adapter1", "Powered", True)

net = dbus.Interface(bus.get_object("org.bluez", dev_path),
                     "org.bluez.Network1")

# retry Connect — server may not be in range or NAP may not be advertised yet
iface = None
for attempt in range(1, 13):
    try:
        iface = net.Connect("nap")
        break
    except dbus.DBusException as e:
        print(f"connect attempt {attempt} failed: {e.get_dbus_message()}",
              file=sys.stderr, flush=True)
        time.sleep(5)
if not iface:
    sys.exit("could not connect to NAP after 12 attempts")

print(f"connected to NAP -> {iface}", flush=True)

loop = GLib.MainLoop()
def shutdown(*_):
    try: net.Disconnect()
    except Exception: pass
    loop.quit()
signal.signal(signal.SIGTERM, shutdown)
signal.signal(signal.SIGINT,  shutdown)
loop.run()
PYEOF

echo ">> writing systemd unit"
cat >/etc/systemd/system/bt-nap-client.service <<EOF
[Unit]
Description=Bluetooth NAP client -> $SERVER_MAC
After=bluetooth.service NetworkManager.service
Wants=bluetooth.service

[Service]
Type=simple
ExecStart=/usr/local/sbin/bt-nap-client $SERVER_MAC
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

echo ">> installing bt-pan-status"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [[ -f "$SCRIPT_DIR/bt-pan-status" ]]; then
    install -m 0755 "$SCRIPT_DIR/bt-pan-status" /usr/local/sbin/bt-pan-status
else
    echo "   (skipped: bt-pan-status not next to install-client.sh)"
fi

systemctl daemon-reload
systemctl enable --now bt-nap-client.service

# seed firewalld permanent rule (no-op if firewalld is off; survives if turned on later)
if command -v firewall-cmd >/dev/null; then
    firewall-cmd --permanent --zone=trusted --add-interface=bnep0 2>/dev/null || true
    if systemctl is-active --quiet firewalld; then
        firewall-cmd --reload >/dev/null || true
    fi
fi

cat <<EOF

==========================================================
  Client connected to NAP server $SERVER_MAC.
  Service: bt-nap-client.service  (auto-starts on boot)

  Verify (one command):
      sudo bt-pan-status

  Or piecemeal:
      systemctl status bt-nap-client
      bluetoothctl info $SERVER_MAC    # look for "Network Access Point"
      ip -br addr show bnep0
      ping -c 3 1.1.1.1
==========================================================
EOF
