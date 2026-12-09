"""A published podcast as a playlist on a Yoto player.

Yoto's developer API (https://yoto.dev/) can hold a "make your own" playlist
whose tracks are streamed from web addresses. A published podcast already has
one for every episode — its files in Dropbox — so its playlist is just its
feed, retold: one chapter per episode, the podcast's artwork as the cover, and
each episode's artwork as the 16×16 icon the player shows. Nothing is copied
to Yoto but those pictures, and the player needs Wi-Fi to play.

A playlist can instead hold *copies* of the episodes (``upload``): each one is
fetched from Dropbox, sent to Yoto and transcoded there, once, which takes
about half a minute an episode. The card then no longer leans on Dropbox's
links, at the price of a second copy of the audio, in Yoto's keeping.

The playlist is made from the *published feed*, fetched the way a podcast app
would, so it can never name a file Dropbox does not serve. It is created once
(:meth:`Yoto.publish`), and overwritten after every sync from then on. Linking
it to a card is done once in Yoto's app or on the player; the API cannot.

Signing in is OAuth with PKCE, as Yoto asks of apps without a secret, and its
answer comes back to ``http://127.0.0.1:8787/callback`` — an address of the
computer the *browser* is on, where nothing listens, least of all when
db-podcast runs as a Home Assistant add-on. So the GUI asks for that address
to be pasted back (:meth:`Yoto.finish_login`), like the code ``db-podcast
auth`` asks for. It is needed once: the sign-in renews itself.

What is remembered — the sign-in, which podcast became which playlist, and the
pictures already uploaded — is in :data:`STATE_ENV`'s file, private to its
owner.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from db_podcast import __version__

logger = logging.getLogger("db_podcast")

CLIENT_ID_ENV = "DB_PODCAST_YOTO_CLIENT_ID"
STATE_ENV = "DB_PODCAST_YOTO"
DEFAULT_STATE = "~/.config/db-podcast/yoto.json"

LOGIN = "https://login.yotoplay.com"
API = "https://api.yotoplay.com"
# Registered with the app on dashboard.yoto.dev; Yoto refuses any other.
REDIRECT = "http://127.0.0.1:8787/callback"
# user:content:manage: create and overwrite playlists, upload covers and icons.
SCOPE = "user:content:manage offline_access"

TITLE_MAX = 140  # Yoto's limit on a playlist's title
TRANSCODE_WAIT = 600  # seconds to give Yoto to transcode one episode
TRANSCODE_EVERY = 3
TRIM_SEEN = 3  # seconds a copy may differ from the feed before it counts as another cut
LIBRARY_KEPT = 3600  # seconds Yoto's list of its own icons is good for
CARD_ID = re.compile(r"^[A-Za-z0-9]{5}$")
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
DBP = "{https://github.com/bertcoerver/db-podcast}"
FORMATS = {
    "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "aac", "audio/aac": "aac",
    "audio/x-m4a": "aac", "audio/m4a": "aac", "audio/ogg": "ogg", "audio/opus": "opus",
    "audio/flac": "flac", "audio/wav": "wav", "audio/x-wav": "wav",
}
EXTENSIONS = {"mp3": "mp3", "m4a": "aac", "aac": "aac", "ogg": "ogg", "opus": "opus", "flac": "flac", "wav": "wav"}


class YotoError(Exception):
    """Yoto, or the feed on its way there, said no; the message says what."""


@dataclass
class Response:
    status: int
    body: bytes
    content_type: str = ""


def send(method: str, url: str, headers: dict | None = None, data: bytes | None = None) -> Response:
    """One request. An HTTP error status is handed back, not raised."""
    headers = {"User-Agent": f"db-podcast/{__version__}", **(headers or {})}
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return Response(response.status, response.read(), response.headers.get("Content-Type", ""))
    except urllib.error.HTTPError as exc:
        return Response(exc.code, exc.read(), exc.headers.get("Content-Type", ""))
    except (urllib.error.URLError, OSError) as exc:
        raise YotoError(f"Could not reach {urllib.parse.urlsplit(url).netloc}: {exc}") from exc


# ---- the feed, as a playlist ---------------------------------------------------


@dataclass
class Track:
    """An episode of the published feed."""

    title: str
    url: str
    mime: str = ""
    size: int = 0
    duration: int = 0
    image: str = ""
    guid: str = ""
    """What the feed calls the episode; the same for as long as it is published."""
    icon: str = ""
    """The 16×16 picture the episode was given, if the feed has one."""
    icon_hash: str = ""
    """What is in it: the picture can change under the same URL."""
    fade: str = ""
    """The seconds the episode fades in and out over, when it does: ``in/out``."""

    @property
    def icon_key(self) -> str:
        """What the icon Yoto was sent for this episode is remembered under."""
        return f"{self.icon}#{self.icon_hash}" if self.icon else ""


@dataclass
class Feed:
    title: str
    description: str
    author: str
    image: str
    tracks: list[Track]


def _text(node, tag: str) -> str:
    child = node.find(tag)
    return (child.text or "").strip() if child is not None else ""


def _number(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _seconds(value: str) -> int:
    """``325``, ``5:25`` or ``0:05:25``."""
    total = 0
    for part in (value or "").strip().split(":"):
        total = total * 60 + _number(part)
    return total


def _image(node) -> str:
    itunes = node.find(ITUNES + "image")
    if itunes is not None and itunes.get("href"):
        return itunes.get("href")
    return _text(node, "image/url")


def parse_feed(xml: bytes) -> Feed:
    """The feed's episodes in its own order — newest first, as db-podcast writes it.

    Video has no place on a Yoto player and is left out.
    """
    try:
        channel = ET.fromstring(xml).find("channel")
    except ET.ParseError as exc:
        raise YotoError(f"The published feed is not XML: {exc}") from exc
    if channel is None:
        raise YotoError("The published feed has no <channel>.")
    tracks = []
    for item in channel.findall("item"):
        enclosure = item.find("enclosure")
        if enclosure is None or not enclosure.get("url"):
            continue
        mime = (enclosure.get("type") or "").lower()
        if mime and not mime.startswith("audio/"):
            continue
        icon = item.find(DBP + "icon")
        fade = item.find(DBP + "fade")
        tracks.append(Track(
            title=_text(item, "title") or "Untitled",
            url=enclosure.get("url"),
            mime=mime,
            size=_number(enclosure.get("length")),
            duration=_seconds(_text(item, ITUNES + "duration")),
            image=_image(item),
            guid=_text(item, "guid") or enclosure.get("url"),
            icon=(icon.get("href") or "") if icon is not None else "",
            icon_hash=(icon.get("hash") or "") if icon is not None else "",
            fade=f"{fade.get('in') or 0}/{fade.get('out') or 0}" if fade is not None else "",
        ))
    return Feed(
        title=_text(channel, "title"),
        description=_text(channel, "description"),
        author=_text(channel, ITUNES + "author"),
        image=_image(channel),
        tracks=tracks,
    )


def _format(track: Track) -> str:
    if track.mime in FORMATS:
        return FORMATS[track.mime]
    extension = track.url.split("?")[0].rsplit(".", 1)[-1].lower()
    return EXTENSIONS.get(extension, "mp3")


def build(feed: Feed, *, icons: dict[str, str] | None = None, cover: str | None = None,
          card_id: str | None = None, audio: dict[str, dict] | None = None) -> dict:
    """The body of ``POST /content``: a chapter per episode, a track per chapter.

    ``icons`` maps a picture's URL to the id Yoto gave its 16×16 copy; an
    episode given an icon of its own shows that, under :attr:`Track.icon_key`,
    and any other its artwork. The
    shape is the one in https://yoto.dev/myo/uploading-to-cards/, with the
    streaming track of https://yoto.dev/myo/streaming-tracks/ — which Yoto
    accepted, and its app played, on 4 December 2026.

    ``audio`` maps an episode's guid to what Yoto said of its copy of it (see
    :meth:`Yoto._upload`); an episode in it plays from that copy, any other
    is streamed.
    """
    icons = icons or {}
    audio = audio or {}
    chapters = []
    for number, track in enumerate(feed.tracks, start=1):
        chapter = {"key": f"{number:02d}", "title": track.title, "overlayLabel": str(number)}
        entry = {"key": "01", "title": track.title, "overlayLabel": str(number)}
        copy = audio.get(track.guid)
        if copy:
            entry.update({"trackUrl": "yoto:#" + copy["sha"], "type": "audio", "format": copy.get("format") or "opus",
                          "duration": copy.get("duration") or track.duration,
                          "fileSize": copy.get("size") or track.size})
            if copy.get("channels"):
                entry["channels"] = copy["channels"]
        else:
            entry.update({"trackUrl": track.url, "type": "stream", "format": _format(track),
                          "duration": track.duration, "fileSize": track.size})
        icon = icons.get(track.icon_key) or icons.get(track.image or feed.image)
        if icon:
            chapter["display"] = {"icon16x16": "yoto:#" + icon}
            entry["display"] = {"icon16x16": "yoto:#" + icon}
        chapter["tracks"] = [entry]
        chapters.append(chapter)
    size = sum(c["tracks"][0]["fileSize"] for c in chapters)
    metadata: dict = {"media": {
        "duration": sum(c["tracks"][0]["duration"] for c in chapters),
        "fileSize": size,
        "readableFileSize": f"{size / 1024 / 1024:.1f} MB",
    }}
    if feed.description:
        metadata["description"] = feed.description
    if feed.author:
        metadata["author"] = feed.author
    if cover:
        metadata["cover"] = {"imageL": cover}
    body = {"title": (feed.title or "Podcast")[:TITLE_MAX], "content": {"chapters": chapters}, "metadata": metadata}
    if card_id:
        body["cardId"] = card_id
    return body


def _digest(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


# ---- Yoto ----------------------------------------------------------------------


class Yoto:
    """The sign-in, the playlists made so far, and the calls that make them."""

    def __init__(self, client_id: str | None, state_file: str | Path = DEFAULT_STATE, *, send=send) -> None:
        self.client_id = (client_id or "").strip()
        self.state_file = Path(os.path.expanduser(str(state_file)))
        self.send = send
        self.sleep = time.sleep
        self._lock = threading.RLock()
        self._library: tuple[float, list[dict]] | None = None
        self._pending: dict[str, str] = {}  # state -> verifier, of sign-ins begun

    @classmethod
    def from_env(cls) -> "Yoto":
        return cls(os.environ.get(CLIENT_ID_ENV), os.environ.get(STATE_ENV, "").strip() or DEFAULT_STATE)

    # what is remembered

    def _load(self) -> dict:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        for section in ("tokens", "playlists", "covers", "icons", "audio"):
            if not isinstance(data.get(section), dict):
                data[section] = {}
        return data

    def _save(self, data: dict) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        # Private from the start: the sign-in in it is access to a Yoto account.
        descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        tmp.replace(self.state_file)

    @property
    def configured(self) -> bool:
        return bool(self.client_id)

    @property
    def signed_in(self) -> bool:
        return self.configured and bool(self._load()["tokens"].get("refresh_token"))

    def status(self) -> dict:
        return {"configured": self.configured, "signed_in": self.signed_in}

    def playlist(self, name: str) -> dict | None:
        """Podcast ``name``'s playlist, if it has one: its id, when it was last sent, and
        whether it holds copies of the episodes (``upload``) or streams them."""
        entry = self._load()["playlists"].get(name)
        if not entry:
            return None
        return {"card_id": entry.get("card_id"), "updated": entry.get("updated"), "upload": bool(entry.get("upload"))}

    def playlists(self) -> list[str]:
        """The podcasts that have a playlist."""
        return sorted(self._load()["playlists"])

    # signing in

    def _need_client(self) -> None:
        if not self.configured:
            raise YotoError(f"{CLIENT_ID_ENV} is not set: the client ID of your app on dashboard.yoto.dev.")

    def login_url(self) -> str:
        """The page to sign in on; its answer goes to :meth:`finish_login`."""
        self._need_client()
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        with self._lock:
            self._pending = {state: verifier}  # one sign-in at a time
        return LOGIN + "/authorize?" + urllib.parse.urlencode({
            "audience": API, "response_type": "code", "client_id": self.client_id,
            "redirect_uri": REDIRECT, "scope": SCOPE, "code_challenge": challenge,
            "code_challenge_method": "S256", "state": state,
        })

    def finish_login(self, pasted: str) -> None:
        """Take the address the browser was sent to after signing in, and sign in with it."""
        self._need_client()
        pasted = (pasted or "").strip()
        query = urllib.parse.urlsplit(pasted).query if "?" in pasted else pasted
        answer = {key: values[0] for key, values in urllib.parse.parse_qs(query).items()}
        if "error" in answer:
            raise YotoError(f"Yoto refused the sign-in: {answer.get('error_description') or answer['error']}")
        if not answer.get("code"):
            raise YotoError("That is not the address Yoto sends you to: it has no 'code' in it. "
                            "Copy the whole address, starting with http://127.0.0.1:8787/callback?")
        with self._lock:
            verifier = self._pending.pop(answer.get("state", ""), None)
        if verifier is None:
            raise YotoError("That address is not the answer to the sign-in begun here. Start again from 'Sign in'.")
        tokens = self._token_request({
            "grant_type": "authorization_code", "client_id": self.client_id,
            "code_verifier": verifier, "code": answer["code"], "redirect_uri": REDIRECT,
        })
        if "user:content:manage" not in (tokens.get("scope") or SCOPE):
            raise YotoError("Yoto signed you in without 'user:content:manage'. "
                            "Enable that scope for your app on dashboard.yoto.dev and sign in again.")
        with self._lock:
            data = self._load()
            data["tokens"] = tokens
            self._save(data)
        logger.info("Signed in to Yoto.")

    def _token_request(self, fields: dict) -> dict:
        response = self.send("POST", LOGIN + "/oauth/token",
                             {"Content-Type": "application/x-www-form-urlencoded"},
                             urllib.parse.urlencode(fields).encode())
        if response.status != 200:
            raise YotoError(f"Yoto's sign-in failed (HTTP {response.status}): {_said(response)}")
        tokens = json.loads(response.body)
        tokens["obtained"] = int(time.time())
        return tokens

    def _token(self) -> str:
        with self._lock:
            data = self._load()
            tokens = data["tokens"]
            if tokens.get("access_token") and time.time() < tokens.get("obtained", 0) + tokens.get("expires_in", 0) - 120:
                return tokens["access_token"]
            if not tokens.get("refresh_token"):
                raise YotoError("Not signed in to Yoto. Sign in from the GUI's Overview.")
            try:
                fresh = self._token_request({"grant_type": "refresh_token", "client_id": self.client_id,
                                             "refresh_token": tokens["refresh_token"]})
            except YotoError as exc:
                raise YotoError(f"{exc} Sign in to Yoto again from the GUI's Overview.") from exc
            # Yoto's refresh tokens work once: keep the new one before anything else.
            fresh.setdefault("refresh_token", tokens["refresh_token"])
            data["tokens"] = fresh
            self._save(data)
            return fresh["access_token"]

    # the API

    def _call(self, method: str, path: str, *, data: bytes | None = None, content_type: str | None = None) -> dict:
        headers = {"Authorization": "Bearer " + self._token(), "Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        response = self.send(method, API + path, headers, data)
        if response.status >= 400:
            raise YotoError(f"Yoto refused {method} {path.split('?')[0]} (HTTP {response.status}): {_said(response)}")
        return json.loads(response.body) if response.body else {}

    def _fetch(self, url: str, what: str) -> Response:
        response = self.send("GET", url)
        if response.status != 200:
            raise YotoError(f"{what} could not be fetched (HTTP {response.status}).")
        return response

    def _cover(self, url: str, data: dict) -> str | None:
        if url and url not in data["covers"]:
            try:
                picture = self._fetch(url, "The artwork")
                answer = self._call("POST", "/media/coverImage/user/me/upload?autoconvert=true&coverType=default",
                                    data=picture.body, content_type=picture.content_type.split(";")[0] or "image/jpeg")
                data["covers"][url] = answer["coverImage"]["mediaUrl"]
            except (YotoError, KeyError) as exc:
                logger.warning("Yoto: no cover: %s", exc)
        return data["covers"].get(url)

    def _icon(self, url: str, data: dict, key: str | None = None) -> None:
        """Send Yoto the picture at ``url`` as an icon, unless it has it.

        ``key``: the picture is a 16×16 icon already, remembered under this
        and kept pixel for pixel; without it Yoto scales the picture down.
        """
        if not url or (key or url) in data["icons"]:
            return
        try:
            picture = self._fetch(url, "An episode's icon" if key else "An episode's artwork")
            # The picture is the body itself. Yoto's guide shows a multipart
            # form, which the API answers with "A binary image file is required".
            convert = "false" if key else "true"
            answer = self._call("POST", f"/media/displayIcons/user/me/upload?autoConvert={convert}",
                                data=picture.body,
                                content_type="image/png" if key else picture.content_type.split(";")[0] or "image/png")
            data["icons"][key or url] = answer["displayIcon"]["mediaId"]
        except (YotoError, KeyError) as exc:
            logger.warning("Yoto: no icon: %s", exc)

    def library(self) -> list[dict]:
        """Yoto's own 16×16 icons, the ones its app offers: ``id``, ``title``, ``tags``, ``url``.

        The URLs are open to anyone. Asked of Yoto once an hour at most.
        """
        kept = self._library
        if kept is None or time.monotonic() - kept[0] > LIBRARY_KEPT:
            answer = self._call("GET", "/media/displayIcons/user/yoto")
            found = answer.get("displayIcons") if isinstance(answer, dict) else None
            icons = [
                {"id": icon["mediaId"], "title": str(icon.get("title") or ""),
                 "tags": [str(tag) for tag in icon.get("publicTags") or []], "url": icon["url"]}
                for icon in found or []
                if isinstance(icon, dict) and isinstance(icon.get("mediaId"), str)
                and str(icon.get("url") or "").startswith("https://")
            ]
            kept = self._library = (time.monotonic(), icons)
        return kept[1]

    def library_icon(self, icon_id: str) -> bytes:
        """The picture of one of Yoto's own icons."""
        url = next((icon["url"] for icon in self.library() if icon["id"] == icon_id), None)
        if url is None:
            raise YotoError("That is not one of Yoto's icons.")
        return self._fetch(url, "Yoto's icon").body

    def _upload(self, track: Track) -> dict:
        """Give Yoto a copy of ``track``, wait for it to be transcoded, and say what came of it.

        As Yoto answered on 4 December 2026: it hands out a link to ``PUT`` the
        file to, or none when it has a file with this hash already; then says
        202 until the transcoding is done — to Opus, 27 seconds for 6 MB.
        """
        audio = self._fetch(track.url, f"'{track.title}'")
        name = urllib.parse.unquote(track.url.split("?")[0].rsplit("/", 1)[-1]) or "episode.mp3"
        query = urllib.parse.urlencode({"sha256": hashlib.sha256(audio.body).hexdigest(), "filename": name})
        upload = self._call("GET", "/media/transcode/audio/uploadUrl?" + query).get("upload") or {}
        if upload.get("uploadUrl"):
            # The link is signed: it takes the file as it is, and no sign-in.
            put = self.send("PUT", upload["uploadUrl"], {"Content-Type": track.mime or "audio/mpeg"}, audio.body)
            if put.status >= 400:
                raise YotoError(f"'{track.title}' could not be sent to Yoto (HTTP {put.status}).")
        if not upload.get("uploadId"):
            raise YotoError(f"Yoto gave '{track.title}' no upload to follow.")
        deadline = time.monotonic() + TRANSCODE_WAIT
        while True:
            answer = self._call("GET", f"/media/upload/{upload['uploadId']}/transcoded?loudnorm=false")
            transcode = answer.get("transcode") or {}
            if transcode.get("transcodedSha256"):
                info = transcode.get("transcodedInfo") or {}
                return {"sha": transcode["transcodedSha256"], "format": info.get("format"),
                        "duration": info.get("duration"), "size": info.get("fileSize"),
                        "channels": info.get("channels")}
            if time.monotonic() >= deadline:
                raise YotoError(f"Yoto did not finish transcoding '{track.title}' in {TRANSCODE_WAIT} seconds.")
            self.sleep(TRANSCODE_EVERY)

    def _copies(self, name: str, feed: Feed, data: dict) -> dict:
        """Yoto's copy of every episode of ``feed``, uploading the ones it has none of.

        Each is written down as soon as it is there, so that a run cut short
        does not upload it again; copies of episodes no longer in the feed are
        forgotten (Yoto keeps the files; there is no call to delete them).
        """
        copies = data["audio"].setdefault(name, {})
        missing = [t for t in feed.tracks if _stale(copies.get(t.guid), t)]
        for number, track in enumerate(missing, start=1):
            logger.info("%s: copying '%s' to Yoto (%d of %d)…", name, track.title, number, len(missing))
            copies[track.guid] = {**self._upload(track), "of": track.size, **({"fade": track.fade} if track.fade else {})}
            self._remember(data)
        wanted = {t.guid for t in feed.tracks}
        data["audio"][name] = {guid: copy for guid, copy in copies.items() if guid in wanted}
        return data["audio"][name]

    def _remember(self, data: dict) -> None:
        """Save ``data``, all but its sign-in: that may have been renewed since it was read.

        A renewed sign-in replaces the one before it, which Yoto takes only
        once; writing the old one back would sign db-podcast out.
        """
        data["tokens"] = self._load()["tokens"]
        self._save(data)

    def publish(self, name: str, feed_url: str, card_id: str | None = None,
                upload: bool | None = None) -> tuple[str, str]:
        """Make podcast ``name``'s playlist from its published feed, or bring it up to date.

        ``card_id`` adopts a playlist that exists already instead of making a
        new one. ``upload`` says whether the playlist holds copies of the
        episodes or streams them from Dropbox; ``None`` is as it was, and
        streaming for a new one. Returns what happened — ``created``,
        ``updated`` or ``unchanged`` — and the playlist's id. A picture Yoto
        will not take costs the cover or an icon, not the playlist; an episode
        it will not take, when copying, leaves the playlist as it was.
        """
        if card_id and not CARD_ID.match(card_id):
            raise YotoError(f"{card_id!r} is not a playlist ID: those are five letters and digits.")
        feed = parse_feed(self._fetch(feed_url, f"{name}'s feed").body)
        if not feed.tracks:
            raise YotoError(f"{name}'s feed has no audio in it; a Yoto player plays nothing else.")
        with self._lock:
            data = self._load()
            known = data["playlists"].get(name) or {}
            card_id = card_id or known.get("card_id")
            upload = bool(known.get("upload")) if upload is None else upload
            copies = self._copies(name, feed, data) if upload else None
            cover = self._cover(feed.image, data)
            for track in feed.tracks:
                if track.icon:
                    self._icon(track.icon, data, track.icon_key)
                if track.icon_key not in data["icons"]:  # none given, or Yoto would not take it
                    self._icon(track.image or feed.image, data)
            body = build(feed, icons=data["icons"], cover=cover, card_id=card_id, audio=copies)
            digest = _digest(body)
            if card_id and known.get("card_id") == card_id and known.get("digest") == digest:
                self._remember(data)
                return "unchanged", card_id
            answer = self._call("POST", "/content", data=json.dumps(body).encode(), content_type="application/json")
            card = answer.get("card", answer)
            new_id = card.get("cardId") or card_id
            if not new_id:
                raise YotoError("Yoto took the playlist but did not say what it is called.")
            data["playlists"][name] = {
                "card_id": new_id,
                # As the next sync will work it out: with the id in the body.
                "digest": _digest({**body, "cardId": new_id}),
                "updated": datetime.now().astimezone().isoformat(timespec="seconds"),
                "upload": upload,
            }
            self._remember(data)
            return ("updated" if card_id else "created"), new_id


def _stale(copy: dict | None, track: Track) -> bool:
    """Whether Yoto's ``copy`` is not of ``track`` as the feed has it now.

    An episode keeps its name when it is trimmed, or trimmed differently, but
    not its size, so a copy remembers the size of what it was made of (``of``).
    A copy from before that was written down goes by its length instead, once:
    it then gets the size written down. A fade can change without the size
    changing, so a copy of an episode that fades remembers its fade too.
    """
    if not copy:
        return True
    if copy.get("fade", "") != track.fade:
        return True
    if "of" not in copy:
        length = copy.get("duration")
        known = isinstance(length, (int, float)) and length > 0 and track.duration > 0
        if known and abs(length - track.duration) > TRIM_SEEN:
            return True
        copy["of"] = track.size
        return False
    return bool(track.size) and copy["of"] != track.size


def _said(response: Response) -> str:
    return response.body.decode("utf-8", "replace")[:300]
