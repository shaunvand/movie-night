"""Library provider: movies, episodes, subtitles, and nothing outside media_dir."""
import json

import config, provider


def _lib(tmp_path, monkeypatch, d):
    f = tmp_path / "library.json"
    f.write_text(json.dumps(d), encoding="utf-8")
    monkeypatch.setattr(provider, "LIBRARY", f)
    monkeypatch.setattr(provider, "_mem", {"m": None, "v": {}})


LIB = {"tt1": {"kind": "movie", "title": "A", "file": "https://cdn.example/a.m3u8", "subs": [{"label": "English", "file": "a b/en.srt"}]},
       "tt2": {"kind": "series", "title": "B", "episodes": [{"s": 1, "e": 2, "file": "b/2.mp4"},
                                                            {"s": 1, "e": 1, "name": "One", "file": "b/1.mp4"}]}}


def test_movie_and_missing(tmp_path, monkeypatch):
    _lib(tmp_path, monkeypatch, LIB)
    r = provider.info("tt1", "A", 2020, "movie")
    assert r["file"] == "https://cdn.example/a.m3u8" and r["subs"][0]["file"] == "/media/a%20b/en.srt"
    assert provider.has_sub("/media/a%20b/en.srt") and not provider.has_sub("https://evil.example/x")
    assert provider.info("tt9", "X", 2020, "movie") is None and provider.status("tt1") and not provider.status("tt9")
    assert provider.hosts() == {"cdn.example"} and provider.newest() == ["tt2", "tt1"]


def test_series_order_and_default_episode(tmp_path, monkeypatch):
    _lib(tmp_path, monkeypatch, LIB)
    assert [x[:2] for x in provider.episodes("tt2")] == [[1, 1], [1, 2]]
    assert provider.info("tt2", "B", 2020, "series")["e"] == 1
    assert provider.info("tt2", "B", 2020, "series", 1, 2)["file"] == "/media/b/2.mp4"


def test_media_path_stays_inside(tmp_path, monkeypatch):
    (tmp_path / "m").mkdir()
    monkeypatch.setattr(config, "MEDIA_DIR", tmp_path / "m")
    assert provider.media_path("a/b.mp4") and provider.media_path("../secret.txt") is None
    assert provider.media_path("C:/Windows/win.ini") is None and provider.media_path("/etc/passwd") is None
