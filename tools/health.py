"""Daily health check for Parley, run by .github/workflows/health.yml.

    python tools/health.py check  out.json      # what is broken right now
    python tools/health.py report out.json state.json   # open / update / close GitHub issues
    python tools/health.py issue KEY TITLE BODYFILE     # open or update one issue
    python tools/health.py resolve KEY                  # close it if open

Problems become GitHub issues labelled "health-check", one per problem, so the
owner is notified once instead of by daily failure e-mails. A problem must be
seen on two runs in a row before an issue is opened (the service has short
hiccups); an issue closes itself when the check passes again.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

REPO = os.environ.get("GITHUB_REPOSITORY", "arkayaga/parley")
LABEL = "health-check"
ASSETS = ["ParleySetup.exe", "Parley.dmg", "Parley-Intel.dmg", "Parley-macOS.zip", "Parley-macOS-Intel.zip"]
TOKEN_WARN_DAYS = 30


def _http(url: str, token: str | None = None, timeout: int = 60):
    headers = {"User-Agent": "parley-health"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout)


# ---------------------------------------------------------------- checks
def _profile_voices() -> list[str]:
    from parley.profiles import DEFAULT_PROFILES

    voices = []
    for p in DEFAULT_PROFILES:
        for v in (p["voice"], p["alt"]):
            if v and v not in voices:
                voices.append(v)
    return voices


def _speaks(voice: str) -> str | None:
    """None if the voice produced audio, else the error text."""
    from parley import tts

    try:
        asyncio.run(tts.synthesize("Good morning, class.", tts.Voice(voice), threading.Event()))
        return None
    except Exception as exc:  # noqa: BLE001 - every failure is a finding
        return f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"


def check_voices(problems: dict, full: bool) -> None:
    from parley import tts

    try:
        listed = {v["ShortName"] for v in asyncio.run(tts.list_voices())}
    except Exception as exc:  # noqa: BLE001
        problems["voice-list"] = ("The speech service's voice list cannot be loaded",
                                  f"Teachers see only a few built-in voices.\n\n`{exc}`")
        return
    used = _profile_voices()
    unlisted = [v for v in used if v not in listed]
    silent = {v: err for v in unlisted if (err := _speaks(v))}
    if silent:
        rows = "\n".join(f"- `{v}`: {e}" for v, e in silent.items())
        problems["voices-silent"] = (
            f"{len(silent)} profile voice(s) no longer speak",
            "Parley replaces these with the closest voice automatically and tells the teacher, "
            "but the built-in profiles should be updated (`parley/profiles.py`, `RETIRED` in `parley/tts.py`).\n\n" + rows)
    still = [v for v in unlisted if v not in silent]
    if still:
        problems["voices-unlisted"] = (
            f"Microsoft no longer lists {len(still)} profile voice(s)",
            "They still speak today, but are likely to stop. Move the built-in profiles to listed voices.\n\n"
            + "\n".join(f"- `{v}`" for v in still))
    # A few voices every day, all of them once a week.
    day = dt.date.today().toordinal()
    listed_used = [v for v in used if v in listed]
    sample = listed_used if full else [listed_used[(day + i * 7) % len(listed_used)] for i in range(3)]
    failed = {v: err for v in dict.fromkeys(sample) if (err := _speaks(v))}
    if failed:
        blocked = any("refused" in e or "403" in e for e in failed.values())
        title = ("The speech service refuses the bundled engine (403)" if blocked
                 else f"Speech failed for {len(failed)} of {len(sample)} voices tested")
        body = ("Installed apps will try to repair their engine from PyPI. "
                "If a newer edge-tts exists, merge its bundle PR and release.\n\n" if blocked else "")
        problems["speech"] = (title, body + "\n".join(f"- `{v}`: {e}" for v, e in failed.items()))


def check_latest_engine(problems: dict, out: dict) -> None:
    import edge_tts

    bundled = edge_tts.__version__
    try:
        latest = json.load(_http("https://pypi.org/pypi/edge-tts/json"))["info"]["version"]
    except Exception:  # noqa: BLE001
        return
    out["engine"] = {"bundled": bundled, "latest": latest, "latest_ok": None}
    python = os.environ.get("LATEST_PY")
    if latest == bundled or not python:
        return
    code = ("import asyncio, threading, sys; sys.path.insert(0, '.'); from parley import tts; "
            "asyncio.run(tts.synthesize('Hello there.', tts.Voice('en-US-AvaNeural'), threading.Event()))")
    result = subprocess.run([python, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=300)
    out["engine"]["latest_ok"] = result.returncode == 0
    if result.returncode != 0:
        problems["engine-latest"] = (
            f"edge-tts {latest} does not work with Parley",
            f"Installed apps that repair themselves will reject it and keep {bundled}. "
            f"Check the edge-tts changelog.\n\n```\n{result.stderr[-1500:]}\n```")


def check_release(problems: dict, full: bool) -> None:
    try:
        release = json.load(_http(f"https://api.github.com/repos/{REPO}/releases/latest"))
    except Exception as exc:  # noqa: BLE001
        problems["release"] = ("The latest release cannot be read", f"In-app updates cannot work.\n\n`{exc}`")
        return
    assets = {a["name"]: a["browser_download_url"] for a in release.get("assets", [])}
    missing = [a for a in ASSETS for n in (a, a + ".sha256") if n not in assets]
    bad = []
    if full:
        for name in ASSETS:
            if name in assets and name + ".sha256" in assets:
                try:
                    expected = _http(assets[name + ".sha256"]).read().decode().split()[0].lower()
                    if hashlib.sha256(_http(assets[name], timeout=600).read()).hexdigest() != expected:
                        bad.append(name)
                except Exception:  # noqa: BLE001
                    bad.append(name)
    if missing or bad:
        lines = [f"- missing: `{m}`" for m in dict.fromkeys(missing)] + [f"- checksum mismatch: `{b}`" for b in bad]
        problems["release-files"] = (
            f"Release {release.get('tag_name')} is missing files or has broken downloads",
            "Teachers on the affected system cannot install or update. Re-run the failed build jobs "
            "for this tag; the release job adds missing files.\n\n" + "\n".join(lines))


def check_report_token(problems: dict) -> None:
    token = os.environ.get("REPORT_TOKEN", "")
    fix = ("Create a new fine-grained token (this repository only, Issues: read and write), "
           "run `gh secret set PARLEY_REPORT_TOKEN -R arkayaga/parley`, then publish a new release.")
    if not token:
        problems["report-token"] = ("The problem-report key is not set",
                                    "The app's *Report a problem* falls back to a GitHub form that needs an account.\n\n" + fix)
        return
    try:
        response = _http(f"https://api.github.com/repos/{REPO}", token=token, timeout=30)
    except urllib.error.HTTPError as exc:
        problems["report-token"] = ("The problem-report key no longer works",
                                    f"Reports from the app fall back to a GitHub form (HTTP {exc.code}).\n\n" + fix)
        return
    except Exception:  # noqa: BLE001
        return
    expires = response.headers.get("GitHub-Authentication-Token-Expiration")
    if expires:
        when = dt.datetime.strptime(expires[:19], "%Y-%m-%d %H:%M:%S").date()
        left = (when - dt.date.today()).days
        if left <= TOKEN_WARN_DAYS:
            problems["report-token"] = (f"The problem-report key expires in {left} days ({when})",
                                        "After that, reports from the app fall back to a GitHub form.\n\n" + fix)


def check(out_path: str) -> None:
    full = dt.date.today().weekday() == 0 or os.environ.get("FULL") == "1"  # Mondays
    problems: dict[str, tuple[str, str]] = {}
    out: dict = {"date": str(dt.date.today()), "full": full}
    check_voices(problems, full)
    check_latest_engine(problems, out)
    check_release(problems, full)
    check_report_token(problems)
    out["problems"] = {k: {"title": t, "body": b} for k, (t, b) in problems.items()}
    Path(out_path).write_text(json.dumps(out, indent=2), "utf-8")
    print(json.dumps(out, indent=2))


# ---------------------------------------------------------------- issues
def _gh(*args: str) -> str:
    return subprocess.run(["gh", *args, "-R", REPO], check=True, capture_output=True, text=True).stdout


def _open_issue(key: str) -> dict | None:
    # The REST list is read straight from the database; `gh issue list` can lag behind a just-created issue.
    out = subprocess.run(["gh", "api", f"repos/{REPO}/issues?labels={LABEL}&state=open&per_page=100"],
                         check=True, capture_output=True, text=True).stdout
    found = [i for i in json.loads(out) if "pull_request" not in i]
    return next(({"number": i["number"], "title": i["title"], "body": i["body"] or ""}
                 for i in found if i["title"].startswith(f"[{key}]")), None)


def issue(key: str, title: str, body: str) -> None:
    run = os.environ.get("RUN_URL", "")
    body = f"{body}\n\n---\nFound by the automatic health check{f' ([run]({run}))' if run else ''}. " \
           "This issue closes itself when the check passes again."
    existing = _open_issue(key)
    if existing is None:
        _gh("issue", "create", "--title", f"[{key}] {title}", "--body", body, "--label", LABEL)
        print(f"opened issue for {key}")
    elif existing["body"].split("\n---\n")[0].strip() != body.split("\n---\n")[0].strip():
        _gh("issue", "edit", str(existing["number"]), "--title", f"[{key}] {title}", "--body", body)
        _gh("issue", "comment", str(existing["number"]), "--body", "The details changed; see the updated description.")
        print(f"updated issue for {key}")


def resolve(key: str) -> None:
    existing = _open_issue(key)
    if existing:
        _gh("issue", "close", str(existing["number"]), "--comment",
            f"Resolved: the health check passed on {dt.date.today()}.")
        print(f"closed issue for {key}")


def report(out_path: str, state_path: str) -> None:
    current = json.loads(Path(out_path).read_text("utf-8"))["problems"]
    state = Path(state_path)
    previous = set(json.loads(state.read_text("utf-8"))) if state.exists() else set()
    for key, p in current.items():
        if key in previous or _open_issue(key):  # seen twice in a row, or already reported
            issue(key, p["title"], p["body"])
        else:
            print(f"{key}: first sighting, waiting for the next run")
    for key in ("voice-list", "voices-silent", "voices-unlisted", "speech", "engine-latest",
                "release", "release-files", "report-token"):
        if key not in current:
            resolve(key)
    state.write_text(json.dumps(sorted(current)), "utf-8")


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:]
    if cmd == "check":
        check(rest[0])
    elif cmd == "report":
        report(rest[0], rest[1])
    elif cmd == "issue":
        issue(rest[0], rest[1], Path(rest[2]).read_text("utf-8"))
    elif cmd == "resolve":
        resolve(rest[0])
    else:
        sys.exit(__doc__)
