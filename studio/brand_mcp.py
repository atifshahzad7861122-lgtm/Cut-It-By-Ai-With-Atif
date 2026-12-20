"""Optional, off-by-default helpers that can ask two local MCP servers for extra brand ideas.

Nothing here runs unless the owner turns it on (PEAKCUT_BRANDING_MCP=1 or PEAKCUT_BRANDSYSTEM_MCP=1). The npm
packages are pinned to exact versions, run in an isolated working folder, get only a small allowlisted set of
fields, and have a short time limit. Their answer is an untrusted draft: a palette or an existing brand
foundation, never campaign rules, approvals or publishing settings. Any trouble (missing package, timeout,
broken answer, wrong shape) raises McpError so the caller can use PeakCut's own generator instead.

Branding MCP: @forgespace/branding-mcp@0.56.0 (MIT, archived by its owner, NOT maintained) generates palettes.
BrandSystem MCP: @brandsystem/mcp@0.18.1 (MIT, Node 22.13+) reads an existing brand guide into a .brand file.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config

PACKAGES = {
    "branding": {"name": "@forgespace/branding-mcp", "version": "0.56.0", "tool": "generate_brand_identity",
                 "env": "PEAKCUT_BRANDING_MCP"},
    "brandsystem": {"name": "@brandsystem/mcp", "version": "0.18.1", "tool": "brand_start",
                    "env": "PEAKCUT_BRANDSYSTEM_MCP"},
}
STYLES = ("minimal", "bold", "elegant", "playful", "corporate", "tech", "organic", "retro")
HARMONIES = ("complementary", "analogous", "triadic", "split-complementary", "tetradic", "monochromatic")
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


class McpError(RuntimeError):
    """The optional tool could not be used, or its answer was not the shape PeakCut needs."""


def enabled(which: str) -> bool:
    """Is this optional tool turned on for this computer? Off unless the owner says yes."""
    return str(config.env(PACKAGES[which]["env"], "0")).strip().lower() in ("1", "true", "yes", "on")


def spec(which: str) -> str:
    p = PACKAGES[which]
    return f"{p['name']}@{p['version']}"


def _safe_env() -> dict:
    """Only what Node needs to start. Keys, tokens and user settings are never passed through."""
    keep = ("PATH", "PATHEXT", "SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE",
            "APPDATA", "LOCALAPPDATA", "COMSPEC")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["BRANDSYSTEM_TELEMETRY"] = "0"
    env["NO_COLOR"] = "1"
    return env


def _default_runner(argv, cwd, env, payload, timeout):
    """Run one MCP server over stdio: send the requests, read the replies. No shell, no inherited secrets."""
    exe = argv[0]
    if os.name == "nt":
        found = shutil.which("npx.cmd") or shutil.which("npx")
        if not found:
            raise McpError("npx is not installed")
        argv = [found] + list(argv[1:])
    try:
        p = subprocess.run(argv, cwd=str(cwd), env=env, input=payload, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, shell=False)
    except subprocess.TimeoutExpired:
        raise McpError("The optional tool took too long and was stopped.") from None
    except OSError as e:
        raise McpError("The optional tool is not available: " + str(e)[:120]) from None
    if p.returncode != 0 and not p.stdout.strip():
        raise McpError("The optional tool stopped with an error.")
    return p.stdout


def run_stdio(which: str, args: dict, *, cwd=None, timeout=20, runner=None):
    """Call one tool over the MCP stdio protocol and return its text answer. The version is always pinned."""
    p = PACKAGES[which]
    argv = ["npx", "-y", spec(which)]
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "PeakCut", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": p["tool"], "arguments": args}},
    ]
    payload = "".join(json.dumps(x) + "\n" for x in requests)
    run = runner or _default_runner
    try:
        out = run(argv, cwd, _safe_env(), payload, timeout)
    except McpError:
        raise
    except Exception as e:  # noqa: BLE001 - any failure means fall back to PeakCut's own generator
        if type(e).__name__ == "TimeoutExpired":
            raise McpError("The optional tool took too long and was stopped.") from None
        raise McpError("The optional tool could not be reached: " + str(e)[:120]) from None
    if not isinstance(out, str) or not out.strip():
        raise McpError("The optional tool gave no answer.")
    reply = None
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("id") == 2:
            reply = item
            break
    if reply is None:
        raise McpError("The optional tool gave an answer PeakCut does not understand.")
    if reply.get("error"):
        raise McpError("The optional tool refused the request.")
    result = reply.get("result")
    if not isinstance(result, dict) or result.get("isError"):
        raise McpError("The optional tool could not make the brand suggestion.")
    texts = [x.get("text") for x in (result.get("content") or []) if isinstance(x, dict) and x.get("type") == "text"]
    text = "\n".join(str(t) for t in texts if t)
    if not text.strip():
        raise McpError("The optional tool returned an empty answer.")
    return text


def _hex(value):
    text = str(value or "").strip().upper()
    if not text.startswith("#"):
        text = "#" + text
    return text if _HEX.fullmatch(text) else ""


def _color(item) -> str:
    if isinstance(item, str):
        return _hex(item)
    if isinstance(item, dict):
        return _hex(item.get("hex") or item.get("value") or "")
    return ""


def _palette(colors) -> dict:
    """Pick only two safe hex colours out of whatever the tool sent. Everything else is thrown away."""
    if not isinstance(colors, dict):
        raise McpError("The optional tool did not return a colour palette.")
    primary = _color(colors.get("primary"))
    accent = _color(colors.get("accent") or colors.get("secondary"))
    if not primary and not accent:
        raise McpError("The optional tool's colours were not hex colours.")
    return {"primary": primary or accent, "accent": accent or primary}


def _parse_json(text: str) -> dict:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        raise McpError("The optional tool's answer was not valid JSON.") from None
    if not isinstance(data, dict):
        raise McpError("The optional tool's answer had the wrong shape.")
    return data


def branding_palette(*, brand_name: str, industry: str = "content creation", style: str = "bold",
                     base_color: str = "", harmony: str = "complementary", timeout: int = 20, runner=None) -> dict:
    """Ask Branding MCP 0.56.0 for a palette. Only these allowlisted inputs leave PeakCut; no campaign or account data."""
    style = style if style in STYLES else "bold"
    harmony = harmony if harmony in HARMONIES else "complementary"
    args = {"brandName": str(brand_name or "Owner Brand")[:100], "industry": str(industry or "content creation")[:100],
            "style": style, "harmony": harmony}
    color = _hex(base_color)
    if color:
        args["baseColor"] = color
    text = run_stdio("branding", args, timeout=timeout, runner=runner)
    data = _parse_json(text)
    palette = _palette(data.get("colors"))
    return {"provider": "branding_mcp", "package": spec("branding"), "tool": "generate_brand_identity",
            "palette": palette, "style": style}


def brandsystem_profile(*, client_name: str, guide_path, timeout: int = 30, runner=None) -> dict:
    """Read a user-provided local brand guide with BrandSystem MCP 0.18.1 in an empty working folder.

    Only the guide file and a brand name are given to the tool. Campaign keys, account ids, tokens and logs are
    never sent. The result is an existing brand foundation (colours and fonts), not a rule set.
    """
    src = Path(str(guide_path or ""))
    if not src.is_file():
        raise McpError("The brand guide file was not found.")
    work = Path(tempfile.mkdtemp(prefix="peakcut-brand-"))
    try:
        copied = work / ("brand-guide" + (src.suffix.lower() if re.fullmatch(r"\.[a-z0-9]{1,6}", src.suffix.lower()) else ".pdf"))
        shutil.copyfile(src, copied)
        args = {"client_name": str(client_name or "Owner Brand")[:100], "guideline_pdf": "./" + copied.name,
                "mode": "auto"}
        text = run_stdio("brandsystem", args, cwd=work, timeout=timeout, runner=runner)
        data = None
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            data = None
        if not isinstance(data, dict):
            runtime = work / ".brand" / "brand-runtime.json"
            if runtime.is_file():
                try:
                    data = json.loads(runtime.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = None
        if not isinstance(data, dict):
            raise McpError("The optional tool's brand answer had the wrong shape.")
        identity = data.get("identity") if isinstance(data.get("identity"), dict) else data
        colors = identity.get("colors") if isinstance(identity, dict) else None
        if not isinstance(colors, dict):
            runtime = work / ".brand" / "brand-runtime.json"
            if runtime.is_file():
                try:
                    data = json.loads(runtime.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = None
                if isinstance(data, dict):
                    identity = data.get("identity") if isinstance(data.get("identity"), dict) else data
                    colors = identity.get("colors") if isinstance(identity, dict) else None
        palette = _palette(colors)
        fonts = {}
        typo = identity.get("typography") if isinstance(identity.get("typography"), dict) else {}
        for key in ("Heading", "Body"):
            if isinstance(typo.get(key), str) and typo[key].strip():
                fonts[key.lower()] = typo[key].strip()[:80]
        return {"provider": "brandsystem_mcp", "package": spec("brandsystem"), "tool": "brand_start",
                "palette": palette, "fonts": fonts}
    finally:
        shutil.rmtree(work, ignore_errors=True)
