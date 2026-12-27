import hashlib
import io
import json
import zipfile

import pytest

from parley import engine_update as eu

WHEEL_URL = "https://files.pythonhosted.org/packages/xx/edge_tts-9.9.9-py3-none-any.whl"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PARLEY_DATA_DIR", str(tmp_path / "data"))
    yield
    eu.reset()


def wheel(version="9.9.9") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("edge_tts/__init__.py", f"__version__ = '{version}'\n")
        z.writestr("edge_tts-9.9.9.dist-info/METADATA", "Name: edge-tts\n")
        z.writestr("../evil.py", "raise SystemExit")
    return buf.getvalue()


def serve(monkeypatch, approved, blob):
    def fake_get(url, timeout=30):
        if url == eu.APPROVED_URL:
            if approved is None:
                raise OSError("offline")
            return json.dumps({"approved": approved}).encode()
        if url == WHEEL_URL:
            return blob
        raise AssertionError(f"unexpected download: {url}")

    monkeypatch.setattr(eu, "_get", fake_get)


def entry(blob, url=WHEEL_URL, version="9.9.9"):
    return {"version": version, "url": url, "sha256": hashlib.sha256(blob).hexdigest()}


def test_repairs_to_the_approved_version(monkeypatch):
    blob = wheel()
    serve(monkeypatch, [entry(blob)], blob)
    result = eu.repair(lambda: None)
    assert result["version"] == "9.9.9" and eu.current_version() == "9.9.9" and eu.is_custom()
    assert not any(p.name == "evil.py" for p in (eu._engines_dir()).rglob("*"))


def test_tampered_download_is_refused(monkeypatch):
    blob = wheel()
    serve(monkeypatch, [entry(blob)], blob + b"tampered")
    with pytest.raises(RuntimeError, match="integrity"):
        eu.repair(lambda: None)
    assert not eu.is_custom()


def test_unreachable_list_refuses_repair(monkeypatch):
    serve(monkeypatch, None, b"")
    with pytest.raises(RuntimeError, match="safe speech engine update"):
        eu.repair(lambda: None)


def test_downloads_only_from_pypi_files(monkeypatch):
    blob = wheel()
    serve(monkeypatch, [entry(blob, url="https://example.com/edge_tts.whl")], blob)
    with pytest.raises(RuntimeError, match="safe speech engine update"):
        eu.repair(lambda: None)


def test_failed_speech_test_rolls_back(monkeypatch):
    blob = wheel()
    serve(monkeypatch, [entry(blob)], blob)

    def broken():
        raise RuntimeError("no audio")

    with pytest.raises(RuntimeError, match="did not work"):
        eu.repair(broken)
    assert not eu.is_custom()
