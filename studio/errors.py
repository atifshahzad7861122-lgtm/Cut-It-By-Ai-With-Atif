"""One place for error categories and retry classes.

The workflow records a small, stable error code next to every failed external action or state change.
The code is short and safe to show; the full exception text stays in the normal error fields.
"""
import re
import socket

CATEGORIES = (
    "VALIDATION_ERROR",
    "AUTH_ERROR",
    "PERMISSION_ERROR",
    "RATE_LIMITED",
    "NETWORK_ERROR",
    "TRANSIENT_PROVIDER_ERROR",
    "MEDIA_DECODE_ERROR",
    "QC_FAILED",
    "DUPLICATE_ARTIFACT",
    "APPROVAL_REQUIRED",
    "NON_RETRYABLE_ERROR",
)

RETRYABLE = frozenset(("RATE_LIMITED", "NETWORK_ERROR", "TRANSIENT_PROVIDER_ERROR"))


class WorkflowError(Exception):
    """An error with a known category."""

    def __init__(self, category: str, message: str = "", *, retryable: bool = None):
        if category not in CATEGORIES:
            category = "NON_RETRYABLE_ERROR"
        self.category = category
        self.retryable = is_retryable(category) if retryable is None else bool(retryable)
        super().__init__(message or category)


class ExternalActionBlocked(PermissionError):
    """A real external write was refused by test mode or by the fail-closed publish mode."""

    category = "PERMISSION_ERROR"
    retryable = False


def is_retryable(category: str) -> bool:
    return str(category or "") in RETRYABLE


def _status_of(exc) -> int:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return status
    text = str(exc or "")
    m = re.search(r"(?:failed|HTTP|status)\D{0,12}(\d{3})", text, re.I)
    if m:
        return int(m.group(1))
    code = str(getattr(exc, "code", "") or "")
    m = re.search(r"\b([45]\d\d)\b", code + " " + text)
    return int(m.group(1)) if m else 0


def is_timeout(exc) -> bool:
    """True for every timeout exception type, including library and custom subclasses."""
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    try:
        import httpx
        if isinstance(exc, httpx.TimeoutException):
            return True
    except Exception:  # noqa: BLE001 - http library may not be loaded
        pass
    return any("timeout" in cls.__name__.lower() for cls in type(exc).__mro__)


def is_ambiguous_external_error(exc) -> bool:
    """A timeout or broken response after sending: the remote side may have acted. Never auto-retry."""
    if is_timeout(exc) or type(exc).__name__ == "RemoteProtocolError":
        return True
    text = str(exc or "").lower()
    return "timeout" in text or "timed out" in text


def classify_exception(exc) -> str:
    """Map an exception to one of CATEGORIES. Never raises."""
    if isinstance(exc, WorkflowError):
        return exc.category
    if isinstance(exc, ExternalActionBlocked):
        return "PERMISSION_ERROR"
    if is_timeout(exc):
        return "NETWORK_ERROR"
    text = str(exc or "")
    low = text.lower()
    code = str(getattr(exc, "code", "") or "").lower()
    try:
        import httpx
        if isinstance(exc, httpx.NetworkError):
            return "NETWORK_ERROR"
    except Exception:  # noqa: BLE001 - http library may not be loaded
        if isinstance(exc, ConnectionError):
            return "NETWORK_ERROR"
    status = _status_of(exc)
    if status == 429 or "rate limit" in low or "ratelimited" in low or "rate_limited" in low:
        return "RATE_LIMITED"
    if status == 401 or "invalid_grant" in low or "unauthorized" in low or "token expired" in low:
        return "AUTH_ERROR"
    if status == 403 or isinstance(exc, PermissionError) or "permission" in low or "forbidden" in low \
            or "not allowed" in low:
        return "PERMISSION_ERROR"
    if 500 <= status <= 599 or "service unavailable" in low or "temporarily" in low or "timed out" in low:
        return "TRANSIENT_PROVIDER_ERROR"
    if "quota" in low or "daily limit" in low or "upload limit" in low:
        return "RATE_LIMITED"
    if any(w in low for w in ("connection", "network", "dns", "reset by peer", "broken pipe")):
        return "NETWORK_ERROR"
    if any(w in low for w in ("decode", "ffmpeg", "ffprobe", "no video", "no audio", "codec", "media")):
        return "MEDIA_DECODE_ERROR"
    if isinstance(exc, (ValueError, LookupError, KeyError)) or any(
            w in low for w in ("not found", "no longer exists", "isn't", "must ", "invalid", "bad ", "missing")):
        return "VALIDATION_ERROR"
    if code in ("access_token_invalid", "expired_token"):
        return "AUTH_ERROR"
    if code in ("rate_limit_exceeded", "spam_risk_too_many_posts", "quota_exceeded"):
        return "RATE_LIMITED"
    return "NON_RETRYABLE_ERROR"


def redact_secrets(text, limit: int = None) -> str:
    """Remove token-shaped values from text before it is logged, stored or shown.

    Covers bearer headers, key=value and JSON secrets, encrypted Fernet values, agent tokens (pk_...),
    Google (ya29...) and Meta (EAA...) access tokens, and agent-token headers. URLs are kept as they are.
    """
    out = str(text or "")
    out = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]+", r"\1[hidden]", out)
    out = re.sub(r"(?i)((?:access_token|refresh_token|id_token|client_secret|token|password|api_key|secret)"
                 r"[\"']?\s*[:=]\s*[\"']?)[^\s\"'&,}]+", r"\1[hidden]", out)
    out = re.sub(r"(?i)((?:^|[\s&?]))(token|secret|password|code|state)=([^&\s\"']+)", r"\1\2=[hidden]", out)
    out = re.sub(r"fernet:v1:[A-Za-z0-9]+:[A-Za-z0-9_=-]+", "[hidden]", out)
    out = re.sub(r"\bpk_[A-Za-z0-9_-]{12,}", "[hidden]", out)
    out = re.sub(r"\bya29\.[A-Za-z0-9._\-]+", "[hidden]", out)
    out = re.sub(r"\bEAA[A-Za-z0-9._\-]{10,}", "[hidden]", out)
    out = re.sub(r"(?i)(x-agent-token\s*[:=]\s*)[^\s,;\"']+", r"\1[hidden]", out)
    return out if limit is None else out[:limit]


def safe_message(exc, limit: int = 200) -> str:
    """A short error line for logs and events: no bearer tokens, webhook secrets or signed query values."""
    text = redact_secrets(exc)
    text = re.sub(r"https?://[^\s\"']+", "[url]", text)
    text = " ".join(text.split())
    return text[:limit]
