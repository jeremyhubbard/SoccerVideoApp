"""Finding the camera on the local network, so nobody has to know its address.

Asks every address on this computer's own private networks whether SSH answers there. The camera
is recognized for certain if its copy tool answers, which needs the connection to be set up.
Before that, Raspberry Pis are recognized by the start of their network hardware address.
"""

from __future__ import annotations

import concurrent.futures
import dataclasses
import ipaddress
import re
import socket
import subprocess
from pathlib import Path
from typing import Callable

from soccervideo import pi

# Registered to Raspberry Pi (Trading) Ltd and the Raspberry Pi Foundation.
RASPBERRY = (
    "b8:27:eb", "dc:a6:32", "e4:5f:01", "d8:3a:dd", "28:cd:c1", "2c:cf:67", "88:a2:9e", "98:fe:54",
    "8c:1f:64:34:a", "f0:40:af:9",
)
_ANSWER_S = 1.5
_AT_ONCE = 128
_ADDRESS_AND_MAC = re.compile(r"(\d+\.\d+\.\d+\.\d+)\b.*?\b((?:[0-9a-f]{1,2}[:-]){5}[0-9a-f]{1,2})\b", re.I)


@dataclasses.dataclass
class Found:
    address: str  # what to connect to: a name if there's one that works, else the IP address
    ip: str
    raspberry: bool
    camera: bool  # the copy tool answered

    @property
    def title(self) -> str:
        kind = "the camera" if self.camera else "Raspberry Pi" if self.raspberry else "unknown device"
        return f"{self.address} ({kind})" if self.address == self.ip else f"{self.address} ({kind}, {self.ip})"


def own_networks() -> list:
    """The private networks this computer is on, each at most 254 addresses around its own."""
    from PySide6.QtNetwork import QNetworkInterface

    networks = []
    for interface in QNetworkInterface.allInterfaces():
        flags = interface.flags()
        if not flags & QNetworkInterface.IsRunning or flags & (QNetworkInterface.IsLoopBack | QNetworkInterface.IsPointToPoint):
            continue
        if interface.type() == QNetworkInterface.Virtual or interface.humanReadableName().startswith("vEthernet"):
            continue  # virtual machines on this very computer
        for entry in interface.addressEntries():
            network = around(entry.ip().toString(), entry.prefixLength())
            if network and network not in networks:
                networks.append(network)
    return networks


def around(address: str, prefix: int):
    """The network to search, or None if it isn't an ordinary home network."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return None  # IPv6
    if not ip.is_private or ip.is_link_local or ip.is_loopback or not 0 < prefix <= 30:
        return None
    return ipaddress.ip_network(f"{ip}/{max(prefix, 24)}", strict=False)


def answers_ssh(ip: str) -> bool:
    try:
        with socket.create_connection((ip, 22), timeout=_ANSWER_S) as connection:
            connection.settimeout(_ANSWER_S)
            return connection.recv(20).startswith(b"SSH-")
    except OSError:
        return False


def read_macs(text: str) -> dict:
    """{IP address: hardware address} from "arp -a" or /proc/net/arp. Macs leave out leading zeros."""
    macs = {}
    for line in text.splitlines():
        match = _ADDRESS_AND_MAC.search(line)
        if match:
            macs[match[1]] = ":".join(part.zfill(2) for part in re.split("[:-]", match[2].lower()))
    return macs


def known_macs() -> dict:
    """This computer knows the hardware address of every device it just talked to."""
    try:
        return read_macs(Path("/proc/net/arp").read_text())
    except OSError:
        pass
    try:
        result = subprocess.run(["arp", "-a"], capture_output=True, timeout=10, creationflags=pi._NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return {}
    return read_macs(result.stdout.decode("ascii", "replace"))


def working_name(ip: str) -> str:
    """A name for this device that leads back to it. Unlike the IP address, it stays the same."""
    try:
        name = socket.gethostbyaddr(ip)[0].split(".")[0]
        if pi._SAFE_NAME.fullmatch(name):
            for candidate in (f"{name}.local", name):
                try:
                    if ip in socket.gethostbyname_ex(candidate)[2]:
                        return candidate
                except OSError:
                    continue
    except OSError:
        pass
    return ip


def find_cameras(user: str, said: Callable, stopped: Callable) -> list:
    """Every camera or Raspberry Pi found, the most likely first."""
    addresses = [str(ip) for network in own_networks() for ip in network.hosts()]
    if not addresses:
        raise pi.PiError("This computer isn't connected to a home network.")
    open_ones = []
    with concurrent.futures.ThreadPoolExecutor(_AT_ONCE) as pool:
        jobs = {pool.submit(answers_ssh, ip): ip for ip in addresses}
        for done, job in enumerate(concurrent.futures.as_completed(jobs), 1):
            if stopped():
                pool.shutdown(cancel_futures=True)
                raise pi.Stopped
            if job.result():
                open_ones.append(jobs[job])
            said(done / len(addresses))
    macs = known_macs()

    def look_closer(ip: str) -> Found:
        raspberry = macs.get(ip, "").startswith(RASPBERRY)
        camera = False
        if pi.KEY.is_file():
            try:
                camera = pi.Pi(ip, user).is_camera()
            except pi.PiError:
                pass  # an unusable user name
        return Found(working_name(ip), ip, raspberry or camera, camera)

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        found = list(pool.map(look_closer, open_ones))
    if stopped():
        raise pi.Stopped
    for wanted in (lambda f: f.camera, lambda f: f.raspberry, lambda f: True):
        some = [f for f in found if wanted(f)]
        if some:
            return sorted(some, key=lambda f: ipaddress.IPv4Address(f.ip))
    return []
