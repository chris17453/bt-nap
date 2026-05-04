"""Long-running daemon entry points: NAP server, NAP client connection."""
from __future__ import annotations
import signal
import sys
import time

import dbus
from gi.repository import GLib

from . import bluez
from .util import Fail, normalize_mac


def serve(bridge: str = "pan0", alias: str = "") -> int:
    """Foreground NAP server. Used by bt-pan-server.service."""
    bus = bluez.system_bus()
    adapter = bluez.Adapter(bus)
    adapter.make_visible(alias=alias)

    agent = bluez.JustWorksAgent(bus)
    agent.register("NoInputNoOutput")

    nap = bluez.NAPServer(bus, adapter.path, bridge)
    nap.register()

    print(f"[serve] NAP registered on {adapter.address} ({adapter.alias}) -> bridge {bridge}",
          flush=True)

    loop = GLib.MainLoop()

    def shutdown(*_):
        print("[serve] shutting down", flush=True)
        nap.unregister()
        agent.unregister()
        loop.quit()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    loop.run()
    return 0


def connect(server_mac: str, retry_max: int = 12, retry_interval: int = 5) -> int:
    """Foreground NAP client. Used by bt-pan-client.service."""
    server_mac = normalize_mac(server_mac)
    bus = bluez.system_bus()

    print(f"[connect] waiting for adapter + paired device {server_mac}", flush=True)
    adapter = bluez.Adapter(bus)
    adapter.power_on()

    # wait for the device to show up on D-Bus (post-boot ordering)
    dev_path = bluez.wait_for_device(bus, server_mac, timeout=60.0)
    dev = bluez.Device(bus, dev_path)

    last_err = None
    iface = None
    for attempt in range(1, retry_max + 1):
        try:
            iface = dev.connect_nap()
            break
        except dbus.DBusException as e:
            last_err = e.get_dbus_message()
            print(f"[connect] attempt {attempt}/{retry_max} failed: {last_err}",
                  file=sys.stderr, flush=True)
            time.sleep(retry_interval)
    if not iface:
        raise Fail(f"could not connect to NAP after {retry_max} attempts: {last_err}")

    print(f"[connect] connected to NAP -> {iface}", flush=True)

    loop = GLib.MainLoop()

    def shutdown(*_):
        print("[connect] disconnecting", flush=True)
        dev.disconnect_nap()
        loop.quit()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    loop.run()
    return 0
