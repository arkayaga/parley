"""Problem reports and the local error log.

Errors are kept in a small log file in the user's data folder. "Report a
problem" sends the app version, system, speech-engine version and recent
error messages as a GitHub issue; it never includes the teacher's script.
Reports are public, so paths and user names are removed first. Without a
report key (builds from source, pull requests) the app opens a pre-filled
GitHub form in the browser instead.
"""
from __future__ import annotations

import base64
import json
import logging
import logging.handlers
import os
import platform
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from .paths import data_dir
from .version import GITHUB_REPO, VERSION

MAX_PER_DAY = 3
LOG_NAME = "parley.log"
log = logging.getLogger("parley")


def setup_logging() -> None:
    if log.handlers:
        return
    handler = logging.handlers.RotatingFileHandler(data_dir() / LOG_NAME, maxBytes=200_000, backupCount=1,
                                                   encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)


def scrub(text: str) -> str:
    """Remove things that could identify the person: home folders, user names, e-mail addresses."""
    home = os.path.expanduser("~")
    if home and home != "~":
        text = text.replace(home, "~")
    text = re.sub(r"(?i)([A-Z]:\\Users\\|/Users/|/home/)[^\\/\s'\"]+", r"\1<user>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<email>", text)
    return text


def recent_errors(limit: int = 15) -> list[str]:
    path = data_dir() / LOG_NAME
    try:
        lines = path.read_text("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [scrub(l) for l in lines if " ERROR " in l or " WARNING " in l][-limit:]


def diagnostics() -> dict:
    from . import engine_update

    if sys.platform == "win32":
        system = f"Windows {platform.release()} ({platform.version()})"
    elif sys.platform == "darwin":
        system = f"macOS {platform.mac_ver()[0]} ({platform.machine()})"
    else:
        system = platform.platform()
    return {
        "Parley": VERSION,
        "System": system,
        "Speech engine": f"edge-tts {engine_update.current_version()}"
                         + (" (downloaded)" if engine_update.is_custom() else ""),
        "Installed app": "yes" if getattr(sys, "frozen", False) else "no (running from source)",
    }


def compose(description: str, extra_error: str | None = None) -> tuple[str, str]:
    description = scrub(description.strip())[:3000]
    first = re.sub(r"\s+", " ", description)[:70] if description else ""
    title = f"User report: {first}" if first else "User report"
    diag = "\n".join(f"- **{k}:** {v}" for k, v in diagnostics().items())
    errors = recent_errors()
    if extra_error:
        errors.append(scrub(extra_error.strip())[:1500])
    body = (f"### What happened\n{description or '_No description given._'}\n\n### System\n{diag}\n\n"
            "### Recent errors\n" + (f"```\n" + "\n".join(errors)[-6000:] + "\n```" if errors else "_None logged._")
            + "\n\n_Sent from Parley's Report a problem. The teacher's script is never included._")
    return title, body


def _token() -> str:
    try:
        from ._report_key import KEY  # written at build time, not in the repository
    except ImportError:
        return ""
    try:
        return base64.b64decode(KEY[::-1]).decode() if KEY else ""
    except Exception:  # noqa: BLE001
        return ""


def can_send() -> bool:
    return bool(_token())


def _rate_ok() -> bool:
    path = data_dir() / "reports.json"
    now = time.time()
    try:
        sent = [t for t in json.loads(path.read_text("utf-8")) if now - t < 86400]
    except (OSError, ValueError):
        sent = []
    if len(sent) >= MAX_PER_DAY:
        return False
    path.write_text(json.dumps(sent + [now]), "utf-8")
    return True


def browser_url(title: str, body: str) -> str:
    query = urllib.parse.urlencode({"title": title, "body": body[:6000], "labels": "user-report"})
    return f"https://github.com/{GITHUB_REPO}/issues/new?{query}"


def send(title: str, body: str) -> dict:
    """Create the issue. Returns {"ok", "url"} or {"ok": False, "fallback": browser url, "error"}."""
    token = _token()
    if not token:
        return {"ok": False, "fallback": browser_url(title, body), "error": "no key"}
    if not _rate_ok():
        return {"ok": False, "error": f"You can send up to {MAX_PER_DAY} reports a day. Please try again tomorrow."}
    data = json.dumps({"title": title[:200], "body": body, "labels": ["user-report"]}).encode()
    request = urllib.request.Request(
        f"https://api.github.com/repos/{GITHUB_REPO}/issues", data=data, method="POST",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "User-Agent": "Parley", "Content-Type": "application/json"})
    from .engine_update import _ssl_context

    try:
        with urllib.request.urlopen(request, timeout=20, context=_ssl_context()) as response:
            created = json.load(response)
        return {"ok": True, "url": created.get("html_url", "")}
    except Exception as exc:  # noqa: BLE001
        log.warning("report could not be sent: %s", exc)
        return {"ok": False, "fallback": browser_url(title, body), "error": str(exc)}
