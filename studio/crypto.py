"""The key that locks PeakCut's saved sign-ins (OAuth tokens and the server's app secrets).

What is stored where:

- Windows: a random key, locked with Windows DPAPI for the person running PeakCut, in
  %LOCALAPPDATA%\\CutItByAiWithAtif\\keys\\token.key.dpapi. Only that Windows account on that computer can open it,
  and it is never kept beside the account files.
- Linux/Docker: the key is given from outside, in PEAKCUT_TOKEN_KEY (base64) or in the file named by
  PEAKCUT_TOKEN_KEY_FILE. PeakCut never makes one there: a key made on a throwaway machine would silently lock
  people out of their accounts.

A value that was encrypted is written as `fernet:v1:<key id>:<text>`. The key id lets PeakCut say "this was
encrypted with a different key" instead of showing an unreadable string, and there is never a plain-text fallback:
if the key is missing or wrong, the app says so and does not use the value.
"""
import base64
import hashlib
import os
import secrets
import sys
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from . import config

PREFIX = "fernet:v1:"
_lock = threading.RLock()
_cached: dict = {}          # the key that is configured right now, and what it was read from


class TokenError(ValueError):
    """Something is wrong with the saved signs-in. The message never holds a token, a key or a file with one."""


class TokenKeyMissing(TokenError):
    pass


class TokenKeyMismatch(TokenError):
    pass


class TokenCryptoError(TokenError):
    pass


# ------------------------------------------------------------------ the key
def key_dir() -> Path:
    """Where the Windows key lives. PEAKCUT_KEY_DIR moves it (for a backup, or for tests)."""
    if config.env("PEAKCUT_KEY_DIR"):
        return Path(config.env("PEAKCUT_KEY_DIR"))
    base = config.env("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "CutItByAiWithAtif" / "keys"


def _key_file() -> Path:
    return key_dir() / "token.key.dpapi"


def _from_text(text: str) -> bytes:
    """The key from a base64 string (as written in PEAKCUT_TOKEN_KEY, or in the file it names)."""
    raw = (text or "").strip().strip('"').strip("'")
    if not raw:
        raise TokenKeyMissing("No token key was given.")
    try:
        key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except (ValueError, TypeError):
        raise TokenKeyMissing("The token key is not valid base64.") from None
    if len(key) != 32:
        raise TokenKeyMissing("The token key must be 32 bytes (44 characters in base64).")
    return key


def _env_key() -> bytes:
    return _from_text(config.env("PEAKCUT_TOKEN_KEY"))


def _file_key() -> bytes:
    path = config.env("PEAKCUT_TOKEN_KEY_FILE")
    if not path:
        raise TokenKeyMissing("No token key file was given.")
    try:
        return _from_text(Path(path).read_text(encoding="utf-8", errors="ignore"))
    except OSError:
        raise TokenKeyMissing(f"The token key file ({Path(path).name}) can't be read.") from None


def _dpapi_available() -> bool:
    return sys.platform == "win32"


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows DPAPI, for the person running PeakCut on this computer. No prompt, no window."""
    if not _dpapi_available():
        raise TokenCryptoError("The Windows key store is only available on Windows.")
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = BLOB()
    if protect:
        crypt32.CryptProtectData.restype = ctypes.c_int
        ok = crypt32.CryptProtectData(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out))
    else:
        crypt32.CryptUnprotectData.restype = ctypes.c_int
        ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out))
    if not ok:
        raise TokenCryptoError("Windows could not unlock the token key for this account.")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _read_dpapi_key() -> bytes:
    f = _key_file()
    try:
        blob = f.read_bytes()
    except OSError:
        raise TokenKeyMissing(
            "The token key is missing. Restore the key file from a backup, or reconnect your accounts.") from None
    key = _dpapi(blob, protect=False)
    if len(key) != 32:
        raise TokenCryptoError("The saved token key is not the right size.")
    return key


def _write_dpapi_key(key: bytes) -> None:
    d = key_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass
    blob = _dpapi(key, protect=True)
    tmp = d / f"token.key.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    tmp.write_bytes(blob)
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(_key_file())


def _has_encrypted_values() -> bool:
    """Is there already something encrypted that this key must open? Checked before a new key is ever made."""
    from . import accounts
    return accounts.encrypted_values_exist()


def _signature() -> str:
    """What the key would be read from right now. If this changes, the cached key is dropped: a key that is no
    longer configured must never keep unlocking data."""
    if config.env("PEAKCUT_TOKEN_KEY"):
        return "env:" + config.env("PEAKCUT_TOKEN_KEY")
    if config.env("PEAKCUT_TOKEN_KEY_FILE"):
        return "file:" + str(config.env("PEAKCUT_TOKEN_KEY_FILE"))
    try:
        st = _key_file().stat()
        return f"dpapi:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return "dpapi:none"


def key_info(create: bool = False) -> dict:
    """{key, kid, source}. Raises TokenKeyMissing when there is no key and none may be made."""
    sig = _signature()
    with _lock:
        got = _cached.get("current")
        if got and got[0] == sig:
            return got[1]
    if config.env("PEAKCUT_TOKEN_KEY"):
        key, src = _env_key(), "env"
    elif config.env("PEAKCUT_TOKEN_KEY_FILE"):
        key, src = _file_key(), "file"
    else:
        try:
            key, src = _read_dpapi_key(), "dpapi"
        except TokenKeyMissing:
            if create and _dpapi_available() and not _has_encrypted_values():
                key, src = secrets.token_bytes(32), "dpapi"
                _write_dpapi_key(key)
            else:
                raise
    info = {"key": key, "kid": key_id(key), "source": src}
    with _lock:
        _cached.clear()
        _cached["current"] = (_signature(), info)
    return info


def key_id(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:12]


def _fernet(key: bytes) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_text(value: str) -> str:
    """A token or secret, ready to be written to a file. Always encrypted: there is no plain-text mode."""
    info = key_info(create=True)
    return f"{PREFIX}{info['kid']}:{_fernet(info['key']).encrypt(str(value).encode()).decode()}"


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def decrypt_text(value: str) -> str:
    """The token or secret inside an encrypted value. Never falls back to plain text."""
    if not is_encrypted(value):
        raise TokenCryptoError("That value is not encrypted.")
    rest = value[len(PREFIX):]
    kid, _, body = rest.partition(":")
    if not body:
        raise TokenCryptoError("That encrypted value is damaged.")
    info = key_info(create=False)          # raises TokenKeyMissing: never makes a new key to "fix" old data
    if info["kid"] != kid:
        raise TokenKeyMismatch(
            "These sign-ins were locked with a different key. Restore the old key, or reconnect your accounts.")
    try:
        return _fernet(info["key"]).decrypt(body.encode()).decode()
    except InvalidToken:
        raise TokenCryptoError("That sign-in could not be unlocked. Reconnect the account.") from None


def backup_bytes(data: bytes) -> bytes:
    """A recovery copy, encrypted with the same key: never a readable copy of tokens."""
    info = key_info(create=True)
    return _fernet(info["key"]).encrypt(data)


def restore_backup(blob: bytes) -> bytes:
    info = key_info(create=False)
    try:
        return _fernet(info["key"]).decrypt(blob)
    except InvalidToken:
        raise TokenCryptoError("That backup was locked with a different key.") from None