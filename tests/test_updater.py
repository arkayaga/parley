from parley import updater


def test_check_builds_direct_download_urls(monkeypatch):
    monkeypatch.setattr(updater, "_latest_tag", lambda: "v9.0.0")
    monkeypatch.setattr(updater, "ASSET", "ParleySetup.exe")
    info = updater.check()
    base = "https://github.com/arkayaga/parley/releases/download/v9.0.0/"
    assert info == {"version": "9.0.0", "url": base + "ParleySetup.exe", "sha_url": base + "ParleySetup.exe.sha256",
                    "page": "https://github.com/arkayaga/parley/releases/tag/v9.0.0"}


def test_no_update_when_current(monkeypatch):
    monkeypatch.setattr(updater, "_latest_tag", lambda: "v" + updater.VERSION)
    assert updater.check() is None


def test_falls_back_to_the_api(monkeypatch):
    def broken():
        raise OSError("blocked")

    monkeypatch.setattr(updater, "_latest_tag", broken)
    monkeypatch.setattr(updater, "_get", lambda url, timeout=10: b'{"tag_name": "v9.1.0"}')
    assert updater.check()["version"] == "9.1.0"
