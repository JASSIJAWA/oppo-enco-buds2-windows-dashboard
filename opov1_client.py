"""
OPPO Enco / HeyMelody (OPOv1) Windows Bluetooth RFCOMM client & monitor.

Discovers paired OPPO/OnePlus/Realme earbuds via Windows Bluetooth APIs and SDP,
connects to the OPOv1 RFCOMM channel (`0000079A-D102-11E1-9B23-00025B00A5A5`),
subscribes to live push notifications via `0x0200`/`0x0201`, handles real-time
`0x0204` push events, polls `0x0106` (battery) and `0x0109` (component status),
and caches last-known readings to disk.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import socket
import threading
import time
import uuid
import winreg
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

OPO_SERVICE_UUID = "0000079a-d102-11e1-9b23-00025b00a5a5"
REGISTER_FRAME = bytes.fromhex("AA 0C 00 00 00 85 41 05 00 00 B5 50 A0 69")
GAME_MODE_FEATURE_ID = 6
KSCATEGORY_AUDIO_GUID = "{6994AD04-93EF-11D0-A3CC-00A0C9223196}"
KSPROPSETID_BTAUDIO_GUID = "{7FA06C40-B8F6-4C7E-8556-E8C33A12E54D}"
IOCTL_KS_PROPERTY = 0x002F0003
KSPROPERTY_TYPE_GET = 0x00000001
KSPROPERTY_ONESHOT_RECONNECT = 0
KSPROPERTY_ONESHOT_DISCONNECT = 1
EQ_PRESETS = {
    0: "Original Sound",
    1: "Bass Boost",
    2: "Clear Vocals",
}
KNOWN_PRODUCT_IDS = {
    "120C06": "OPPO Enco Buds2",
    "060C12": "OPPO Enco Buds2",
    "062410": "OPPO Enco Buds",
    "102406": "OPPO Enco Buds",
}


# ---------------------------------------------------------------------------
# Windows Bluetooth discovery & SDP channel lookup via ctypes
# ---------------------------------------------------------------------------

class _SYSTEMTIME(ctypes.Structure):
    _fields_ = [
        ("wYear", wt.WORD),
        ("wMonth", wt.WORD),
        ("wDayOfWeek", wt.WORD),
        ("wDay", wt.WORD),
        ("wHour", wt.WORD),
        ("wMinute", wt.WORD),
        ("wSecond", wt.WORD),
        ("wMilliseconds", wt.WORD),
    ]


class _BLUETOOTH_DEVICE_SEARCH_PARAMS(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("fReturnAuthenticated", wt.BOOL),
        ("fReturnRemembered", wt.BOOL),
        ("fReturnUnknown", wt.BOOL),
        ("fReturnConnected", wt.BOOL),
        ("fIssueInquiry", wt.BOOL),
        ("cTimeoutMultiplier", ctypes.c_ubyte),
        ("hRadio", wt.HANDLE),
    ]


class _BLUETOOTH_DEVICE_INFO(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("Address", ctypes.c_uint64),
        ("ulClassofDevice", wt.ULONG),
        ("fConnected", wt.BOOL),
        ("fRemembered", wt.BOOL),
        ("fAuthenticated", wt.BOOL),
        ("stLastSeen", _SYSTEMTIME),
        ("stLastUsed", _SYSTEMTIME),
        ("szName", wt.WCHAR * 248),
    ]


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _SOCKADDR_BTH(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("addressFamily", ctypes.c_ushort),
        ("btAddr", ctypes.c_uint64),
        ("serviceClassId", _GUID),
        ("port", ctypes.c_ulong),
    ]


class _SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]


class _CSADDR_INFO(ctypes.Structure):
    _fields_ = [
        ("LocalAddr", _SOCKET_ADDRESS),
        ("RemoteAddr", _SOCKET_ADDRESS),
        ("iSocketType", ctypes.c_int),
        ("iProtocol", ctypes.c_int),
    ]


class _WSAQUERYSETW(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("lpszServiceInstanceName", wt.LPWSTR),
        ("lpServiceClassId", ctypes.POINTER(_GUID)),
        ("lpVersion", ctypes.c_void_p),
        ("lpszComment", wt.LPWSTR),
        ("dwNameSpace", wt.DWORD),
        ("lpNSProviderId", ctypes.c_void_p),
        ("lpszContext", wt.LPWSTR),
        ("dwNumberOfProtocols", wt.DWORD),
        ("lpafpProtocols", ctypes.c_void_p),
        ("lpszQueryString", wt.LPWSTR),
        ("dwNumberOfCsAddrs", wt.DWORD),
        ("lpcsaBuffer", ctypes.POINTER(_CSADDR_INFO)),
        ("dwOutputFlags", wt.DWORD),
        ("lpBlob", ctypes.c_void_p),
    ]


class _WSADATA(ctypes.Structure):
    _fields_ = [
        ("wVersion", wt.WORD),
        ("wHighVersion", wt.WORD),
        ("szDescription", ctypes.c_char * 257),
        ("szSystemStatus", ctypes.c_char * 129),
        ("iMaxSockets", ctypes.c_ushort),
        ("iMaxUdpDg", ctypes.c_ushort),
        ("lpVendorInfo", ctypes.c_void_p),
    ]


_BT_API = None
_WS2_API = None


def _get_bt_api():
    global _BT_API
    if _BT_API is None:
        bt = ctypes.WinDLL("BluetoothAPIs.dll")
        bt.BluetoothFindFirstDevice.argtypes = [
            ctypes.POINTER(_BLUETOOTH_DEVICE_SEARCH_PARAMS),
            ctypes.POINTER(_BLUETOOTH_DEVICE_INFO),
        ]
        bt.BluetoothFindFirstDevice.restype = wt.HANDLE
        bt.BluetoothFindNextDevice.argtypes = [
            wt.HANDLE,
            ctypes.POINTER(_BLUETOOTH_DEVICE_INFO),
        ]
        bt.BluetoothFindNextDevice.restype = wt.BOOL
        bt.BluetoothFindDeviceClose.argtypes = [wt.HANDLE]
        bt.BluetoothFindDeviceClose.restype = wt.BOOL
        _BT_API = bt
    return _BT_API


def _get_ws2_api():
    global _WS2_API
    if _WS2_API is None:
        ws2 = ctypes.WinDLL("ws2_32.dll")
        wsa = _WSADATA()
        ws2.WSAStartup(0x0202, ctypes.byref(wsa))
        ws2.WSALookupServiceBeginW.argtypes = [
            ctypes.POINTER(_WSAQUERYSETW),
            wt.DWORD,
            ctypes.POINTER(wt.HANDLE),
        ]
        ws2.WSALookupServiceBeginW.restype = ctypes.c_int
        ws2.WSALookupServiceNextW.argtypes = [
            wt.HANDLE,
            wt.DWORD,
            ctypes.POINTER(wt.DWORD),
            ctypes.c_void_p,
        ]
        ws2.WSALookupServiceNextW.restype = ctypes.c_int
        ws2.WSALookupServiceEnd.argtypes = [wt.HANDLE]
        ws2.WSALookupServiceEnd.restype = ctypes.c_int
        _WS2_API = ws2
    return _WS2_API


def list_paired_bluetooth_devices() -> list[dict]:
    """Return paired/remembered Windows Bluetooth Classic devices."""
    bt = _get_bt_api()
    params = _BLUETOOTH_DEVICE_SEARCH_PARAMS(
        dwSize=ctypes.sizeof(_BLUETOOTH_DEVICE_SEARCH_PARAMS),
        fReturnAuthenticated=True,
        fReturnRemembered=True,
        fReturnConnected=True,
    )
    info = _BLUETOOTH_DEVICE_INFO(dwSize=ctypes.sizeof(_BLUETOOTH_DEVICE_INFO))
    handle = bt.BluetoothFindFirstDevice(ctypes.byref(params), ctypes.byref(info))
    devices: list[dict] = []
    if not handle:
        return devices
    try:
        while True:
            mac = ":".join(f"{(info.Address >> (8 * i)) & 0xFF:02X}" for i in reversed(range(6)))
            devices.append(
                {
                    "name": info.szName,
                    "address": mac,
                    "connected": bool(info.fConnected),
                    "remembered": bool(info.fRemembered),
                }
            )
            if not bt.BluetoothFindNextDevice(handle, ctypes.byref(info)):
                break
    finally:
        bt.BluetoothFindDeviceClose(handle)
    return devices


def resolve_opov1_channel(address: str, flush_cache: bool = True) -> Optional[int]:
    """Look up the RFCOMM channel for OPOv1 (`0000079a-...`) via Windows SDP."""
    ws2 = _get_ws2_api()
    svc_guid = _GUID(
        0x0000079A,
        0xD102,
        0x11E1,
        (ctypes.c_ubyte * 8)(0x9B, 0x23, 0x00, 0x02, 0x5B, 0x00, 0xA5, 0xA5),
    )
    qs = _WSAQUERYSETW()
    qs.dwSize = ctypes.sizeof(_WSAQUERYSETW)
    qs.dwNameSpace = 16  # NS_BTH
    qs.lpServiceClassId = ctypes.pointer(svc_guid)
    qs.lpszContext = address

    flags = 0x0100 | 0x0010  # LUP_RETURN_ADDR | LUP_RETURN_NAME
    if flush_cache:
        flags |= 0x1000  # LUP_FLUSHCACHE

    handle = wt.HANDLE()
    if ws2.WSALookupServiceBeginW(ctypes.byref(qs), flags, ctypes.byref(handle)) != 0:
        return None
    try:
        buf = (ctypes.c_ubyte * 4096)()
        sz = wt.DWORD(len(buf))
        if ws2.WSALookupServiceNextW(handle, flags, ctypes.byref(sz), buf) != 0:
            return None
        res = ctypes.cast(buf, ctypes.POINTER(_WSAQUERYSETW)).contents
        for idx in range(res.dwNumberOfCsAddrs):
            sa = ctypes.cast(
                res.lpcsaBuffer[idx].RemoteAddr.lpSockaddr,
                ctypes.POINTER(_SOCKADDR_BTH),
            ).contents
            if sa.port > 0:
                return int(sa.port)
    finally:
        ws2.WSALookupServiceEnd(handle)
    return None


def find_target_device(preferred_address: Optional[str] = None) -> Optional[dict]:
    """Pick the best connected (or remembered) OPPO/OnePlus/Realme device."""
    devices = list_paired_bluetooth_devices()
    pref = preferred_address.upper() if preferred_address else None

    def score(d: dict) -> tuple[int, int, int, Optional[int]]:
        name = (d["name"] or "").lower()
        oppo_match = int(any(k in name for k in ("oppo", "enco", "oneplus", "nord", "realme", "dizo")))
        buds_match = int("buds" in name)
        brand_match = int(bool(oppo_match or buds_match))
        pref_match = int(bool(pref and (d.get("address") or "").upper() == pref))
        if d["connected"]:
            ch = resolve_opov1_channel(d["address"], flush_cache=False) or resolve_opov1_channel(
                d["address"], flush_cache=True
            )
            if ch is not None:
                return (5, pref_match, oppo_match, ch)
            if brand_match or pref_match:
                return (3, pref_match, oppo_match, None)
            return (0, 0, 0, None)
        if brand_match or pref_match:
            return (2, pref_match, oppo_match, None)
        return (0, 0, 0, None)

    ranked = sorted(
        ((score(d), d) for d in devices),
        key=lambda item: (item[0][0], item[0][1], item[0][2]),
        reverse=True,
    )
    if not ranked:
        return None
    (tier, _pref, _oppo, ch), dev = ranked[0]
    if tier == 0:
        return None
    return {**dev, "channel": ch}


class _KSIDENTIFIER(ctypes.Structure):
    _fields_ = [("Set", _GUID), ("Id", wt.ULONG), ("Flags", wt.ULONG)]


_CFGMGR_API = None
_K32_API = None


def _guid_from_str(guid_str: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(guid_str).bytes_le)


def _get_cfgmgr_api():
    global _CFGMGR_API
    if _CFGMGR_API is None:
        cm = ctypes.WinDLL("cfgmgr32.dll")
        cm.CM_Get_Device_Interface_List_SizeW.argtypes = [
            ctypes.POINTER(wt.ULONG),
            ctypes.POINTER(_GUID),
            wt.LPCWSTR,
            wt.ULONG,
        ]
        cm.CM_Get_Device_Interface_List_SizeW.restype = wt.DWORD
        cm.CM_Get_Device_Interface_ListW.argtypes = [
            ctypes.POINTER(_GUID),
            wt.LPCWSTR,
            ctypes.c_wchar_p,
            wt.ULONG,
            wt.ULONG,
        ]
        cm.CM_Get_Device_Interface_ListW.restype = wt.DWORD
        _CFGMGR_API = cm
    return _CFGMGR_API


def _get_k32_api():
    global _K32_API
    if _K32_API is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [
            wt.LPCWSTR,
            wt.DWORD,
            wt.DWORD,
            ctypes.c_void_p,
            wt.DWORD,
            wt.DWORD,
            wt.HANDLE,
        ]
        k32.CreateFileW.restype = wt.HANDLE
        k32.DeviceIoControl.argtypes = [
            wt.HANDLE,
            wt.DWORD,
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(wt.DWORD),
            ctypes.c_void_p,
        ]
        k32.DeviceIoControl.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL
        _K32_API = k32
    return _K32_API


def find_bt_audio_control_paths(address: str, device_name: str = "") -> list[str]:
    """Find Windows Kernel Streaming A2DP and HFP filter paths for a paired Bluetooth address."""
    if not address:
        return []
    cm = _get_cfgmgr_api()
    g_audio = _guid_from_str(KSCATEGORY_AUDIO_GUID)
    sz = wt.ULONG(0)
    if cm.CM_Get_Device_Interface_List_SizeW(ctypes.byref(sz), ctypes.byref(g_audio), None, 1) != 0 or sz.value <= 1:
        return []
    buf = ctypes.create_unicode_buffer(sz.value)
    if cm.CM_Get_Device_Interface_ListW(ctypes.byref(g_audio), None, buf, sz.value, 1) != 0:
        return []
    all_paths = [p for p in ctypes.wstring_at(buf, sz.value).split("\0") if p]

    mac_compact = address.replace(":", "").replace("-", "").lower()
    candidates: list[str] = []

    # 1) Native Windows BthA2dp / BthHFAud paths matching this MAC (`\src` prioritized)
    src_paths = []
    other_bt_paths = []
    for p in all_paths:
        pl = p.lower()
        if "bthenum#" in pl and mac_compact in pl:
            if pl.endswith("\\src"):
                src_paths.append(p)
            elif not pl.endswith("\\snk"):
                other_bt_paths.append(p)
    candidates.extend(src_paths)
    candidates.extend(other_bt_paths)

    # 2) Intel Smart Sound Technology HFP offload (`IntcBtTopoRender_*`) mapped by FriendlyName
    if device_name:
        suffix_target = f";({device_name})".lower()
        matching_refs: set[str] = set()
        try:
            rk = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\DeviceClasses\{6994ad04-93ef-11d0-a3cc-00a0c9223196}",
            )
            with rk:
                idx = 0
                while True:
                    try:
                        sub = winreg.EnumKey(rk, idx)
                        idx += 1
                    except OSError:
                        break
                    if "ven_8086" not in sub.lower():
                        continue
                    try:
                        with winreg.OpenKey(rk, sub) as sk:
                            j = 0
                            while True:
                                try:
                                    ref = winreg.EnumKey(sk, j)
                                    j += 1
                                except OSError:
                                    break
                                if not ref.lower().startswith("#intcbttoporender_"):
                                    continue
                                try:
                                    with winreg.OpenKey(sk, ref + r"\Device Parameters") as dp:
                                        fn, _ = winreg.QueryValueEx(dp, "FriendlyName")
                                        if suffix_target in str(fn).lower():
                                            matching_refs.add("\\" + ref[1:].lower())
                                except FileNotFoundError:
                                    pass
                    except OSError:
                        pass
        except OSError:
            pass
        if matching_refs:
            for p in all_paths:
                pl = p.lower()
                if any(pl.endswith(ref) for ref in matching_refs):
                    candidates.append(p)

    # Deduplicate case-insensitively while preserving order
    seen: set[str] = set()
    result: list[str] = []
    for p in candidates:
        pl = p.lower()
        if pl not in seen:
            seen.add(pl)
            result.append(p)
    return result


def _send_ks_bt_audio_property(path: str, prop_id: int) -> tuple[bool, int]:
    """Send `KSPROPSETID_BtAudio` one-shot property (`RECONNECT=0`, `DISCONNECT=1`) to a KS filter."""
    k32 = _get_k32_api()
    h = k32.CreateFileW(path, 0xC0000000, 3, None, 3, 0, None)
    if h in (None, 0, -1, 0xFFFFFFFFFFFFFFFF):
        h = k32.CreateFileW(path, 0, 3, None, 3, 0, None)
    if h in (None, 0, -1, 0xFFFFFFFFFFFFFFFF):
        return False, ctypes.get_last_error()
    try:
        prop = _KSIDENTIFIER(_guid_from_str(KSPROPSETID_BTAUDIO_GUID), prop_id, KSPROPERTY_TYPE_GET)
        br = wt.DWORD(0)
        ok = k32.DeviceIoControl(
            h,
            IOCTL_KS_PROPERTY,
            ctypes.byref(prop),
            ctypes.sizeof(prop),
            None,
            0,
            ctypes.byref(br),
            None,
        )
        return bool(ok), ctypes.get_last_error()
    finally:
        k32.CloseHandle(h)


def connect_paired_bluetooth_audio(address: str, device_name: str = "") -> tuple[int, int]:
    """Trigger Windows Bluetooth audio reconnection for `address`; returns `(ok_count, total_paths)`."""
    paths = find_bt_audio_control_paths(address, device_name)
    ok_count = 0
    for path in paths:
        ok, _err = _send_ks_bt_audio_property(path, KSPROPERTY_ONESHOT_RECONNECT)
        if ok:
            ok_count += 1
    return ok_count, len(paths)


def is_bluetooth_device_connected(address: str) -> bool:
    """Return True if Windows currently reports an active Classic Bluetooth ACL link for `address`."""
    if not address:
        return False
    target = address.upper()
    for dev in list_paired_bluetooth_devices():
        if (dev.get("address") or "").upper() == target:
            return bool(dev.get("connected"))
    return False


# ---------------------------------------------------------------------------
# OPOv1 frame codec & parser
# ---------------------------------------------------------------------------

def build_opov1_frame(cmd: int, seq: int, payload: bytes = b"") -> bytes:
    """Build an OPOv1 binary packet (`AA | varint_len | 00 00 | cmd_le | seq | plen_le | payload`)."""
    cmd_lo = cmd & 0xFF
    cmd_hi = (cmd >> 8) & 0xFF
    plen = len(payload)
    body = bytes([0x00, 0x00, cmd_lo, cmd_hi, seq & 0xFF, plen & 0xFF, (plen >> 8) & 0xFF]) + payload
    ln = len(body)
    varint = bytearray()
    while True:
        byte = ln & 0x7F
        ln >>= 7
        if ln:
            varint.append(byte | 0x80)
        else:
            varint.append(byte)
            break
    return b"\xAA" + bytes(varint) + body


def extract_opov1_frames(buffer: bytearray) -> list[dict]:
    """Consume complete OPOv1 frames from `buffer` and return decoded dicts."""
    frames: list[dict] = []
    while True:
        sof = buffer.find(b"\xAA")
        if sof < 0:
            buffer.clear()
            break
        if sof > 0:
            del buffer[:sof]

        idx = 1
        length = 0
        shift = 0
        need_more = False
        bad_varint = False
        while True:
            if idx >= len(buffer):
                need_more = True
                break
            b = buffer[idx]
            idx += 1
            length |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
            if shift > 21:
                bad_varint = True
                break

        if bad_varint:
            del buffer[0:1]
            continue
        if need_more:
            break

        total_len = idx + length
        if total_len < idx + 7:
            del buffer[0:1]
            continue
        if len(buffer) < total_len:
            break

        frame = bytes(buffer[:total_len])
        del buffer[:total_len]

        body = frame[idx:]
        if body[0] != 0 or body[1] != 0:
            continue
        cmd = body[2] | (body[3] << 8)
        seq = body[4]
        plen = body[5] | (body[6] << 8)
        payload = body[7:]
        frames.append(
            {
                "cmd": cmd,
                "seq": seq,
                "plen": plen,
                "payload": payload,
                "raw": frame.hex(" "),
            }
        )
    return frames


def decode_battery_byte(raw: int) -> tuple[Optional[int], bool]:
    """Decode OPOv1 battery byte into `(percent, is_charging)`."""
    charging = bool(raw & 0x80)
    level = raw & 0x7F
    if level > 100 or raw == 0xFF or level == 0x7F:
        return None, charging
    return level, charging


def decode_component_state(part_name: str, raw_state: int, case_live: bool = False) -> dict:
    """
    Decode OPOv1 status byte from `0x0109` or `0x0204 (type=2)`.

    For earbuds (`left`, `right`):
      - bit 7 (`0x80`): charging flag
      - bit 0 (`0x01`): inverted `isInBox` (0 = in case, 1 = out of case)
      - bit 1 (`0x02`): in ear / active
      - `raw & 0x7F == 4`: bud offline / disconnected
    For case (`case`):
      - bit 7 (`0x80`): charging flag
      - bit 2 (`0x04`): inverted `isLidClosed` (1 = lid open, 0 = lid closed)
      - `case_live`: True whenever `0x8106`/`0x0204(1)` currently includes case battery
    """
    state_charging = bool(raw_state & 0x80)
    flags = raw_state & 0x7F

    if part_name == "case":
        lid_open = bool(flags & 0x04)
        if case_live:
            label = "Lid Open" if lid_open else "Lid Closed"
        else:
            label = "Buds Out · Cached"
        return {
            "state_code": raw_state,
            "state_charging": state_charging,
            "in_case": None,
            "lid_open": lid_open,
            "offline": not case_live,
            "label": label,
        }

    # Earbud state
    if flags == 0x04:
        return {
            "state_code": raw_state,
            "state_charging": False,
            "in_case": False,
            "lid_open": None,
            "offline": True,
            "label": "Offline",
        }

    in_case = (flags & 0x01) == 0
    in_ear = (flags & 0x02) != 0
    if in_case:
        label = "In Case"
    elif in_ear:
        label = "Active"
    else:
        label = "Out of Case"

    return {
        "state_code": raw_state,
        "state_charging": state_charging,
        "in_case": in_case,
        "lid_open": None,
        "offline": False,
        "label": label,
    }


def parse_kv_pairs(data: bytes) -> list[tuple[int, int]]:
    """Parse `<count> (id, value)...` telemetry pairs."""
    if not data:
        return []
    count = data[0]
    pairs: list[tuple[int, int]] = []
    pos = 1
    for _ in range(count):
        if pos + 1 >= len(data):
            break
        pairs.append((data[pos], data[pos + 1]))
        pos += 2
    return pairs


def parse_firmware_versions(payload: bytes) -> dict[str, str]:
    """Parse `0x8105` ASCII CSV `comp,sub,ver,...` into Left/Right/Case summaries."""
    if len(payload) < 3:
        return {}
    text = payload[2:].decode("ascii", errors="ignore").strip("\x00 ")
    tokens = [t.strip() for t in text.split(",") if t.strip()]
    grouped: dict[int, list[str]] = {}
    for i in range(0, len(tokens) - 2, 3):
        try:
            comp = int(tokens[i])
        except ValueError:
            continue
        grouped.setdefault(comp, []).append(tokens[i + 2])

    mapping = {1: "left", 2: "right", 3: "case"}
    result: dict[str, str] = {}
    for comp_id, vers in grouped.items():
        key = mapping.get(comp_id, f"part_{comp_id}")
        result[key] = ".".join(vers)
    return result


# ---------------------------------------------------------------------------
# State model & persistent monitor
# ---------------------------------------------------------------------------

@dataclass
class ComponentState:
    level: Optional[int] = None
    charging: bool = False
    in_case: Optional[bool] = None
    lid_open: Optional[bool] = None
    state_code: Optional[int] = None
    state_label: str = "Unknown"
    live: bool = False
    last_seen: Optional[float] = None


@dataclass
class EncoSnapshot:
    device_name: str = "OPPO Enco Buds2"
    address: Optional[str] = None
    rfcomm_channel: Optional[int] = None
    bluetooth_connected: bool = False
    rfcomm_connected: bool = False
    connecting: bool = False
    product_id: Optional[str] = None
    firmware: dict[str, str] = field(default_factory=dict)
    eq_preset: Optional[int] = None
    eq_label: str = "Unknown"
    game_mode: Optional[bool] = None
    left: ComponentState = field(default_factory=ComponentState)
    right: ComponentState = field(default_factory=ComponentState)
    case: ComponentState = field(default_factory=ComponentState)
    updated_at: Optional[float] = None
    error: Optional[str] = None
    raw_frames: dict[str, str] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "device_name": self.device_name,
            "address": self.address,
            "rfcomm_channel": self.rfcomm_channel,
            "bluetooth_connected": self.bluetooth_connected,
            "rfcomm_connected": self.rfcomm_connected,
            "connecting": self.connecting,
            "product_id": self.product_id,
            "firmware": dict(self.firmware),
            "eq_preset": self.eq_preset,
            "eq_label": self.eq_label,
            "game_mode": self.game_mode,
            "left": asdict(self.left),
            "right": asdict(self.right),
            "case": asdict(self.case),
            "updated_at": self.updated_at,
            "error": self.error,
            "raw_frames": dict(self.raw_frames),
            "events": list(self.events),
        }


class EncoMonitor:
    """Background monitor maintaining an RFCOMM link and cached state."""

    def __init__(self, cache_path: Path, poll_interval: float = 1.5) -> None:
        self.cache_path = cache_path
        self.poll_interval = poll_interval
        self._lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._connect_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._refresh_event = threading.Event()
        self._eq_event = threading.Event()
        self._game_event = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._seq = 1
        self._listeners: list[Callable[[dict], None]] = []
        self._snapshot = EncoSnapshot()
        self._batt_charging = {"left": False, "right": False, "case": False}
        self._state_charging = {"left": False, "right": False, "case": False}
        self._connect_msg_until = 0.0
        self._connect_msg: Optional[str] = None
        self._load_cache()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="EncoMonitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        self._close_socket()
        if self._thread:
            self._thread.join(timeout=3.0)

    def subscribe(self, cb: Callable[[dict], None]) -> None:
        with self._lock:
            self._listeners.append(cb)

    def unsubscribe(self, cb: Callable[[dict], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def get_snapshot(self) -> dict:
        with self._lock:
            return self._snapshot.to_dict()

    def request_refresh(self) -> dict:
        """Poll the earbuds immediately if connected, or trigger reconnection."""
        self._refresh_event.clear()
        sent = False
        with self._send_lock:
            sock = self._sock
            if sock is not None:
                try:
                    self._send_cmd(sock, 0x0106)
                    self._send_cmd(sock, 0x0109)
                    self._send_cmd(sock, 0x010F)
                    self._send_cmd(sock, 0x010D, bytes([1, GAME_MODE_FEATURE_ID]))
                    sent = True
                except OSError:
                    self._close_socket()
        if not sent:
            self._wake_event.set()
        else:
            self._refresh_event.wait(timeout=0.9)
        return self.get_snapshot()

    def set_eq_preset(self, preset_id: int) -> dict:
        """Switch Enco Master EQ audio effect (`0=Original`, `1=Bass Boost`, `2=Clear Vocals`)."""
        if preset_id not in EQ_PRESETS:
            raise ValueError(f"Unsupported EQ preset index: {preset_id}")
        self._eq_event.clear()
        sent = False
        with self._send_lock:
            sock = self._sock
            if sock is not None:
                try:
                    self._send_cmd(sock, 0x0406, bytes([preset_id]))
                    sent = True
                except OSError:
                    self._close_socket()
        if sent:
            self._eq_event.wait(timeout=0.9)
        else:
            self._wake_event.set()
        return self.get_snapshot()

    def set_game_mode(self, enabled: bool) -> dict:
        """Toggle low-latency Game Mode (`0x0403 [featureId=6, 1|0]`)."""
        self._game_event.clear()
        sent = False
        with self._send_lock:
            sock = self._sock
            if sock is not None:
                try:
                    self._send_cmd(sock, 0x0403, bytes([GAME_MODE_FEATURE_ID, 1 if enabled else 0]))
                    sent = True
                except OSError:
                    self._close_socket()
        if sent:
            self._game_event.wait(timeout=0.9)
        else:
            self._wake_event.set()
        return self.get_snapshot()

    def connect_bluetooth(self) -> dict:
        """Request Windows to connect paired earbuds (A2DP/HFP audio + OPOv1 RFCOMM)."""
        if not self._connect_lock.acquire(blocking=False):
            return self.get_snapshot()

        try:
            with self._lock:
                pref_addr = self._snapshot.address
            target = find_target_device(preferred_address=pref_addr)
            with self._lock:
                address = (target or {}).get("address") or self._snapshot.address
                name = (target or {}).get("name") or self._snapshot.device_name or "OPPO Enco Buds2"
                cached_ch = (target or {}).get("channel") or self._snapshot.rfcomm_channel or 15

            if not address:
                msg = "No paired OPPO Enco Buds2 found in Windows Bluetooth."
                with self._lock:
                    self._connect_msg = msg
                    self._connect_msg_until = time.monotonic() + 8.0
                    self._snapshot.error = msg
                self._add_event("error", msg)
            else:
                with self._lock:
                    self._snapshot.address = address
                    self._snapshot.device_name = name
                    self._snapshot.connecting = True
                    self._connect_msg = f"Connecting to {name}…"
                    self._connect_msg_until = time.monotonic() + 10.0
                    self._snapshot.error = self._connect_msg
                self._add_event("connect", f"Connect requested for {name} ({address})")
                self._emit()

                bt_ok = is_bluetooth_device_connected(address)
                if bt_ok and self._snapshot.rfcomm_connected:
                    with self._lock:
                        self._connect_msg_until = 0.0
                        self._connect_msg = None
                        self._snapshot.bluetooth_connected = True
                        self._snapshot.error = None
                else:
                    connect_paired_bluetooth_audio(address, name)

                    deadline = time.monotonic() + 3.4
                    while not self._stop_event.is_set() and time.monotonic() < deadline:
                        bt_ok = is_bluetooth_device_connected(address)
                        if bt_ok:
                            break
                        time.sleep(0.25)

                    if not bt_ok and not self._stop_event.is_set():
                        probe = None
                        try:
                            probe = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
                            probe.settimeout(2.5)
                            probe.connect((address, int(cached_ch)))
                            bt_ok = True
                        except OSError:
                            pass
                        finally:
                            if probe is not None:
                                try:
                                    probe.close()
                                except OSError:
                                    pass
                        if not self._stop_event.is_set():
                            time.sleep(0.4)
                            connect_paired_bluetooth_audio(address, name)
                        if not bt_ok:
                            wait_end = time.monotonic() + 1.5
                            while not self._stop_event.is_set() and time.monotonic() < wait_end:
                                bt_ok = is_bluetooth_device_connected(address)
                                if bt_ok:
                                    break
                                time.sleep(0.25)

                    if bt_ok:
                        with self._lock:
                            self._snapshot.bluetooth_connected = True
                            if not self._snapshot.rfcomm_connected:
                                self._connect_msg = "Bluetooth connected · Linking telemetry…"
                                self._connect_msg_until = time.monotonic() + 5.0
                                self._snapshot.error = self._connect_msg
                        self._emit()
                        self._wake_event.set()

                        rf_deadline = time.monotonic() + 3.2
                        while not self._stop_event.is_set() and time.monotonic() < rf_deadline:
                            if self._snapshot.rfcomm_connected:
                                with self._lock:
                                    self._connect_msg_until = 0.0
                                    self._connect_msg = None
                                    self._snapshot.error = None
                                break
                            time.sleep(0.15)
                    else:
                        msg = (
                            f"Could not connect to {name} — earbuds may still be locked to another device "
                            "or in a closed case. Disconnect there and press Connect again."
                        )
                        with self._lock:
                            self._snapshot.bluetooth_connected = False
                            self._connect_msg = msg
                            self._connect_msg_until = time.monotonic() + 8.0
                            self._snapshot.error = msg
                        self._add_event("warn", "Bluetooth connect did not get a response from earbuds")
        finally:
            with self._lock:
                self._snapshot.connecting = False
            self._emit()
            self._connect_lock.release()
        return self.get_snapshot()

    def _emit(self) -> None:
        snap = self.get_snapshot()
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(snap)
            except Exception:
                pass

    def _add_event(self, kind: str, message: str) -> None:
        with self._lock:
            self._snapshot.events.insert(
                0,
                {
                    "ts": time.time(),
                    "kind": kind,
                    "message": message,
                },
            )
            del self._snapshot.events[20:]

    def _load_cache(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except Exception:
            return
        with self._lock:
            for field_name in ("device_name", "address", "rfcomm_channel", "product_id", "eq_preset", "eq_label", "game_mode", "updated_at"):
                if raw.get(field_name) is not None:
                    setattr(self._snapshot, field_name, raw[field_name])
            if isinstance(raw.get("firmware"), dict):
                self._snapshot.firmware = dict(raw["firmware"])
            for part_name in ("left", "right", "case"):
                pdata = raw.get(part_name)
                if isinstance(pdata, dict):
                    part: ComponentState = getattr(self._snapshot, part_name)
                    part.level = pdata.get("level")
                    part.charging = False
                    part.in_case = pdata.get("in_case")
                    part.lid_open = pdata.get("lid_open")
                    part.state_code = pdata.get("state_code")
                    part.state_label = "Cached" if part.level is not None else "Unknown"
                    part.live = False
                    part.last_seen = pdata.get("last_seen")

    def _save_cache(self) -> None:
        snap = self.get_snapshot()
        payload = {
            "device_name": snap["device_name"],
            "address": snap["address"],
            "rfcomm_channel": snap["rfcomm_channel"],
            "product_id": snap["product_id"],
            "firmware": snap["firmware"],
            "eq_preset": snap["eq_preset"],
            "eq_label": snap["eq_label"],
            "game_mode": snap["game_mode"],
            "left": snap["left"],
            "right": snap["right"],
            "case": snap["case"],
            "updated_at": snap["updated_at"],
        }
        try:
            self.cache_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _next_seq(self) -> int:
        self._seq = (self._seq % 254) + 1
        return self._seq

    def _send_cmd(self, sock: socket.socket, cmd: int, payload: bytes = b"") -> None:
        pkt = build_opov1_frame(cmd, self._next_seq(), payload)
        sock.sendall(pkt)

    def _close_socket(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _mark_disconnected(self, bt_connected: bool, error: Optional[str] = None) -> None:
        changed = False
        with self._lock:
            if self._snapshot.connecting or (
                not bt_connected and self._connect_msg and time.monotonic() < self._connect_msg_until
            ):
                error = self._connect_msg or self._snapshot.error
            if (
                self._snapshot.rfcomm_connected
                or self._snapshot.bluetooth_connected != bt_connected
                or self._snapshot.error != error
            ):
                changed = True
            self._snapshot.rfcomm_connected = False
            self._snapshot.bluetooth_connected = bt_connected
            self._snapshot.error = error
            for part_name in ("left", "right", "case"):
                self._batt_charging[part_name] = False
                self._state_charging[part_name] = False
                part: ComponentState = getattr(self._snapshot, part_name)
                part.live = False
                part.charging = False
                part.state_label = "Disconnected" if part.level is None else "Cached"
        if changed:
            self._emit()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                pref_addr = self._snapshot.address
            target = find_target_device(preferred_address=pref_addr)
            if not target:
                self._mark_disconnected(False, "Pair and connect OPPO Enco Buds2 via Bluetooth.")
                self._wake_event.wait(timeout=1.5)
                self._wake_event.clear()
                continue

            with self._lock:
                self._snapshot.device_name = target["name"] or self._snapshot.device_name
                self._snapshot.address = target["address"]
                self._snapshot.bluetooth_connected = bool(target["connected"])

            if not target["connected"]:
                self._mark_disconnected(False, "Earbuds paired, waiting for Bluetooth connection.")
                self._wake_event.wait(timeout=1.5)
                self._wake_event.clear()
                continue

            channel = target.get("channel") or resolve_opov1_channel(target["address"], flush_cache=True)
            if not channel:
                self._mark_disconnected(True, "Connected via Bluetooth, OPOv1 RFCOMM service not ready.")
                self._wake_event.wait(timeout=2.0)
                self._wake_event.clear()
                continue

            with self._lock:
                self._snapshot.rfcomm_channel = channel

            try:
                self._session_loop(target["address"], channel)
            except Exception as exc:
                self._add_event("error", f"RFCOMM disconnected: {exc}")
                self._mark_disconnected(False, str(exc))
            self._close_socket()
            if not self._stop_event.is_set():
                self._wake_event.wait(timeout=1.5)
                self._wake_event.clear()

    def _session_loop(self, address: str, channel: int) -> None:
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        sock.settimeout(4.0)
        sock.connect((address, channel))
        sock.settimeout(0.25)

        with self._send_lock:
            self._sock = sock

        with self._lock:
            self._snapshot.rfcomm_connected = True
            self._snapshot.bluetooth_connected = True
            self._snapshot.error = None
            self._connect_msg_until = 0.0
            self._connect_msg = None
        self._add_event("connect", f"Connected to {address} on RFCOMM ch {channel}")
        self._emit()

        # Handshake (`0x0100` + `REGISTER`), subscribe (`0x0200` / `0x0201`),
        # and fetch initial metadata, battery (`0x0106`), state (`0x0109`), EQ (`0x010F`),
        # and Game Mode (`0x010D`).
        with self._send_lock:
            self._send_cmd(sock, 0x0100)
            sock.sendall(REGISTER_FRAME)
            self._send_cmd(sock, 0x0200)
            for eid in (1, 2, 3, 4, 5, 6):
                self._send_cmd(sock, 0x0201, bytes([eid]))
            for cmd in (0x0103, 0x0105, 0x0106, 0x0109, 0x010F):
                self._send_cmd(sock, cmd)
            self._send_cmd(sock, 0x010D, bytes([1, GAME_MODE_FEATURE_ID]))

        rx_buf = bytearray()
        last_poll = time.monotonic()
        delayed_poll_at: Optional[float] = None

        while not self._stop_event.is_set():
            try:
                chunk = sock.recv(2048)
                if not chunk:
                    raise ConnectionResetError("Earbuds closed RFCOMM stream")
                rx_buf.extend(chunk)
                frames = extract_opov1_frames(rx_buf)
                if frames:
                    persist_needed = False
                    emit_needed = False
                    follow_up_poll = False
                    for frame in frames:
                        changed, persist, need_batt_poll = self._handle_frame(frame)
                        if changed:
                            emit_needed = True
                        if persist:
                            persist_needed = True
                        if need_batt_poll:
                            follow_up_poll = True
                    if follow_up_poll:
                        with self._send_lock:
                            self._send_cmd(sock, 0x0106)
                        delayed_poll_at = time.monotonic() + 0.55
                    if persist_needed:
                        self._save_cache()
                    if emit_needed:
                        self._emit()
            except TimeoutError:
                pass
            except socket.timeout:
                pass

            now = time.monotonic()
            if delayed_poll_at is not None and now >= delayed_poll_at:
                delayed_poll_at = None
                with self._send_lock:
                    self._send_cmd(sock, 0x0106)
                    self._send_cmd(sock, 0x0109)
            if now - last_poll >= self.poll_interval:
                last_poll = now
                with self._send_lock:
                    self._send_cmd(sock, 0x0106)
                    self._send_cmd(sock, 0x0109)

    def _handle_frame(self, frame: dict) -> tuple[bool, bool, bool]:
        """Process one OPOv1 frame -> `(emit_sse, save_cache, trigger_battery_poll)`."""
        cmd = frame["cmd"]
        payload = frame["payload"]
        now = time.time()

        if cmd == 0x8200 and len(payload) >= 2 and payload[0] == 0:
            cnt = payload[1]
            eids = list(payload[2 : 2 + cnt])
            with self._send_lock:
                sock = self._sock
                if sock is not None:
                    for eid in eids:
                        if eid not in (1, 2, 3, 4, 5, 6):
                            self._send_cmd(sock, 0x0201, bytes([eid]))
            self._add_event("info", f"Subscribed to live events: {eids}")
            return True, False, False

        if cmd == 0x8103 and len(payload) >= 2:
            pid = payload[1:].hex().upper()
            with self._lock:
                changed = self._snapshot.product_id != pid
                self._snapshot.product_id = pid
                if pid in KNOWN_PRODUCT_IDS and not self._snapshot.device_name:
                    self._snapshot.device_name = KNOWN_PRODUCT_IDS[pid]
            if changed:
                self._add_event("info", f"Product ID: {pid}")
            return changed, changed, False

        if cmd == 0x8105 and len(payload) >= 3:
            fw = parse_firmware_versions(payload)
            if fw:
                with self._lock:
                    changed = self._snapshot.firmware != fw
                    self._snapshot.firmware = fw
                if changed:
                    self._add_event("info", f"Firmware read ({len(fw)} modules)")
                return changed, changed, False
            return False, False, False

        if cmd == 0x8106 and len(payload) >= 2:
            self._refresh_event.set()
            with self._lock:
                self._snapshot.raw_frames["battery_0x8106"] = payload.hex(" ")
            if payload[0] != 0:
                return False, False, False
            changed = self._apply_battery_pairs(parse_kv_pairs(payload[1:]), now, source="poll")
            return changed, changed, False

        if cmd == 0x8109 and len(payload) >= 2:
            self._refresh_event.set()
            with self._lock:
                self._snapshot.raw_frames["state_0x8109"] = payload.hex(" ")
            if payload[0] != 0:
                return False, False, False
            changed = self._apply_state_pairs(parse_kv_pairs(payload[1:]), now, source="poll")
            return changed, changed, False

        if cmd == 0x810F and len(payload) >= 2:
            with self._lock:
                self._snapshot.raw_frames["eq_0x810F"] = payload.hex(" ")
            if payload[0] != 0:
                self._eq_event.set()
                return False, False, False
            preset_id = payload[1]
            label = EQ_PRESETS.get(preset_id, f"Preset {preset_id}")
            with self._lock:
                changed = self._snapshot.eq_preset != preset_id or self._snapshot.eq_label != label
                self._snapshot.eq_preset = preset_id
                self._snapshot.eq_label = label
            if changed:
                self._add_event("eq", f"Audio Effect: {label} (id={preset_id})")
            self._eq_event.set()
            return changed, changed, False

        if cmd == 0x8406 and len(payload) >= 1:
            if payload[0] == 0:
                with self._send_lock:
                    sock = self._sock
                    if sock is not None:
                        self._send_cmd(sock, 0x010F)
            else:
                self._eq_event.set()
            return False, False, False

        if cmd == 0x810D and len(payload) >= 2:
            with self._lock:
                self._snapshot.raw_frames["feature_0x810D"] = payload.hex(" ")
            if payload[0] != 0:
                self._game_event.set()
                return False, False, False
            count = payload[1]
            data = payload[2:]
            changed = False
            game_changed = False
            game_val: Optional[bool] = None
            for idx in range(0, min(len(data) - 1, count * 2), 2):
                fid, val = data[idx], data[idx + 1]
                if fid == GAME_MODE_FEATURE_ID:
                    enabled = bool(val)
                    with self._lock:
                        if self._snapshot.game_mode != enabled:
                            self._snapshot.game_mode = enabled
                            changed = True
                            game_changed = True
                            game_val = enabled
            if game_changed and game_val is not None:
                self._add_event("game", f"Game Mode: {'ON' if game_val else 'OFF'}")
            self._game_event.set()
            return changed, changed, False

        if cmd == 0x8403 and len(payload) >= 1:
            if payload[0] == 0:
                with self._send_lock:
                    sock = self._sock
                    if sock is not None:
                        self._send_cmd(sock, 0x010D, bytes([1, GAME_MODE_FEATURE_ID]))
            else:
                self._game_event.set()
            return False, False, False

        if cmd == 0x0504:
            with self._send_lock:
                sock = self._sock
                if sock is not None:
                    self._send_cmd(sock, 0x010F)
            return False, False, False

        if cmd == 0x0204 and len(payload) >= 2:
            notif_type = payload[0]
            if notif_type in (0xF2, 0xF4):
                # Diagnostic/paired-device telemetry pushed after REGISTER; ignore quietly.
                return False, False, False
            with self._lock:
                self._snapshot.raw_frames[f"push_type_{notif_type}"] = payload.hex(" ")
            if notif_type == 0x05:
                enabled = bool(payload[1])
                with self._lock:
                    changed = self._snapshot.game_mode != enabled
                    self._snapshot.game_mode = enabled
                if changed:
                    self._add_event("game", f"Game Mode: {'ON' if enabled else 'OFF'}")
                return changed, changed, False
            pairs = parse_kv_pairs(payload[1:])
            if notif_type == 0x01:
                changed = self._apply_battery_pairs(pairs, now, source="push")
                return changed, changed, False
            if notif_type == 0x02:
                changed = self._apply_state_pairs(pairs, now, source="push")
                # Whenever placement/lid state pushes, immediately request battery
                # so case level and charging status update instantaneously.
                return changed, changed, True
            self._add_event("info", f"Push type 0x{notif_type:02X}: {payload.hex(' ')}")
            return True, False, False

        return False, False, False

    def _sync_part_label(self, part_name: str, part: ComponentState) -> None:
        charging = self._batt_charging[part_name] or self._state_charging[part_name]
        part.charging = charging
        if charging:
            if part_name in ("left", "right") and part.in_case:
                part.state_label = "In Case · Charging"
            else:
                part.state_label = "Charging"
            return

        if part.state_code is not None:
            decoded = decode_component_state(part_name, part.state_code, case_live=part.live)
            if part_name == "case" and not part.live and part.level is None:
                part.state_label = "Buds Out"
            else:
                part.state_label = decoded["label"]
        elif part.live:
            part.state_label = "Active"
        elif part.level is not None:
            part.state_label = "Cached"
        else:
            part.state_label = "Unknown"

    def _apply_battery_pairs(self, pairs: list[tuple[int, int]], now: float, source: str) -> bool:
        comp_map = {1: "left", 2: "right", 3: "case"}
        seen: set[str] = set()
        changed_bits: list[str] = []
        any_changed = False

        with self._lock:
            for comp_id, raw in pairs:
                part_name = comp_map.get(comp_id)
                if not part_name:
                    continue
                level, charging = decode_battery_byte(raw)
                part: ComponentState = getattr(self._snapshot, part_name)
                prev = (part.level, part.charging, part.live, part.state_label)

                if level is not None:
                    seen.add(part_name)
                    self._batt_charging[part_name] = charging
                    part.level = level
                    part.live = True
                    part.last_seen = now
                    self._sync_part_label(part_name, part)
                    if (part.level, part.charging, part.live) != (prev[0], prev[1], prev[2]):
                        changed_bits.append(f"{part_name[0].upper()}:{level}%{'⚡' if part.charging else ''}")
                        any_changed = True
                else:
                    self._batt_charging[part_name] = False
                    if part.live or part.charging:
                        any_changed = True
                    part.live = False
                    self._sync_part_label(part_name, part)

            if source == "poll" and "case" not in seen:
                case_part = self._snapshot.case
                self._batt_charging["case"] = False
                self._state_charging["case"] = False
                if case_part.live or case_part.charging:
                    any_changed = True
                    changed_bits.append("Case:offline")
                case_part.live = False
                self._sync_part_label("case", case_part)

            if any_changed or self._snapshot.updated_at is None:
                self._snapshot.updated_at = now

        if changed_bits:
            prefix = "Live push" if source == "push" else "Battery"
            self._add_event("battery", f"{prefix}: " + ", ".join(changed_bits))
        return any_changed

    def _apply_state_pairs(self, pairs: list[tuple[int, int]], now: float, source: str) -> bool:
        comp_map = {1: "left", 2: "right", 3: "case"}
        changed_bits: list[str] = []
        any_changed = False

        with self._lock:
            for comp_id, raw_state in pairs:
                part_name = comp_map.get(comp_id)
                if not part_name:
                    continue
                part: ComponentState = getattr(self._snapshot, part_name)
                decoded = decode_component_state(part_name, raw_state, case_live=part.live)
                prev_code = part.state_code
                prev_label = part.state_label

                self._state_charging[part_name] = decoded["state_charging"]
                part.state_code = raw_state
                part.in_case = decoded["in_case"]
                part.lid_open = decoded["lid_open"]

                # Earbuds report `0x04` when one bud is offline; case `0x04` means lid open,
                # so case `live` is governed strictly by battery presence in `_apply_battery_pairs`.
                if part_name in ("left", "right") and decoded["offline"]:
                    part.live = False
                    self._batt_charging[part_name] = False
                    self._state_charging[part_name] = False

                self._sync_part_label(part_name, part)

                if prev_code != part.state_code or prev_label != part.state_label:
                    any_changed = True
                    changed_bits.append(f"{part_name}={part.state_label}")

            if any_changed:
                self._snapshot.updated_at = now

        if changed_bits:
            self._add_event("state", f"State ({source}): " + ", ".join(changed_bits))
        return any_changed
