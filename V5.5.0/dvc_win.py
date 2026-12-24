"""Zero-dependency Windows Core Audio endpoint volume (DVC) via ctypes COM."""

import ctypes
import ctypes.wintypes
import re
import sys

_IS_WIN = sys.platform == "win32"

_USB_PORT_PREFIX_RE = re.compile(r"(?:(?<=^)|(?<=\())\s*\d+-\s*")
_API_SUFFIX_RE = re.compile(
    r"\s+\[(?:Windows WASAPI|WASAPI|MME|Windows DirectSound|DirectSound|Windows WDM-KS|WDM-KS)[^\]]*\]$",
    re.IGNORECASE,
)


def _norm(name):
    if not name:
        return ""
    s = _API_SUFFIX_RE.sub("", str(name).strip())
    s = _USB_PORT_PREFIX_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip().lower()


if _IS_WIN:
    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_ulong),
            ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, s):
            import uuid
            u = uuid.UUID(s)
            d4 = (ctypes.c_ubyte * 8)(*u.bytes[8:])
            return cls(u.time_low, u.time_mid, u.time_hi_version, d4)

    class _PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_ulong)]

    class _PROPVARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", ctypes.c_ushort),
            ("wReserved1", ctypes.c_ushort),
            ("wReserved2", ctypes.c_ushort),
            ("wReserved3", ctypes.c_ushort),
            ("pwszVal", ctypes.c_wchar_p),
            ("pad", ctypes.c_ulonglong),
        ]

    _CLSID_MMDeviceEnumerator = _GUID.from_str("BCDE0395-E52F-467C-8E3D-C4579291692E")
    _IID_IMMDeviceEnumerator = _GUID.from_str("A95664D2-9614-4F35-A746-DE8DB63617E6")
    _IID_IAudioEndpointVolume = _GUID.from_str("5CDF2C82-841E-4546-9722-0CF74078229A")
    _PKEY_Device_FriendlyName = _PROPERTYKEY(
        _GUID.from_str("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14
    )

    _CLSCTX_ALL = 23
    _eRender = 0
    _eConsole = 0
    _DEVICE_STATE_ACTIVE = 1
    _STGM_READ = 0
    _COINIT_MULTITHREADED = 0x0
    _VT_LPWSTR = 31

    _ole32 = ctypes.windll.ole32
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID), ctypes.c_void_p, ctypes.c_ulong,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = ctypes.c_long
    _ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    _ole32.PropVariantClear.argtypes = [ctypes.POINTER(_PROPVARIANT)]

    def _vtbl_fn(ptr, index, restype, *argtypes):
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        fn_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return fn_type(vtbl[index])

    def _release(ptr):
        if ptr:
            try:
                _vtbl_fn(ptr, 2, ctypes.c_ulong)(ptr)
            except Exception:
                pass


class EndpointVolumeController:
    """Controls Windows hardware endpoint volume via IAudioEndpointVolume (DVC)."""

    def __init__(self):
        self._ep = None
        self._bound_name = ""
        self._com_inited = False
        self._available = False

    def _ensure_com(self):
        if not _IS_WIN:
            return False
        if not self._com_inited:
            try:
                hr = _ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
                # S_OK (0), S_FALSE (1), or RPC_E_CHANGED_MODE (-2147417850) are usable
                if hr in (0, 1, -2147417850):
                    self._com_inited = True
            except Exception:
                return False
        return self._com_inited

    def _read_friendly_name(self, mm_device):
        store = ctypes.c_void_p()
        try:
            hr = _vtbl_fn(mm_device, 4, ctypes.c_long, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p))(
                mm_device, _STGM_READ, ctypes.byref(store)
            )
            if hr != 0 or not store.value:
                return ""
            pv = _PROPVARIANT()
            hr = _vtbl_fn(store.value, 5, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))(
                store.value, ctypes.byref(_PKEY_Device_FriendlyName), ctypes.byref(pv)
            )
            if hr == 0 and pv.vt == _VT_LPWSTR and pv.pwszVal:
                name = str(pv.pwszVal)
                _ole32.PropVariantClear(ctypes.byref(pv))
                return name
            _ole32.PropVariantClear(ctypes.byref(pv))
        except Exception:
            pass
        finally:
            _release(store.value)
        return ""

    def _activate_ep(self, mm_device):
        ep = ctypes.c_void_p()
        hr = _vtbl_fn(
            mm_device, 3, ctypes.c_long,
            ctypes.POINTER(_GUID), ctypes.c_ulong, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        )(mm_device, ctypes.byref(_IID_IAudioEndpointVolume), _CLSCTX_ALL, None, ctypes.byref(ep))
        if hr == 0 and ep.value:
            return ep.value
        return None

    def bind(self, device_label="System default"):
        """Bind to the active Windows render endpoint matching device_label."""
        self.close()
        if not self._ensure_com():
            return False

        enum_ptr = ctypes.c_void_p()
        coll_ptr = ctypes.c_void_p()
        target_dev = None
        try:
            hr = _ole32.CoCreateInstance(
                ctypes.byref(_CLSID_MMDeviceEnumerator), None, _CLSCTX_ALL,
                ctypes.byref(_IID_IMMDeviceEnumerator), ctypes.byref(enum_ptr),
            )
            if hr != 0 or not enum_ptr.value:
                return False

            norm_target = _norm(device_label)
            want_default = (not norm_target) or (norm_target == "system default")

            if want_default:
                dev_ptr = ctypes.c_void_p()
                hr = _vtbl_fn(
                    enum_ptr.value, 4, ctypes.c_long,
                    ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
                )(enum_ptr.value, _eRender, _eConsole, ctypes.byref(dev_ptr))
                if hr == 0 and dev_ptr.value:
                    target_dev = dev_ptr.value
                    self._bound_name = self._read_friendly_name(target_dev) or "System default"
            else:
                hr = _vtbl_fn(
                    enum_ptr.value, 3, ctypes.c_long,
                    ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p),
                )(enum_ptr.value, _eRender, _DEVICE_STATE_ACTIVE, ctypes.byref(coll_ptr))
                if hr == 0 and coll_ptr.value:
                    count = ctypes.c_uint(0)
                    _vtbl_fn(coll_ptr.value, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_uint))(
                        coll_ptr.value, ctypes.byref(count)
                    )
                    best_dev = None
                    best_name = ""
                    for i in range(int(count.value)):
                        item = ctypes.c_void_p()
                        hr = _vtbl_fn(coll_ptr.value, 4, ctypes.c_long, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(
                            coll_ptr.value, i, ctypes.byref(item)
                        )
                        if hr != 0 or not item.value:
                            continue
                        fname = self._read_friendly_name(item.value)
                        nfn = _norm(fname)
                        if nfn == norm_target or (norm_target and (norm_target in nfn or nfn in norm_target)):
                            best_dev = item.value
                            best_name = fname
                            break
                        _release(item.value)
                    if best_dev is not None:
                        target_dev = best_dev
                        self._bound_name = best_name

            if target_dev is None:
                return False
            ep = self._activate_ep(target_dev)
            if ep is None:
                return False
            self._ep = ep
            self._available = True
            return True
        except Exception:
            self._available = False
            return False
        finally:
            _release(target_dev)
            _release(coll_ptr.value)
            _release(enum_ptr.value)

    @property
    def available(self):
        return bool(self._available and self._ep)

    @property
    def bound_name(self):
        return self._bound_name

    def get_scalar(self):
        if not self.available:
            return None
        try:
            val = ctypes.c_float(1.0)
            hr = _vtbl_fn(self._ep, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_float))(
                self._ep, ctypes.byref(val)
            )
            if hr == 0:
                return max(0.0, min(1.0, float(val.value)))
        except Exception:
            pass
        return None

    def set_scalar(self, scalar):
        if not self.available:
            return False
        try:
            v = ctypes.c_float(max(0.0, min(1.0, float(scalar))))
            hr = _vtbl_fn(self._ep, 7, ctypes.c_long, ctypes.c_float, ctypes.c_void_p)(
                self._ep, v, None
            )
            return hr == 0
        except Exception:
            return False

    def set_mute(self, muted):
        if not self.available:
            return False
        try:
            hr = _vtbl_fn(self._ep, 14, ctypes.c_long, ctypes.c_int, ctypes.c_void_p)(
                self._ep, 1 if muted else 0, None
            )
            return hr == 0
        except Exception:
            return False

    def get_mute(self):
        if not self.available:
            return None
        try:
            val = ctypes.c_int(0)
            hr = _vtbl_fn(self._ep, 15, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(
                self._ep, ctypes.byref(val)
            )
            if hr == 0:
                return bool(val.value)
        except Exception:
            pass
        return None

    def close(self):
        _release(self._ep)
        self._ep = None
        self._available = False
        self._bound_name = ""