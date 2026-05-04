"""Process, formatting, and root-check helpers."""
from __future__ import annotations
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Sequence

MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")

# ANSI color
_TTY = sys.stdout.isatty()
G  = "\033[32m" if _TTY else ""
Y  = "\033[33m" if _TTY else ""
R  = "\033[31m" if _TTY else ""
B  = "\033[1m"  if _TTY else ""
D  = "\033[2m"  if _TTY else ""
N  = "\033[0m"  if _TTY else ""


class Fail(RuntimeError):
    """Recoverable error to surface to the CLI."""


def require_root() -> None:
    if os.geteuid() != 0:
        raise Fail("this command must run as root (try: sudo btpan ...)")


def normalize_mac(mac: str) -> str:
    mac = mac.strip().upper()
    if not MAC_RE.match(mac):
        raise Fail(f"bad MAC address: {mac!r}")
    return mac


def run(
    argv: Sequence[str],
    check: bool = True,
    capture: bool = False,
    input_: str | None = None,
    quiet: bool = False,
) -> subprocess.CompletedProcess:
    """Run a command. Raises Fail on non-zero unless check=False."""
    if not quiet:
        print(f"{D}$ {' '.join(argv)}{N}", file=sys.stderr)
    res = subprocess.run(
        list(argv),
        check=False,
        text=True,
        input=input_,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    if check and res.returncode != 0:
        out = (res.stderr or res.stdout or "").strip() if capture else ""
        raise Fail(f"command failed ({res.returncode}): {' '.join(argv)}\n{out}")
    return res


def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


def is_active(unit: str) -> bool:
    return run(["systemctl", "is-active", "--quiet", unit], check=False, quiet=True).returncode == 0


def unit_exists(unit: str) -> bool:
    return Path(f"/etc/systemd/system/{unit}").exists()


def write_file(path: Path, content: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    os.chmod(path, mode)


def remove_file(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def detect_default_iface() -> str:
    """Return the interface holding the default IPv4 route, or ''."""
    res = run(["ip", "-4", "route", "show", "default"], capture=True, quiet=True, check=False)
    for line in res.stdout.splitlines():
        parts = line.split()
        if "dev" in parts:
            return parts[parts.index("dev") + 1]
    return ""


def btpan_path() -> str:
    """Absolute path to the currently running btpan executable, for systemd units."""
    p = shutil.which("btpan")
    if p:
        return p
    # fallback: best-effort guess if installed by pip --user during dev
    return sys.argv[0] if sys.argv and Path(sys.argv[0]).is_absolute() else "/usr/local/bin/btpan"


def fmt_bytes(n: int) -> str:
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    f = float(n)
    for u in units:
        if f < 1024:
            return f"{f:6.1f} {u}"
        f /= 1024
    return f"{f:6.1f} PiB"


def hr(label: str = "") -> str:
    if label:
        return f"\n{B}== {label} =={N}\n"
    return "\n"


def kv(rows: Iterable[tuple[str, str]]) -> str:
    rows = list(rows)
    if not rows:
        return ""
    w = max(len(k) for k, _ in rows)
    return "\n".join(f"  {k:<{w}}  {v}" for k, v in rows)
