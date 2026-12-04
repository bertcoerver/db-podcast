"""Tests for db_podcast.yoto (Yoto and the feed's host are faked)."""

import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from db_podcast import yoto
from db_podcast.yoto import Response, Yoto, YotoError

FEED_URL = "https://dropbox.test/feed.xml"
FEED = """<?xml version='1.0' encoding='utf-8'?>
<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" version="2.0"><channel>
  <title>Belles Histoires</title>
  <description>Histoires audio.</description>
  <itunes:author>Bayard</itunes:author>
  <itunes:image href="https://dropbox.test/cover.jpg" />
  <item>
    <title>Deux</title>
    <enclosure url="https://dropbox.test/2.mp3?rlkey=a&amp;dl=1" length="2000" type="audio/mpeg" />
    <itunes:duration>5:00</itunes:duration>
    <itunes:image href="https://dropbox.test/2.png" />
  </item>
  <item>
    <title>Un</title>
    <enclosure url="https://dropbox.test/1.m4a" length="1000" />
    <itunes:duration>100</itunes:duration>
  </item>
  <item>
    <title>Film</title>
    <enclosure url="https://dropbox.test/v.mp4" length="9" type="video/mp4" />
  </item>
</channel></rss>"""


class FakeWeb:
    """Answers as the feed's host and as Yoto do, and keeps what it was sent."""

    def __init__(self):
        self.feed = FEED
        self.calls = []
        self.saved = []     # bodies of POST /content
        self.refuse = {}    # part of a URL -> the status to answer it with
        self.tokens = 0
        self.polls = 2      # answers of "still transcoding" before an upload is done

    def __call__(self, method, url, headers=None, data=None):
        self.calls.append((method, url, headers or {}, data))
        for part, status in self.refuse.items():
            if part in url:
                return Response(status, b'{"error":"no"}')
        if url == FEED_URL:
            return Response(200, self.feed.encode())
        if url.startswith("https://dropbox.test/"):
            if ".png" in url or ".jpg" in url:
                return Response(200, b"picture", "image/png" if ".png" in url else "image/jpeg")
            return Response(200, b"audio of " + url.encode(), "audio/mpeg")
        if url == yoto.LOGIN + "/oauth/token":
            self.tokens += 1
            return self._json({"access_token": f"A{self.tokens}", "refresh_token": f"R{self.tokens}",
                               "expires_in": 14400, "scope": yoto.SCOPE})
        path = url.removeprefix(yoto.API)
        if path == "/content":
            body = json.loads(data)
            self.saved.append(body)
            return self._json({"card": {"cardId": body.get("cardId", "NEW01")}})
        if path.startswith("/media/transcode/audio/uploadUrl"):
            sha = parse_qs(urlsplit(url).query)["sha256"][0]
            # No link for a file Yoto has already, as it does.
            first = not any(u == "https://upload.test/" + sha for _, u, _, _ in self.calls)
            return self._json({"upload": {"uploadId": sha, "uploadUrl": "https://upload.test/" + sha if first else None}})
        if path.startswith("/media/upload/"):
            self.polls -= 1
            if self.polls > 0:
                return Response(202, json.dumps({"transcode": {"progress": {"phase": "transcoding"}}}).encode())
            self.polls = 2
            sha = path.split("/")[3]
            return self._json({"transcode": {"transcodedSha256": "T" + sha[:6], "transcodedInfo": {
                "duration": 301, "fileSize": 1234, "channels": "stereo", "format": "opus"}}})
        if url.startswith("https://upload.test/"):
            return Response(200, b"")
        if path.startswith("/media/coverImage/"):
            return self._json({"coverImage": {"mediaUrl": "https://yoto.test/cover"}})
        if path == "/media/displayIcons/user/yoto":
            return self._json({"displayIcons": [
                {"mediaId": "RAIN", "title": "Rain cloud", "publicTags": ["weather"], "url": "https://yoto.test/icons/RAIN"},
                {"mediaId": "CAT", "url": "https://yoto.test/icons/CAT"},
                {"title": "No id"},
            ]})
        if url.startswith("https://yoto.test/icons/"):
            return Response(200, b"png of " + url.rsplit("/", 1)[1].encode(), "image/png")
        if path.startswith("/media/displayIcons/"):
            return self._json({"displayIcon": {"mediaId": f"icon{len(self.calls)}"}})
        return Response(404, b"{}")

    @staticmethod
    def _json(payload):
        return Response(200, json.dumps(payload).encode(), "application/json")

    def count(self, part):
        return sum(part in url for _, url, _, _ in self.calls)


@pytest.fixture
def web():
    return FakeWeb()


@pytest.fixture
def signed_in(tmp_path, web):
    client = Yoto("client", tmp_path / "yoto.json", send=web)
    client.sleep = lambda seconds: None
    client.finish_login(_answer(client.login_url()))
    return client


def _answer(login_url, **extra):
    """The address Yoto would send the browser to after ``login_url``."""
    state = parse_qs(urlsplit(login_url).query)["state"][0]
    query = "&".join(f"{k}={v}" for k, v in {"code": "CODE", "state": state, **extra}.items())
    return f"{yoto.REDIRECT}?{query}"


def test_the_feed_is_read_without_its_video():
    feed = yoto.parse_feed(FEED.encode())
    assert (feed.title, feed.author, feed.image) == ("Belles Histoires", "Bayard", "https://dropbox.test/cover.jpg")
    assert [(t.title, t.duration, t.size) for t in feed.tracks] == [("Deux", 300, 2000), ("Un", 100, 1000)]
    assert feed.tracks[0].url == "https://dropbox.test/2.mp3?rlkey=a&dl=1"


def test_not_set_up_without_a_client_id(tmp_path, web):
    client = Yoto(None, tmp_path / "yoto.json", send=web)
    assert client.status() == {"configured": False, "signed_in": False}
    with pytest.raises(YotoError, match="DB_PODCAST_YOTO_CLIENT_ID"):
        client.login_url()


def test_signing_in_with_the_pasted_address(tmp_path, web):
    client = Yoto("client", tmp_path / "yoto.json", send=web)
    url = client.login_url()
    asked = parse_qs(urlsplit(url).query)
    assert asked["redirect_uri"] == [yoto.REDIRECT] and asked["scope"] == [yoto.SCOPE]
    assert asked["code_challenge_method"] == ["S256"] and asked["client_id"] == ["client"]
    assert not client.signed_in

    client.finish_login("  " + _answer(url) + "\n")
    assert client.signed_in
    sent = parse_qs(web.calls[-1][3].decode())
    assert sent["code"] == ["CODE"] and sent["grant_type"] == ["authorization_code"] and sent["code_verifier"]
    file = tmp_path / "yoto.json"
    assert json.loads(file.read_text())["tokens"]["refresh_token"] == "R1"
    assert oct(file.stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("pasted, says", [
    ("http://127.0.0.1:8787/callback?error=access_denied&error_description=Nope", "Nope"),
    ("https://example.test/", "no 'code'"),
    ("http://127.0.0.1:8787/callback?code=CODE&state=someone-elses", "begun here"),
])
def test_a_wrong_address_is_refused(tmp_path, web, pasted, says):
    client = Yoto("client", tmp_path / "yoto.json", send=web)
    client.login_url()
    with pytest.raises(YotoError, match=says):
        client.finish_login(pasted)
    assert not client.signed_in


def test_a_playlist_is_created_then_left_alone_then_updated(signed_in, web):
    assert signed_in.publish("Belles", FEED_URL) == ("created", "NEW01")
    body = web.saved[0]
    assert body["title"] == "Belles Histoires" and "cardId" not in body
    assert body["metadata"]["cover"] == {"imageL": "https://yoto.test/cover"}
    assert body["metadata"]["media"]["duration"] == 400
    first, second = body["content"]["chapters"]
    assert (first["key"], first["overlayLabel"], first["title"]) == ("01", "1", "Deux")
    track = first["tracks"][0]
    assert (track["type"], track["format"], track["trackUrl"]) == ("stream", "mp3", "https://dropbox.test/2.mp3?rlkey=a&dl=1")
    assert (track["duration"], track["fileSize"]) == (300, 2000)
    assert first["display"]["icon16x16"].startswith("yoto:#icon") and track["display"] == first["display"]
    assert second["tracks"][0]["format"] == "aac"            # by its .m4a
    assert second["display"] != first["display"]             # no artwork of its own: the podcast's
    assert signed_in.playlist("Belles")["card_id"] == "NEW01" and signed_in.playlists() == ["Belles"]
    # A picture is the request's body, as it is.
    icon = next(c for c in web.calls if "/media/displayIcons/" in c[1])
    assert icon[3] == b"picture" and icon[2]["Content-Type"] == "image/png"

    assert signed_in.publish("Belles", FEED_URL) == ("unchanged", "NEW01")
    assert len(web.saved) == 1 and web.count("/media/") == 3  # a cover and two icons, once

    web.feed = FEED.replace("<title>Deux</title>", "<title>Trois</title>")
    assert signed_in.publish("Belles", FEED_URL) == ("updated", "NEW01")
    assert web.saved[1]["cardId"] == "NEW01"
    assert web.saved[1]["content"]["chapters"][0]["title"] == "Trois"


def test_an_existing_playlist_is_taken_over(signed_in, web):
    assert signed_in.publish("Belles", FEED_URL, "e7HgS") == ("updated", "e7HgS")
    assert web.saved[0]["cardId"] == "e7HgS"
    with pytest.raises(YotoError, match="five letters"):
        signed_in.publish("Belles", FEED_URL, "not an id")


def test_a_refused_picture_costs_the_picture_not_the_playlist(signed_in, web):
    web.refuse["/media/"] = 500
    assert signed_in.publish("Belles", FEED_URL)[0] == "created"
    assert "cover" not in web.saved[0]["metadata"]
    assert "display" not in web.saved[0]["content"]["chapters"][0]


def test_a_refused_playlist_is_not_remembered(signed_in, web):
    web.refuse[yoto.API + "/content"] = 403
    with pytest.raises(YotoError, match="HTTP 403"):
        signed_in.publish("Belles", FEED_URL)
    assert signed_in.playlist("Belles") is None


def test_a_feed_of_video_only_is_refused(signed_in, web):
    web.feed = FEED.replace('type="audio/mpeg"', 'type="video/mp4"').replace("1.m4a", "1.mp4\" type=\"video/mp4")
    with pytest.raises(YotoError, match="no audio"):
        signed_in.publish("Belles", FEED_URL)


def test_the_sign_in_renews_itself_and_keeps_the_new_token(signed_in, web, tmp_path):
    file = tmp_path / "yoto.json"
    data = json.loads(file.read_text())
    data["tokens"]["obtained"] = int(time.time()) - 20000
    file.write_text(json.dumps(data))

    signed_in.publish("Belles", FEED_URL)
    renewal = parse_qs(web.calls[[c[1] for c in web.calls].index(yoto.LOGIN + "/oauth/token", 1)][3].decode())
    assert renewal["grant_type"] == ["refresh_token"] and renewal["refresh_token"] == ["R1"]
    assert json.loads(file.read_text())["tokens"]["refresh_token"] == "R2"
    saved = next(c for c in web.calls if c[1] == yoto.API + "/content")
    assert saved[2]["Authorization"] == "Bearer A2"


def test_copies_of_the_episodes_are_uploaded_once_and_the_playlist_plays_them(signed_in, web, tmp_path):
    assert signed_in.publish("Belles", FEED_URL, upload=True) == ("created", "NEW01")
    assert signed_in.playlist("Belles")["upload"] is True
    track = web.saved[0]["content"]["chapters"][0]["tracks"][0]
    assert track["trackUrl"].startswith("yoto:#T") and track["type"] == "audio"
    assert (track["format"], track["duration"], track["fileSize"], track["channels"]) == ("opus", 301, 1234, "stereo")
    assert web.saved[0]["metadata"]["media"] == {"duration": 602, "fileSize": 2468, "readableFileSize": "0.0 MB"}
    puts = [c for c in web.calls if c[0] == "PUT"]
    assert len(puts) == 2 and all("Authorization" not in c[2] for c in puts)   # signed links, no sign-in
    assert puts[0][3].startswith(b"audio of ") and puts[0][2]["Content-Type"] == "audio/mpeg"

    # The next sync says nothing of how, and uploads nothing again.
    assert signed_in.publish("Belles", FEED_URL) == ("unchanged", "NEW01")
    assert len([c for c in web.calls if c[0] == "PUT"]) == 2

    # A new episode is the only one copied; one gone from the feed is forgotten.
    web.feed = FEED.replace("2.mp3", "3.mp3").replace("<title>Deux</title>", "<title>Trois</title>")
    assert signed_in.publish("Belles", FEED_URL) == ("updated", "NEW01")
    assert len([c for c in web.calls if c[0] == "PUT"]) == 3
    kept = json.loads((tmp_path / "yoto.json").read_text())["audio"]["Belles"]
    assert sorted(kept) == ["https://dropbox.test/1.m4a", "https://dropbox.test/3.mp3?rlkey=a&dl=1"]

    # And back to streaming, when asked.
    assert signed_in.publish("Belles", FEED_URL, upload=False) == ("updated", "NEW01")
    assert web.saved[-1]["content"]["chapters"][0]["tracks"][0]["type"] == "stream"
    assert signed_in.playlist("Belles")["upload"] is False


def test_an_episode_yoto_will_not_take_leaves_the_playlist_as_it_was(signed_in, web, tmp_path):
    signed_in.publish("Belles", FEED_URL)
    web.refuse["upload.test"] = 500
    with pytest.raises(YotoError, match="could not be sent"):
        signed_in.publish("Belles", FEED_URL, upload=True)
    assert len(web.saved) == 1 and signed_in.playlist("Belles")["upload"] is False


def test_a_file_yoto_has_already_is_not_sent_again(signed_in, web):
    signed_in.publish("Belles", FEED_URL, upload=True)
    # The same files under another podcast: Yoto hands out no link, and the copies are used.
    signed_in.publish("Autre", FEED_URL, upload=True)
    assert len([c for c in web.calls if c[0] == "PUT"]) == 2
    assert web.saved[-1]["content"]["chapters"] == web.saved[0]["content"]["chapters"]


ICON = '<dbp:icon xmlns:dbp="https://github.com/bertcoerver/db-podcast" href="https://dropbox.test/2.icon.png" width="16" height="16" hash="{}" />'


def test_an_episode_s_own_icon_is_sent_as_it_is_and_again_when_it_changes(signed_in, web):
    web.feed = FEED.replace("<title>Deux</title>", "<title>Deux</title>" + ICON.format("aaa"))
    signed_in.publish("Belles", FEED_URL)
    sent = [c[1] for c in web.calls if "/media/displayIcons/" in c[1]]
    # Its own icon pixel for pixel; the other episode's artwork is Yoto's to scale.
    assert [u.split("?")[1] for u in sent] == ["autoConvert=false", "autoConvert=true"]
    assert web.count("https://dropbox.test/2.png") == 0  # its artwork is not needed
    first = web.saved[0]["content"]["chapters"][0]["display"]

    assert signed_in.publish("Belles", FEED_URL) == ("unchanged", "NEW01")
    web.feed = web.feed.replace('hash="aaa"', 'hash="bbb"')   # the same URL, another picture
    assert signed_in.publish("Belles", FEED_URL) == ("updated", "NEW01")
    assert web.saved[1]["content"]["chapters"][0]["display"] != first


def test_an_icon_yoto_will_not_take_falls_back_on_the_artwork(signed_in, web):
    web.feed = FEED.replace("<title>Deux</title>", "<title>Deux</title>" + ICON.format("aaa"))
    web.refuse = {"autoConvert=false": 400}
    signed_in.publish("Belles", FEED_URL)
    assert web.count("https://dropbox.test/2.png") == 1
    assert web.saved[0]["content"]["chapters"][0]["display"]["icon16x16"].startswith("yoto:#icon")


def test_yoto_s_own_icons_are_listed_once_and_fetched_by_id(signed_in, web):
    assert signed_in.library() == [
        {"id": "RAIN", "title": "Rain cloud", "tags": ["weather"], "url": "https://yoto.test/icons/RAIN"},
        {"id": "CAT", "title": "", "tags": [], "url": "https://yoto.test/icons/CAT"},
    ]
    assert signed_in.library_icon("CAT") == b"png of CAT"
    assert web.count("/media/displayIcons/user/yoto") == 1
    with pytest.raises(YotoError, match="not one of Yoto's icons"):
        signed_in.library_icon("https://elsewhere.test/x")
