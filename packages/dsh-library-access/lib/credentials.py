"""dsh-library-access: library accounts in the Windows Credential Manager.

Run it in a terminal to store, list, or remove an account:

    python credentials.py set <institution> [--route <route>]
    python credentials.py status [<institution>]
    python credentials.py delete <institution> [--route <route>]

The password is read without echo and goes straight into the Credential
Manager, encrypted with DPAPI for the current Windows user; it is visible and
removable under Control Panel > Credential Manager > Windows Credentials. It
never travels through tool arguments, tool results, or logs: agent.py reads it
only to type it into an allowed login page.

An account stored for a route wins over the institution-wide account.
"""

from __future__ import annotations

import argparse
import ctypes
import getpass
import sys
from dataclasses import dataclass, field
from pathlib import Path

from profiles import ProfileError, load_institutions, store_dir

TARGET_PREFIX = "dsh-library-access/"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168


class CredentialStoreError(RuntimeError):
    """The Credential Manager refused an operation."""


@dataclass(frozen=True)
class Account:
    institution: str
    route: str | None
    username: str
    password: str = field(repr=False)


@dataclass(frozen=True)
class StoredAccount:
    """An account without its password, safe to show."""

    institution: str
    route: str | None
    username: str


def supported() -> bool:
    return sys.platform == "win32"


def target(institution: str, route: str | None = None) -> str:
    return f"{TARGET_PREFIX}{institution}" + (f"/{route}" if route else "")


def store(institution: str, route: str | None, username: str, password: str) -> None:
    blob = password.encode("utf-16-le")
    buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    credential = _CREDENTIAL()
    credential.Type = CRED_TYPE_GENERIC
    credential.TargetName = target(institution, route)
    credential.Comment = "dsh-library-access library account"
    credential.CredentialBlobSize = len(blob)
    credential.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
    credential.Persist = CRED_PERSIST_LOCAL_MACHINE
    credential.UserName = username
    if not _advapi().CredWriteW(ctypes.byref(credential), 0):
        raise CredentialStoreError(f"CredWriteW failed: {ctypes.WinError(ctypes.get_last_error())}")


def read(institution: str, route: str | None = None) -> Account | None:
    """The account stored for exactly this institution and route."""
    pointer = ctypes.POINTER(_CREDENTIAL)()
    api = _advapi()
    if not api.CredReadW(target(institution, route), CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        code = ctypes.get_last_error()
        if code == ERROR_NOT_FOUND:
            return None
        raise CredentialStoreError(f"CredReadW failed: {ctypes.WinError(code)}")
    try:
        entry = pointer.contents
        blob = ctypes.string_at(entry.CredentialBlob, entry.CredentialBlobSize)
        return Account(institution, route, entry.UserName or "", blob.decode("utf-16-le"))
    finally:
        api.CredFree(pointer)


def lookup(institution: str, route: str) -> Account | None:
    """The route's own account, else the institution-wide one."""
    return read(institution, route) or read(institution)


def delete(institution: str, route: str | None = None) -> bool:
    if _advapi().CredDeleteW(target(institution, route), CRED_TYPE_GENERIC, 0):
        return True
    code = ctypes.get_last_error()
    if code == ERROR_NOT_FOUND:
        return False
    raise CredentialStoreError(f"CredDeleteW failed: {ctypes.WinError(code)}")


def list_accounts(prefix: str = TARGET_PREFIX) -> list[StoredAccount]:
    count = ctypes.c_uint32()
    pointers = ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))()
    api = _advapi()
    if not api.CredEnumerateW(f"{prefix}*", 0, ctypes.byref(count), ctypes.byref(pointers)):
        code = ctypes.get_last_error()
        if code == ERROR_NOT_FOUND:
            return []
        raise CredentialStoreError(f"CredEnumerateW failed: {ctypes.WinError(code)}")
    try:
        accounts = []
        for index in range(count.value):
            entry = pointers[index].contents
            institution, _, route = entry.TargetName[len(prefix):].partition("/")
            accounts.append(StoredAccount(institution, route or None, entry.UserName or ""))
        return sorted(accounts, key=lambda account: (account.institution, account.route or ""))
    finally:
        api.CredFree(pointers)


# --------------------------------------------------------------------------- #
# Auto-login cooldown: a rejected password is not retried by itself for a while
# --------------------------------------------------------------------------- #


def cooldown_marker(institution: str, route: str) -> Path:
    return store_dir() / "autologin" / f"{institution}-{route}.rejected"


def clear_cooldowns(institution: str) -> None:
    folder = store_dir() / "autologin"
    for marker in folder.glob(f"{institution}-*.rejected") if folder.is_dir() else []:
        marker.unlink()


# --------------------------------------------------------------------------- #
# Windows API
# --------------------------------------------------------------------------- #


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", ctypes.c_uint32),
        ("AttributeCount", ctypes.c_uint32),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


_API = None


def _advapi():
    global _API
    if not supported():
        raise CredentialStoreError("the Windows Credential Manager is only available on Windows")
    if _API is None:
        api = ctypes.WinDLL("advapi32", use_last_error=True)
        api.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), ctypes.c_uint32]
        api.CredWriteW.restype = ctypes.c_int
        api.CredReadW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
        api.CredReadW.restype = ctypes.c_int
        api.CredDeleteW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
        api.CredDeleteW.restype = ctypes.c_int
        api.CredEnumerateW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))),
        ]
        api.CredEnumerateW.restype = ctypes.c_int
        api.CredFree.argtypes = [ctypes.c_void_p]
        api.CredFree.restype = None
        _API = api
    return _API


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="credentials.py", description="管理 dsh-library-access 的图书馆账号（Windows 凭据管理器）")
    commands = parser.add_subparsers(dest="command", required=True)
    set_parser = commands.add_parser("set", help="录入或更新账号密码（密码输入时不显示）")
    set_parser.add_argument("institution")
    set_parser.add_argument("--route", help="只给某条路线用的账号；省略则全机构通用")
    status_parser = commands.add_parser("status", help="列出已保存的账号（不显示密码）")
    status_parser.add_argument("institution", nargs="?")
    delete_parser = commands.add_parser("delete", help="删除已保存的账号")
    delete_parser.add_argument("institution")
    delete_parser.add_argument("--route")
    args = parser.parse_args(argv)

    if not supported():
        print("只支持 Windows：账号保存在 Windows 凭据管理器中。", file=sys.stderr)
        return 2
    if args.command == "set":
        return _set(args.institution, args.route)
    if args.command == "status":
        accounts = [account for account in list_accounts() if args.institution in (None, account.institution)]
        if not accounts:
            print("没有保存的账号。")
        for account in accounts:
            print(f"{target(account.institution, account.route)}\t账号 {account.username}")
        return 0
    removed = delete(args.institution, args.route)
    print(f"已删除 {target(args.institution, args.route)}" if removed else f"没有 {target(args.institution, args.route)}")
    return 0


def _set(institution: str, route: str | None) -> int:
    institutions = load_institutions()[0]
    if institution not in institutions:
        print(f"未知机构 {institution!r}；已配置：{', '.join(sorted(institutions))}", file=sys.stderr)
        return 2
    if route is not None:
        try:
            institutions[institution].route(route)
        except ProfileError as error:
            print(str(error), file=sys.stderr)
            return 2
    username = input("账号: ").strip()
    if not username:
        print("账号不能为空。", file=sys.stderr)
        return 2
    password = getpass.getpass("密码（输入时不显示）: ")
    if not password:
        print("密码不能为空。", file=sys.stderr)
        return 2
    store(institution, route, username, password)
    clear_cooldowns(institution)
    print(f"已保存到 Windows 凭据管理器：{target(institution, route)}（账号 {username}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
