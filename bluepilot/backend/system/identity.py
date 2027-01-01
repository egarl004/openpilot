#!/usr/bin/env python3
"""
What this device is running and which Wi-Fi network it is on, for the iOS tuner app.

Served as extra fields of GET /api/system/device-info:

  git_commit, git_branch, git_remote   the software that is running now
  wifi_ssid                            the network's name, or None when not on Wi-Fi

The app compares the commit with GitHub, and lists devices it has connected to by network name.
"""

import logging
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

# Written by manager.py when the software starts. An update that has been downloaded but not
# installed yet does not change them, so they always describe the code that is driving.
GIT_PARAMS = {"git_commit": "GitCommit", "git_branch": "GitBranch", "git_remote": "GitRemote"}


def _text(value: Any) -> Optional[str]:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return (value.strip() or None) if isinstance(value, str) else None


def decode_ssid(escaped: str) -> Optional[str]:
    """Undo wpa_supplicant's escaping: it reports every byte outside printable ASCII as \\xNN."""
    try:
        name = escaped.encode("ascii").decode("unicode_escape").encode("latin-1").decode("utf-8", errors="replace")
    except UnicodeError:
        name = escaped
    # A hidden network can show up as a run of NUL bytes, which is no name at all.
    return name if name.strip("\0 ") else None


def get_wifi_ssid(wpa_command: Optional[Callable[[str], Dict[str, str]]] = None) -> Optional[str]:
    """Name of the Wi-Fi network the device is on, or of its own hotspot while tethering."""
    try:
        if wpa_command is None:
            from openpilot.system.hardware.tici.hardware import wpa_supplicant_cmd as wpa_command
        status = wpa_command("STATUS")
    except Exception as e:   # not a comma device, Wi-Fi off, or wpa_supplicant didn't answer in time
        logger.debug(f"Wi-Fi name not available: {e}")
        return None
    if status.get("wpa_state") != "COMPLETED":
        return None
    return decode_ssid(status.get("ssid", ""))


def describe(params, wpa_command: Optional[Callable[[str], Dict[str, str]]] = None) -> Dict[str, Optional[str]]:
    info: Dict[str, Optional[str]] = {}
    for field, key in GIT_PARAMS.items():
        try:
            info[field] = _text(params.get(key))
        except Exception as e:
            logger.debug(f"Error reading {key}: {e}")
            info[field] = None
    info["wifi_ssid"] = get_wifi_ssid(wpa_command)
    return info
