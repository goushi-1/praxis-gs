"""Read-only Windows UI Automation identity for writes spanning a callback.

ABI 7 exposes qualified refs and descriptive identifiers, but the Windows
walker's runtime IDs don't survive snapshot serialization. Match one element
under the bound HWND and walk the raw parents all the way back to that HWND.
Never expose the resulting IDs as selectors or use them as business keys.
"""
from contextlib import ExitStack
import ctypes as C
from uuid import UUID


_PTR = C.c_void_p
_INT = C.c_int32
_NOT_SUPPORTED = object()


class _Variant(C.Structure):
    # x64 VARIANT with VT_BSTR. The payload union also fits a BRECORD.
    _fields_ = [("vt", C.c_uint16), ("reserved", C.c_uint16 * 3),
                ("text", _PTR), ("pad", _PTR)]


def _require(ok):
    if not ok:
        raise ValueError("unavailable UI Automation identity")


def _function(lib, name, restype, *args):
    func = getattr(lib, name)
    func.argtypes, func.restype = args, restype
    return func


def _method(obj, slot, *signature):
    # IUnknown vtables from the Windows SDK UIAutomationClient.h.
    addr = C.cast(obj, C.POINTER(C.POINTER(_PTR)))[0][slot]
    return C.WINFUNCTYPE(_INT, _PTR, *signature)(addr)


def _release(obj):
    _method(obj, 2)(obj)


def _read(obj, slot, kind, args=()):
    value = kind()
    call = _method(obj, slot, *(type(arg) for arg in args), C.POINTER(kind))
    _require(call(obj, *args, C.byref(value)) >= 0)
    return value.value


def _runtime(ole, element):
    array = _read(element, 4, _PTR)  # IUIAutomationElement::GetRuntimeId
    _require(array)
    try:
        _require(_function(ole, "SafeArrayGetDim", _INT, _PTR)(array) == 1)
        _require(_function(ole, "SafeArrayGetElemsize", _INT, _PTR)(array) == 4)
        limits = []
        for name in ("SafeArrayGetLBound", "SafeArrayGetUBound"):
            bound = _INT()
            get = _function(ole, name, _INT, _PTR, C.c_uint, C.POINTER(_INT))
            _require(get(array, 1, C.byref(bound)) >= 0)
            limits.append(bound.value)
        lo, hi = limits
        _require(0 <= hi-lo < 128)
        get = _function(ole, "SafeArrayGetElement", _INT, _PTR, C.POINTER(_INT), C.POINTER(_INT))
        result = []
        for i in range(lo, hi+1):
            part = _INT()
            _require(get(array, C.byref(_INT(i)), C.byref(part)) >= 0)
            result.append(part.value)
        return tuple(result)
    finally:
        _function(ole, "SafeArrayDestroy", _INT, _PTR)(array)


def _boolean(ole, element, prop, *, client=None):
    """Read a VT_BOOL without substituting a provider default for missing evidence."""
    clear = _function(ole, "VariantClear", _INT, C.POINTER(_Variant))
    value = _Variant()
    read = _method(element, 11, _INT, _INT, C.POINTER(_Variant))  # GetCurrentPropertyValueEx
    try:
        _require(read(element, prop, 1, C.byref(value)) == 0)
        if prop == 30109 and client and value.vt == 13 and value.text:
            # Only UIA's own NotSupported sentinel allows a direct pattern probe.
            # An arbitrary IUnknown, empty VARIANT or failed read is not evidence.
            marker = _INT()
            check = _method(client, 53, _Variant, C.POINTER(_INT))  # CheckNotSupported
            _require(check(client, value, C.byref(marker)) == 0 and marker.value == 1)
            return _NOT_SUPPORTED
        _require(value.vt == 11)
        state = C.c_int16.from_buffer(value, _Variant.text.offset).value
        _require(state in (-1, 0))
        return state == -1
    finally:
        _require(clear(C.byref(value)) >= 0)


def _pattern(element, pattern):
    """Query without invoking the pattern. A provider error is never an absence."""
    handle = _PTR()
    current = _method(element, 16, _INT, C.POINTER(_PTR))  # GetCurrentPattern
    try:
        _require(current(element, pattern, C.byref(handle)) == 0)
        return bool(handle)
    finally:
        if handle:
            _release(handle)


def _list_patterns(client, ole, element, remaining):
    # WPF may return UIA's reserved sentinel for the availability *property*
    # on a realized item. Require both independent interface results regardless.
    remaining()
    flag = _boolean(ole, element, 30109, client=client)
    _require(flag is False or flag is _NOT_SUPPORTED)
    remaining()
    _require(not _pattern(element, 10020))  # VirtualizedItem
    remaining()
    _require(_boolean(ole, element, 30035))  # IsScrollItemPatternAvailable
    remaining()
    _require(_pattern(element, 10017))  # ScrollItem


def runtime_chain(hwnd, pid, automation_id, name, remaining, *, list_offscreen=None):
    """Only the unique UIA key from the current, complete window is eligible."""
    key = automation_id or name
    _require(type(key) is str and key and "\0" not in key and len(key) <= 4096)
    _require(C.sizeof(_PTR) == 8 and C.sizeof(_Variant) == 24)
    com = C.WinDLL("ole32", winmode=0x800)
    ole = C.WinDLL("oleaut32", winmode=0x800)
    with ExitStack() as cleanup:
        init = _function(com, "CoInitializeEx", _INT, _PTR, _INT)(None, 0)
        if init >= 0:
            cleanup.callback(_function(com, "CoUninitialize", None))
        else:
            _require(init == -2147417850)  # RPC_E_CHANGED_MODE, caller owns the apartment.
        create = _function(com, "CoCreateInstance", _INT, _PTR, _PTR, _INT, _PTR, C.POINTER(_PTR))
        cls = UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le
        iid = UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le
        client = _PTR()
        _require(create(cls, None, 1, iid, C.byref(client)) >= 0 and client)
        cleanup.callback(_release, client)

        def interface(obj, slot, *args):
            remaining()
            handle = _read(obj, slot, _PTR, args)
            _require(handle)
            cleanup.callback(_release, handle)
            return handle

        root = interface(client, 6, _PTR(hwnd))  # ElementFromHandle
        _require(_read(root, 20, _INT) == pid)
        anchor = _runtime(ole, root)
        walker = interface(client, 16)  # RawViewWalker
        free = _function(ole, "SysFreeString", None, _PTR)
        text = _function(ole, "SysAllocString", _PTR, C.c_wchar_p)(key)
        _require(text)
        cleanup.callback(free, text)
        condition = interface(client, 23, _INT(30011 if automation_id else 30005),
                              _Variant(vt=8, text=text))
        matches = interface(root, 6, _INT(4), _PTR(condition))  # FindAll(Descendants)
        _require(_read(matches, 3, _INT) == 1)
        element = interface(matches, 4, _INT(0))
        # Confirm the exact key and name even if the provider's search was fuzzy.
        for slot, expected in ((29, automation_id or ""), (23, name)):
            value = _read(element, slot, _PTR)
            if value:
                cleanup.callback(free, value)
            size = _function(ole, "SysStringLen", C.c_uint, _PTR)(value)
            _require(size <= 65536 and (C.wstring_at(value, size) if value else "") == expected)
        chain = []
        cursor = element
        for _ in range(65):
            remaining()
            _require(_read(cursor, 20, _INT) == pid and _read(cursor, 28, _INT)
                     and not _read(cursor, 35, _INT))
            if list_offscreen is not None:
                if not chain:
                    _require(_read(cursor, 21, _INT) == 50007)  # ListItem, never TreeItem
                    _list_patterns(client, ole, cursor, remaining)
                elif len(chain) == 1:
                    _require(_read(cursor, 21, _INT) == 50008)  # List
                remaining()
                _require(_boolean(ole, cursor, 30022) is (False if chain else list_offscreen))
            rid = _runtime(ole, cursor)
            _require(rid not in chain)
            chain.append(rid)
            if rid == anchor:
                _require(len(chain) > 1 and _runtime(ole, element) == chain[0])
                return tuple(reversed(chain))
            cursor = interface(walker, 3, _PTR(cursor))  # GetParentElement
        raise ValueError("unverified control ancestry")
