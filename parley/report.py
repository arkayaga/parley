"""Problem reports and the local error log.

Errors are kept in a small log file in the user's data folder. "Report a
problem" sends the app version, system, speech-engine version and recent
error messages as an issue in a private repository that only the developer
can read; it never includes the teacher's script, and paths, user names and
e-mail addresses are removed. A report that cannot be sent right now is kept
and sent the next time Parley starts.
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
import urllib.request

from .paths import data_dir
from .version import REPORTS_REPO, VERSION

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


def _json_file(name: str, default):
    try:
        return json.loads((data_dir() / name).read_text("utf-8"))
    except (OSError, ValueError):
        return default


def _sent_today() -> list[float]:
    now = time.time()
    return [t for t in _json_file("reports.json", []) if now - t < 86400]


def _post(title: str, body: str) -> str:
    """Create the issue; returns its URL or raises."""
    from .engine_update import _ssl_context

    data = json.dumps({"title": title[:200], "body": body, "labels": ["user-report"]}).encode()
    request = urllib.request.Request(
        f"https://api.github.com/repos/{REPORTS_REPO}/issues", data=data, method="POST",
        headers={"Authorization": f"Bearer {_token()}", "Accept": "application/vnd.github+json",
                 "User-Agent": "Parley", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=20, context=_ssl_context()) as response:
        url = json.load(response).get("html_url", "")
    (data_dir() / "reports.json").write_text(json.dumps(_sent_today() + [time.time()]), "utf-8")
    return url


def _queue(title: str, body: str) -> None:
    queue = _json_file("report-queue.json", [])[-9:]  # keep at most 10
    queue.append({"title": title, "body": body})
    (data_dir() / "report-queue.json").write_text(json.dumps(queue), "utf-8")


def send(title: str, body: str) -> dict:
    """Returns {"ok": True, "url"} | {"ok": False, "queued": True} | {"ok": False, "error"}."""
    if not _token():
        return {"ok": False, "error": "Reporting is not available in this copy of Parley."}
    if len(_sent_today()) >= MAX_PER_DAY:
        return {"ok": False, "error": f"You can send up to {MAX_PER_DAY} reports a day. Please try again tomorrow."}
    try:
        return {"ok": True, "url": _post(title, body)}
    except Exception as exc:  # noqa: BLE001 - keep the report and try again later
        log.warning("report could not be sent, kept for later: %s", scrub(str(exc)))
        _queue(title, body)
        return {"ok": False, "queued": True}


def send_queued() -> int:
    """Send reports kept from earlier; called at start-up. Returns how many were sent."""
    queue = _json_file("report-queue.json", [])
    if not queue or not _token():
        return 0
    sent = 0
    while queue and len(_sent_today()) < MAX_PER_DAY:
        try:
            _post(queue[0]["title"], queue[0]["body"])
        except Exception:  # noqa: BLE001 - still offline; try at the next start
            break
        queue.pop(0)
        sent += 1
    (data_dir() / "report-queue.json").write_text(json.dumps(queue), "utf-8")
    return sent
