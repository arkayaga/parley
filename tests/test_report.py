import json

import pytest

from parley import report


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PARLEY_DATA_DIR", str(tmp_path / "data"))


class _Resp:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps({"html_url": "https://github.com/x/1"}).encode()


def test_scrub_removes_personal_details():
    text = r"Failed: C:\Users\damla\Desktop\a.txt and /Users/jane/x.mp3, mail me at someone@school.edu"
    out = report.scrub(text)
    assert "damla" not in out and "jane" not in out and "someone@" not in out
    assert r"C:\Users\<user>" in out and "/Users/<user>" in out and "<email>" in out


def test_compose_includes_diagnostics_but_no_script():
    report.setup_logging()
    report.log.error("ServiceError: Could not reach the speech service")
    title, body = report.compose("Audio stops halfway", "Some error")
    assert title == "User report: Audio stops halfway"
    assert "Parley:" in body and "Speech engine:" in body
    assert "Could not reach the speech service" in body and "Some error" in body


def test_reports_go_to_the_private_repository(monkeypatch):
    monkeypatch.setattr(report, "_token", lambda: "x")
    urls = []
    monkeypatch.setattr(report.urllib.request, "urlopen", lambda req, **k: urls.append(req.full_url) or _Resp())
    assert report.send("t", "b")["ok"]
    assert urls == ["https://api.github.com/repos/arkayaga/parley-reports/issues"]


def test_without_key_nothing_is_sent_or_opened(monkeypatch):
    monkeypatch.setattr(report, "_token", lambda: "")
    r = report.send("User report", "body")
    assert not r["ok"] and "not available" in r["error"] and "fallback" not in r


def test_offline_report_is_kept_and_sent_later(monkeypatch):
    monkeypatch.setattr(report, "_token", lambda: "x")

    def offline(*a, **k):
        raise OSError("no network")

    monkeypatch.setattr(report.urllib.request, "urlopen", offline)
    assert report.send("t", "b") == {"ok": False, "queued": True}
    assert report._sent_today() == []  # a failed send does not use up the daily quota
    monkeypatch.setattr(report.urllib.request, "urlopen", lambda *a, **k: _Resp())
    assert report.send_queued() == 1
    assert report._json_file("report-queue.json", None) == []


def test_daily_limit_counts_only_sent_reports(monkeypatch):
    monkeypatch.setattr(report, "_token", lambda: "x")
    sent = []
    monkeypatch.setattr(report.urllib.request, "urlopen", lambda *a, **k: sent.append(1) or _Resp())
    results = [report.send("t", "b") for _ in range(report.MAX_PER_DAY + 1)]
    assert [r["ok"] for r in results] == [True] * report.MAX_PER_DAY + [False]
    assert len(sent) == report.MAX_PER_DAY
