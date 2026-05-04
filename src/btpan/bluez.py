"""BlueZ D-Bus wrappers: adapter, device, NAP server registration, pairing agent."""
from __future__ import annotations
import time
from typing import Iterator

import dbus
import dbus.mainloop.glib
import dbus.service

from .util import Fail, normalize_mac

BUS_NAME = "org.bluez"
ROOT_PATH = "/"
ADAPTER_IFACE = "org.bluez.Adapter1"
DEVICE_IFACE = "org.bluez.Device1"
NETSERVER_IFACE = "org.bluez.NetworkServer1"
NETWORK_IFACE = "org.bluez.Network1"
AGENT_MGR_IFACE = "org.bluez.AgentManager1"
AGENT_IFACE = "org.bluez.Agent1"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
OBJMGR_IFACE = "org.freedesktop.DBus.ObjectManager"

_mainloop_set = False


def _ensure_mainloop() -> None:
    global _mainloop_set
    if not _mainloop_set:
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        _mainloop_set = True


def system_bus() -> dbus.SystemBus:
    _ensure_mainloop()
    return dbus.SystemBus()


def managed_objects(bus: dbus.SystemBus) -> dict:
    omgr = dbus.Interface(bus.get_object(BUS_NAME, ROOT_PATH), OBJMGR_IFACE)
    return omgr.GetManagedObjects()


# ---------- adapter ----------

def find_adapter_path(bus: dbus.SystemBus) -> str:
    for path, ifaces in managed_objects(bus).items():
        if ADAPTER_IFACE in ifaces:
            return path
    raise Fail("no Bluetooth adapter found (is bluetoothd running?)")


class Adapter:
    def __init__(self, bus: dbus.SystemBus, path: str | None = None):
        self.bus = bus
        self.path = path or find_adapter_path(bus)
        self._obj = bus.get_object(BUS_NAME, self.path)
        self.adapter = dbus.Interface(self._obj, ADAPTER_IFACE)
        self.props = dbus.Interface(self._obj, PROPS_IFACE)

    def get(self, prop: str):
        return self.props.Get(ADAPTER_IFACE, prop)

    def set(self, prop: str, value) -> None:
        self.props.Set(ADAPTER_IFACE, prop, value)

    @property
    def address(self) -> str:
        return str(self.get("Address"))

    @property
    def alias(self) -> str:
        return str(self.get("Alias"))

    @property
    def powered(self) -> bool:
        return bool(self.get("Powered"))

    @property
    def discoverable(self) -> bool:
        return bool(self.get("Discoverable"))

    @property
    def pairable(self) -> bool:
        return bool(self.get("Pairable"))

    @property
    def uuids(self) -> list[str]:
        return [str(u) for u in self.get("UUIDs")]

    def power_on(self) -> None:
        self.set("Powered", True)

    def make_visible(self, alias: str = "") -> None:
        self.set("Powered", True)
        self.set("Pairable", True)
        self.set("Discoverable", True)
        self.set("DiscoverableTimeout", dbus.UInt32(0))
        self.set("PairableTimeout", dbus.UInt32(0))
        if alias:
            self.set("Alias", alias)

    def start_discovery(self) -> None:
        try:
            self.adapter.StartDiscovery()
        except dbus.DBusException as e:
            if "InProgress" not in str(e):
                raise

    def stop_discovery(self) -> None:
        try:
            self.adapter.StopDiscovery()
        except dbus.DBusException:
            pass

    def remove_device(self, device_path: str) -> None:
        try:
            self.adapter.RemoveDevice(device_path)
        except dbus.DBusException:
            pass


# ---------- devices ----------

def device_path_for(bus: dbus.SystemBus, mac: str) -> str | None:
    mac = normalize_mac(mac)
    suffix = "dev_" + mac.replace(":", "_")
    for path, ifaces in managed_objects(bus).items():
        if DEVICE_IFACE in ifaces and path.endswith(suffix):
            return path
    return None


def all_devices(bus: dbus.SystemBus) -> Iterator[dict]:
    for path, ifaces in managed_objects(bus).items():
        if DEVICE_IFACE in ifaces:
            d = dict(ifaces[DEVICE_IFACE])
            d["_path"] = path
            yield d


class Device:
    def __init__(self, bus: dbus.SystemBus, path: str):
        self.bus = bus
        self.path = path
        self._obj = bus.get_object(BUS_NAME, path)
        self.device = dbus.Interface(self._obj, DEVICE_IFACE)
        self.props = dbus.Interface(self._obj, PROPS_IFACE)

    @classmethod
    def by_mac(cls, bus: dbus.SystemBus, mac: str) -> "Device":
        path = device_path_for(bus, mac)
        if not path:
            raise Fail(f"device {mac} not visible to BlueZ — pair it first")
        return cls(bus, path)

    def get(self, prop: str, default=None):
        try:
            return self.props.Get(DEVICE_IFACE, prop)
        except dbus.DBusException:
            return default

    @property
    def address(self) -> str:
        return str(self.get("Address", ""))

    @property
    def alias(self) -> str:
        return str(self.get("Alias", ""))

    @property
    def paired(self) -> bool:
        return bool(self.get("Paired", False))

    @property
    def trusted(self) -> bool:
        return bool(self.get("Trusted", False))

    @property
    def connected(self) -> bool:
        return bool(self.get("Connected", False))

    @property
    def uuids(self) -> list[str]:
        return [str(u) for u in (self.get("UUIDs", []) or [])]

    def trust(self) -> None:
        self.props.Set(DEVICE_IFACE, "Trusted", True)

    def pair(self) -> None:
        self.device.Pair()

    def cancel_pair(self) -> None:
        try:
            self.device.CancelPairing()
        except dbus.DBusException:
            pass

    def connect_nap(self) -> str:
        net = dbus.Interface(self._obj, NETWORK_IFACE)
        return str(net.Connect("nap"))

    def disconnect_nap(self) -> None:
        try:
            net = dbus.Interface(self._obj, NETWORK_IFACE)
            net.Disconnect()
        except dbus.DBusException:
            pass


# ---------- NAP server ----------

class NAPServer:
    """Holds the org.bluez.NetworkServer1 NAP registration for an adapter."""

    def __init__(self, bus: dbus.SystemBus, adapter_path: str, bridge: str):
        self.bus = bus
        self.bridge = bridge
        self._iface = dbus.Interface(bus.get_object(BUS_NAME, adapter_path), NETSERVER_IFACE)
        self._registered = False

    def register(self) -> None:
        self._iface.Register("nap", self.bridge)
        self._registered = True

    def unregister(self) -> None:
        if not self._registered:
            return
        try:
            self._iface.Unregister("nap")
        except dbus.DBusException:
            pass
        self._registered = False


# ---------- pairing agent ----------

class JustWorksAgent(dbus.service.Object):
    """NoInputNoOutput agent: auto-accepts pairing for trusted Just-Works flows."""

    PATH = "/org/bluezpan/Agent"

    def __init__(self, bus: dbus.SystemBus):
        super().__init__(bus, self.PATH)
        self.bus = bus
        self._mgr = dbus.Interface(bus.get_object(BUS_NAME, "/org/bluez"), AGENT_MGR_IFACE)
        self._registered = False

    def register(self, capability: str = "NoInputNoOutput") -> None:
        self._mgr.RegisterAgent(self.PATH, capability)
        self._mgr.RequestDefaultAgent(self.PATH)
        self._registered = True

    def unregister(self) -> None:
        if not self._registered:
            return
        try:
            self._mgr.UnregisterAgent(self.PATH)
        except dbus.DBusException:
            pass
        self._registered = False

    @dbus.service.method(AGENT_IFACE, in_signature="", out_signature="")
    def Release(self): pass

    @dbus.service.method(AGENT_IFACE, in_signature="os", out_signature="")
    def AuthorizeService(self, device, uuid): return

    @dbus.service.method(AGENT_IFACE, in_signature="o", out_signature="s")
    def RequestPinCode(self, device): return "0000"

    @dbus.service.method(AGENT_IFACE, in_signature="o", out_signature="u")
    def RequestPasskey(self, device): return dbus.UInt32(0)

    @dbus.service.method(AGENT_IFACE, in_signature="ouq", out_signature="")
    def DisplayPasskey(self, device, passkey, entered): pass

    @dbus.service.method(AGENT_IFACE, in_signature="os", out_signature="")
    def DisplayPinCode(self, device, pincode): pass

    @dbus.service.method(AGENT_IFACE, in_signature="ou", out_signature="")
    def RequestConfirmation(self, device, passkey): return

    @dbus.service.method(AGENT_IFACE, in_signature="o", out_signature="")
    def RequestAuthorization(self, device): return

    @dbus.service.method(AGENT_IFACE, in_signature="", out_signature="")
    def Cancel(self): pass


# ---------- helpers ----------

def has_nap_uuid(uuids: list[str]) -> bool:
    return any(u.lower().startswith("00001116-") for u in uuids)


def wait_for_device(bus: dbus.SystemBus, mac: str, timeout: float = 30.0) -> str:
    """Block until the device path appears, returning it. Raises Fail on timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        path = device_path_for(bus, mac)
        if path:
            return path
        time.sleep(1.0)
    raise Fail(f"device {mac} did not appear within {timeout:.0f}s")
