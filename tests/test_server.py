"""Tests for db_podcast.server (Dropbox is faked; HTTP is real, on localhost)."""

import json
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from db_podcast import server
from db_podcast.server import Service

from .test_sync import FakeRemote


@pytest.fixture
def running(tmp_path, monkeypatch):
    root = tmp_path / "fetchit"
    (root / ".fetchit").mkdir(parents=True)
    for name in ("Bureau Buitenland", "Other"):
        folder = root / "podcasts" / name
        folder.mkdir(parents=True)
        (folder / "feed.json").write_text(json.dumps({"name": name, "title": name}))
        (folder / "2026-11-06 - Ep.mp3").write_bytes(b"ep")
        (folder / "2026-11-06 - Ep.json").write_text(json.dumps({"title": "Ep", "published": "2026-11-06T08:00:00+00:00"}))
    monkeypatch.setenv("DB_PODCAST_LIBRARY", str(root))
    monkeypatch.setenv("DB_PODCAST_FEEDS", "Bureau Buitenland")
    monkeypatch.setenv("DB_PODCAST_APP_KEY", "key")
    monkeypatch.setenv("DB_PODCAST_REFRESH_TOKEN", "token")
    monkeypatch.setenv("DB_PODCAST_SELECTION", str(tmp_path / "selection.json"))
    monkeypatch.chdir(tmp_path)  # no stray .env
    remote = FakeRemote()
    started = []

    def start(**kwargs):
        service = Service(urls_file=str(tmp_path / "urls.json"), remote_factory=lambda config: remote, **kwargs)
        httpd = server.make_server(service, "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        service.start()
        started.append((httpd, service))
        return f"http://127.0.0.1:{httpd.server_address[1]}", service

    yield start, remote, tmp_path
    for httpd, service in started:
        httpd.shutdown()
        httpd.server_close()
        service.stop()


def _call(base, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = Request(base + path, data=data, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b"{}")
    except HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def _wait(base, job):
    for _ in range(200):
        _, job = _call(base, f"/api/jobs/{job['id']}")
        if not job["running"]:
            return job
        time.sleep(0.02)
    raise AssertionError("job never finished")


def test_status_and_page(running):
    start, _, _ = running
    base, _ = start(schedule=[(2, 0)])
    with urlopen(base + "/", timeout=10) as response:
        assert "<title>db-podcast</title>" in response.read().decode()
    status, info = _call(base, "/api/status")
    assert status == 200 and info["connected"] and info["feeds"] == ["Bureau Buitenland"]
    assert info["schedule"] == ["02:00"]


def test_a_sync_from_the_gui_publishes_and_shows_the_subscribe_url(running):
    start, remote, tmp_path = running
    base, _ = start()

    _, before = _call(base, "/api/podcasts")
    assert [(p["name"], p["published"], p["url"]) for p in before["podcasts"]] == [
        ("Bureau Buitenland", True, None),
        ("Other", False, None),
    ]

    status, job = _call(base, "/api/sync", {})
    assert status == 202
    job = _wait(base, job)
    assert job["ok"] and job["result"] == "1 podcast(s) published."
    assert "Bureau Buitenland: 1 episode(s)" in job["output"]

    _, after = _call(base, "/api/podcasts")
    url = after["podcasts"][0]["url"]
    assert url == remote.links["bureau buitenland/feed.xml"]
    # Kept for after a restart.
    assert json.loads((tmp_path / "urls.json").read_text()) == {"Bureau Buitenland": url}
    base2, _ = start()
    _, again = _call(base2, "/api/podcasts")
    assert again["podcasts"][0]["url"] == url


def test_a_failing_sync_says_why(running, monkeypatch):
    start, _, _ = running
    monkeypatch.delenv("DB_PODCAST_REFRESH_TOKEN")
    base, service = start()
    service.remote_factory = server._dropbox
    job = _wait(base, _call(base, "/api/sync", {})[1])
    assert job["ok"] is False and "db-podcast auth" in job["result"]


def test_the_gui_is_only_for_its_own_addresses(running):
    start, _, _ = running
    base, _ = start(gui_from="10.9.9.9")
    assert _call(base, "/api/status")[0] == 403


def test_a_podcast_tab_shows_its_episodes_and_saves_what_is_ticked(running):
    start, remote, tmp_path = running
    base, _ = start()

    status, detail = _call(base, "/api/podcast?name=Other")
    assert status == 200
    assert detail["podcast"]["published"] is False  # not in DB_PODCAST_FEEDS
    assert [(e["key"], e["included"]) for e in detail["episodes"]] == [("2026-11-06 - Ep.mp3", True)]

    status, detail = _call(base, "/api/podcast", {"name": "Other", "published": True, "auto": False,
                                                  "episodes": {"2026-11-06 - Ep.mp3": False}})
    assert status == 200
    assert detail["podcast"]["published"] and not detail["podcast"]["auto"]
    assert detail["podcast"]["included"] == 0
    saved = json.loads((tmp_path / "selection.json").read_text())
    assert saved["podcasts"]["Other"] == {
        "published": True, "auto": False, "episodes": {"2026-11-06 - Ep.mp3": False},
    }

    job = _wait(base, _call(base, "/api/sync", {})[1])
    assert job["ok"] and job["result"] == "2 podcast(s) published."
    # Published, with a feed to subscribe to, but without the unticked episode.
    assert "other/feed.xml" in {name.lower() for name in remote.files}
    assert not any(name.lower().startswith("other/2026") for name in remote.files)


def test_choosing_for_a_podcast_that_is_not_there_is_refused(running):
    start, _, _ = running
    base, _ = start()
    assert _call(base, "/api/podcast?name=Nope")[0] == 404
    assert _call(base, "/api/podcast", {"name": "Nope", "published": True})[0] == 404
    assert _call(base, "/api/podcast", {"name": "Other", "published": "yes"})[0] == 400


def test_a_podcast_new_in_the_library_waits_to_be_switched_on(running):
    start, _, tmp_path = running
    base, _ = start()
    _, before = _call(base, "/api/podcasts")
    assert [p["published"] for p in before["podcasts"]] == [True, False]

    folder = tmp_path / "fetchit" / "podcasts" / "Brand New"
    folder.mkdir()
    (folder / "ep.mp3").write_bytes(b"ep")
    _, after = _call(base, "/api/podcasts")
    assert {p["name"]: p["published"] for p in after["podcasts"]} == {
        "Brand New": False, "Bureau Buitenland": True, "Other": False,
    }


def test_a_category_is_chosen_in_the_tab(running):
    start, _, _ = running
    base, _ = start()
    _, detail = _call(base, "/api/podcast?name=Other")
    assert detail["podcast"]["category"] == "Leisure" and "Kids & Family" in detail["categories"]
    status, detail = _call(base, "/api/podcast", {"name": "Other", "category": "Kids & Family"})
    assert status == 200 and detail["podcast"]["category"] == "Kids & Family"
    assert _call(base, "/api/podcast", {"name": "Other", "category": "Cats"})[0] == 400


def _until(condition, seconds=6.0):
    """Wait for ``condition()``; a real wait, whatever is done to time.sleep."""
    for _ in range(int(seconds / 0.02)):
        if condition():
            return True
        threading.Event().wait(0.02)
    return condition()


def test_fetchit_news_syncs_only_for_published_podcasts(running, monkeypatch):
    start, _, _ = running
    syncs = []
    gate = threading.Event()

    def fake_sync(library, remote, **kwargs):
        syncs.append(time.time())
        gate.wait(5)
        return []

    monkeypatch.setattr(server.sync, "sync", fake_sync)
    base, service = start()

    # "Other" is in the library, but not published; nobody else's show is.
    for feeds in (["Other"], ["Somebody Else's Show"]):
        status, reply = _call(base, "/api/fetched", {"source": "fetchit", "fetched": 1, "feeds": feeds})
        assert status == 202 and reply["started"] is False
    assert not syncs

    status, reply = _call(base, "/api/fetched", {"feeds": ["Other", " bureau buitenland "]})
    assert status == 202 and reply["started"] is True and reply["queued"] is False
    assert reply["podcasts"] == ["Bureau Buitenland"]
    assert _until(lambda: len(syncs) == 1)

    # News during a sync queues exactly one more, after it.
    for _ in range(3):
        reply = _call(base, "/api/fetched", {"feeds": ["Bureau Buitenland"]})[1]
        assert reply["started"] is True and reply["queued"] is True
    assert len(syncs) == 1
    gate.set()
    assert _until(lambda: len(syncs) == 2 and service.current() is None and not service.queued())
    threading.Event().wait(1.5)
    assert len(syncs) == 2
    _, activity = _call(base, "/api/activity")
    assert any(a["kind"] == "fetched" for a in activity["activity"])


def test_fetchit_news_by_the_name_in_feed_json(running, monkeypatch):
    start, _, tmp_path = running
    monkeypatch.setattr(server.sync, "sync", lambda library, remote, **kwargs: [])
    # fetchit makes a feed's name safe for a file system; feed.json keeps it as it is.
    folder = tmp_path / "fetchit" / "podcasts" / "Bureau Buitenland"
    (folder / "feed.json").write_text(json.dumps({"name": "Bureau: Buitenland", "title": "BB"}))
    base, _ = start()
    reply = _call(base, "/api/fetched", {"feeds": ["bureau: buitenland"]})[1]
    assert reply["started"] is True and reply["podcasts"] == ["Bureau Buitenland"]


def test_fetchit_news_without_feeds_always_syncs(running, monkeypatch):
    start, _, _ = running
    syncs = []
    monkeypatch.setattr(server.sync, "sync", lambda library, remote, **kwargs: syncs.append(1) or [])
    base, _ = start()
    status, reply = _call(base, "/api/fetched", {"source": "fetchit"})
    assert status == 202 and reply["started"] is True and reply["podcasts"] == []
    assert _until(lambda: syncs)


def test_fetchit_news_needs_the_api_token_from_elsewhere(running, monkeypatch):
    start, _, _ = running
    monkeypatch.setattr(server.sync, "sync", lambda library, remote, **kwargs: [])
    base, _ = start(gui_from="10.9.9.9", api_token="s3cret")
    assert _call(base, "/api/fetched", {"feeds": ["Other"]})[0] == 403
    assert _call(base, "/api/fetched", {"feeds": ["Other"]}, headers={"Authorization": "Bearer nope"})[0] == 403
    status, reply = _call(base, "/api/fetched", {"feeds": ["Other"]}, headers={"Authorization": "Bearer s3cret"})
    assert status == 202 and reply["started"] is False
    # The token opens only this: the GUI stays closed to that address.
    assert _call(base, "/api/sync", {}, headers={"Authorization": "Bearer s3cret"})[0] == 403
    assert _call(base, "/api/status", headers={"Authorization": "Bearer s3cret"})[0] == 403


def test_without_a_token_fetchit_news_is_for_the_gui_addresses_only(running):
    start, _, _ = running
    base, _ = start(gui_from="10.9.9.9")
    status, reply = _call(base, "/api/fetched", {}, headers={"Authorization": "Bearer "})
    assert status == 403


# ---- Yoto ----------------------------------------------------------------------


def _yoto(tmp_path):
    from .test_yoto import FakeWeb, _answer

    web = FakeWeb()
    client = server.Yoto("client", tmp_path / "yoto.json", send=web)
    return client, web, _answer


def test_yoto_is_not_set_up_unless_asked_for(running):
    start, _, _ = running
    base, _ = start()
    assert _call(base, "/api/status")[1]["yoto"] == {"configured": False, "signed_in": False}
    assert _call(base, "/api/podcasts")[1]["podcasts"][0]["yoto"] is None
    status, answer = _call(base, "/api/yoto/login")
    assert status == 400 and "DB_PODCAST_YOTO_CLIENT_ID" in answer["error"]


def test_signing_in_to_yoto_and_making_a_playlist_that_follows_the_syncs(running):
    start, remote, tmp_path = running
    client, web, answer = _yoto(tmp_path)
    base, _ = start(yoto=client)
    assert _call(base, "/api/status")[1]["yoto"] == {"configured": True, "signed_in": False}

    # Nothing published yet, so nothing to make a playlist of.
    status, refused = _call(base, "/api/yoto/playlist", {"name": "Bureau Buitenland"})
    assert status == 400 and "sync first" in refused["error"]

    _, login = _call(base, "/api/yoto/login")
    status, wrong = _call(base, "/api/yoto/login", {"pasted": "https://example.test/"})
    assert status == 400 and "no 'code'" in wrong["error"]
    status, signed = _call(base, "/api/yoto/login", {"pasted": answer(login["url"])})
    assert status == 200 and signed == {"configured": True, "signed_in": True}

    assert _wait(base, _call(base, "/api/sync", {})[1])["ok"]
    assert web.saved == []                               # no playlist yet: a sync leaves Yoto alone
    feed_url = _call(base, "/api/podcasts")[1]["podcasts"][0]["url"]
    from . import test_yoto
    web.feed = test_yoto.FEED
    web_send = web.__call__

    def send(method, url, headers=None, data=None):     # the published feed, wherever Dropbox put it
        return web_send(method, test_yoto.FEED_URL if url == feed_url else url, headers, data)

    client.send = send

    status, job = _call(base, "/api/yoto/playlist", {"name": "Bureau Buitenland"})
    assert status == 202 and job["kind"] == "yoto"
    job = _wait(base, job)
    assert job["ok"] and "NEW01 created" in job["result"]
    assert _call(base, "/api/podcasts")[1]["podcasts"][0]["yoto"]["card_id"] == "NEW01"

    # From now on a sync brings it up to date.
    web.feed = test_yoto.FEED.replace("<title>Deux</title>", "<title>Trois</title>")
    job = _wait(base, _call(base, "/api/sync", {})[1])
    assert job["ok"] and "Yoto playlist NEW01 updated" in job["output"]
    assert web.saved[-1]["cardId"] == "NEW01"

    # And Yoto failing does not fail the sync.
    web.refuse["/content"] = 500
    web.feed = test_yoto.FEED.replace("<title>Deux</title>", "<title>Quatre</title>")
    job = _wait(base, _call(base, "/api/sync", {})[1])
    assert job["ok"] and "Yoto playlist not updated" in job["output"]


def _raw(base, path):
    try:
        with urlopen(base + path, timeout=10) as response:
            return response.status, response.headers.get_content_type(), response.read()
    except HTTPError as exc:
        return exc.code, None, exc.read()


def test_artwork_and_icons_are_shown_and_an_icon_can_be_given(running):
    import base64
    import io

    from PIL import Image

    from .test_icons import pixels, png

    start, remote, tmp_path = running
    folder = tmp_path / "fetchit" / "podcasts" / "Bureau Buitenland"
    Image.new("RGB", (900, 600), "red").save(folder / "2026-11-06 - Ep.jpg")
    base, _ = start()
    name, key = "Bureau%20Buitenland", "2026-11-06%20-%20Ep.mp3"

    _, detail = _call(base, f"/api/podcast?name={name}")
    assert detail["podcast"]["art"] is True  # borrowed from its episode
    assert (detail["episodes"][0]["art"], detail["episodes"][0]["icon"]) == (True, "scaled")
    _, other = _call(base, "/api/podcast?name=Other")
    assert (other["podcast"]["art"], other["episodes"][0]["icon"]) == (False, None)

    # The artwork small, for a page that shows one per episode.
    for query in (f"name={name}&size=80", f"name={name}&episode={key}&size=80"):
        status, kind, data = _raw(base, "/api/art?" + query)
        assert (status, kind) == (200, "image/jpeg")
        assert Image.open(io.BytesIO(data)).size == (80, 53)
    assert _raw(base, "/api/art?name=Other")[0] == 404
    assert _raw(base, f"/api/art?name={name}&episode=nope.mp3")[0] == 404

    status, kind, scaled = _raw(base, f"/api/icon?name={name}&episode={key}")
    assert (status, kind) == (200, "image/png") and pixels(scaled)
    assert _raw(base, f"/api/icon?name=Other&episode={key}")[0] == 404  # no artwork to scale

    body = {"name": "Bureau Buitenland", "episode": "2026-11-06 - Ep.mp3"}
    assert _call(base, "/api/icon", {**body, "image": base64.b64encode(b"no picture").decode()})[0] == 400
    assert _call(base, "/api/icon", {**body, "image": "not base64!"})[0] == 400
    assert _call(base, "/api/icon", {**body, "episode": "nope.mp3", "image": None})[0] == 404
    assert _call(base, "/api/icon", {**body, "image": base64.b64encode(png(16)).decode()}) == (200, {"icon": "given"})
    assert pixels(_raw(base, f"/api/icon?name={name}&episode={key}")[2]) == pixels(png(16))
    assert (tmp_path / "icons" / "Bureau Buitenland" / "2026-11-06 - Ep.mp3.png").is_file()
    assert not list(folder.glob("*icon*"))  # the library is only read

    # The next sync publishes it.
    _, job = _call(base, "/api/sync", {})
    assert _wait(base, job)["ok"]
    assert "Bureau Buitenland/2026-11-06 - Ep.mp3.icon.png" in remote.files

    # And from then on the full-size artwork has an address to copy, kept between restarts.
    assert detail["podcast"]["art_url"] is None and detail["episodes"][0]["art_url"] is None
    address = remote.links["bureau buitenland/2026-11-06 - ep.jpg"]
    for again in (base, start()[0]):
        _, after = _call(again, f"/api/podcast?name={name}")
        assert after["podcast"]["art_url"] == address and after["episodes"][0]["art_url"] == address
    assert _call(base, "/api/podcast?name=Other")[1]["podcast"]["art_url"] is None

    assert _call(base, "/api/icon", {**body, "image": None}) == (200, {"icon": "scaled"})
    assert _raw(base, f"/api/icon?name={name}&episode={key}")[2] == scaled


def test_one_of_yoto_s_own_icons_can_be_given_to_an_episode(running):
    from .test_icons import pixels, png
    from .test_yoto import Response

    start, _, tmp_path = running
    client, web, answer = _yoto(tmp_path)
    web_send = client.send
    client.send = lambda method, url, headers=None, data=None: (
        Response(200, png(16), "image/png") if url == "https://yoto.test/icons/RAIN" else web_send(method, url, headers, data))
    base, _ = start(yoto=client)
    assert _call(base, "/api/yoto/icons")[0] == 502  # not signed in
    _, login = _call(base, "/api/yoto/login")
    _call(base, "/api/yoto/login", {"pasted": answer(login["url"])})

    status, listed = _call(base, "/api/yoto/icons")
    assert status == 200 and [icon["id"] for icon in listed["icons"]] == ["RAIN", "CAT"]

    body = {"name": "Bureau Buitenland", "episode": "2026-11-06 - Ep.mp3"}
    assert _call(base, "/api/icon", {**body, "yoto": "NOPE"})[0] == 502
    assert _call(base, "/api/icon", {**body, "yoto": "CAT"})[0] == 400  # what came back is no picture
    assert _call(base, "/api/icon", {**body, "yoto": "RAIN"}) == (200, {"icon": "given"})
    _, _, shown = _raw(base, "/api/icon?name=Bureau%20Buitenland&episode=2026-11-06%20-%20Ep.mp3")
    assert pixels(shown) == pixels(png(16))


def test_episodes_are_trimmed_from_a_podcast_s_tab(running):
    start, _, tmp_path = running
    base, _ = start()
    name, key = "Bureau Buitenland", "2026-11-06 - Ep.mp3"
    query = "/api/podcast?name=Bureau%20Buitenland"
    _, detail = _call(base, query)
    assert detail["podcast"]["trim"] == {"start": 0.0, "end": 0.0, "fade_in": 0.0, "fade_out": 0.0}
    assert detail["episodes"][0]["trim"] == {"start": 0.0, "end": 0.0, "fade_in": 0.0, "fade_out": 0.0, "own": False}
    assert detail["episodes"][0]["trimmable"] is True

    # The podcast's cut, for every episode; times as the page's fields have them.
    status, detail = _call(base, "/api/trim", {"name": name, "start": "1:30", "end": 0})
    assert status == 200 and detail["podcast"]["trim"] == {"start": 90.0, "end": 0.0, "fade_in": 0.0, "fade_out": 0.0}
    assert detail["episodes"][0]["trim"] == {"start": 90.0, "end": 0.0, "fade_in": 0.0, "fade_out": 0.0, "own": False}
    # One episode's own, with a fade, and back to the podcast's.
    own = {"start": 12.5, "end": 3, "fade_in": "0:02", "fade_out": 1.5}
    _, detail = _call(base, "/api/trim", {"name": name, **own, "episodes": [key]})
    own = {"start": 12.5, "end": 3.0, "fade_in": 2.0, "fade_out": 1.5}
    assert detail["episodes"][0]["trim"] == {**own, "own": True}
    saved = json.loads((tmp_path / "selection.json").read_text())["podcasts"][name]
    assert saved["trim"] == {"start": 90.0, "end": 0.0, "fade_in": 0.0, "fade_out": 0.0} and saved["trims"] == {key: own}
    assert saved["published"] is True
    _, detail = _call(base, "/api/trim", {"name": name, "clear": True, "episodes": [key]})
    assert detail["episodes"][0]["trim"] == {"start": 90.0, "end": 0.0, "fade_in": 0.0, "fade_out": 0.0, "own": False}

    assert _call(base, "/api/trim", {"name": name, "start": "soon"})[0] == 400
    assert _call(base, "/api/trim", {"name": name, "fade_in": "slowly"})[0] == 400
    assert _call(base, "/api/trim", {"name": name, "start": 1, "episodes": "all"})[0] == 400
    assert _call(base, "/api/trim", {"name": "Nope", "start": 1})[0] == 404


def test_an_episode_can_be_listened_to_and_seeked_in(running):
    start, _, _ = running
    base, _ = start()
    url = base + "/api/audio?name=Bureau%20Buitenland&episode=2026-11-06%20-%20Ep.mp3"
    with urlopen(Request(url), timeout=10) as response:
        assert response.status == 200 and response.read() == b"ep"
        assert response.headers["Content-Type"] == "audio/mpeg" and response.headers["Accept-Ranges"] == "bytes"
    for asked, sent, said in (("bytes=1-", b"p", "bytes 1-1/2"), ("bytes=0-0", b"e", "bytes 0-0/2"),
                              ("bytes=-1", b"p", "bytes 1-1/2"), ("bytes=0-99", b"ep", "bytes 0-1/2")):
        with urlopen(Request(url, headers={"Range": asked}), timeout=10) as response:
            assert response.status == 206 and response.read() == sent
            assert response.headers["Content-Range"] == said
    with pytest.raises(HTTPError) as refused:
        urlopen(Request(url, headers={"Range": "bytes=5-"}), timeout=10)
    assert refused.value.code == 416
    assert _call(base, "/api/audio?name=Bureau%20Buitenland&episode=nope.mp3")[0] == 404


def test_an_episode_s_waveform_is_drawn_from_its_peaks(running):
    import base64
    import shutil
    import subprocess

    start, _, tmp_path = running
    base, _ = start()
    query = "/api/peaks?name=Bureau%20Buitenland&episode="
    assert _call(base, query + "nope.mp3")[0] == 404
    if not shutil.which("ffmpeg"):
        assert _call(base, query + "2026-11-06%20-%20Ep.mp3")[0] == 503
        return
    # What is no audio has none, and says why.
    status, answer = _call(base, query + "2026-11-06%20-%20Ep.mp3")
    assert status == 503 and "2026-11-06 - Ep.mp3" in answer["error"]
    episode = tmp_path / "fetchit" / "podcasts" / "Bureau Buitenland" / "2026-11-06 - Ep.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                    "-b:a", "32k", str(episode)], check=True)
    status, answer = _call(base, query + "2026-11-06%20-%20Ep.mp3")
    assert status == 200 and answer["seconds"] == 0.1
    loud = base64.b64decode(answer["peaks"])
    assert abs(len(loud) - 30) <= 2 and max(loud) == 255
