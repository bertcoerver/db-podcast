"""Build the RSS feed a podcast app subscribes to."""

import uuid
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urlsplit

from db_podcast.library import Podcast

ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ATOM = "http://www.w3.org/2005/Atom"
PODCAST = "https://podcastindex.org/namespace/1.0"
# db-podcast's own, for what no other namespace has a word for. An app that does
# not know it skips it.
DBP = "https://github.com/bertcoerver/db-podcast"

ET.register_namespace("itunes", ITUNES)
ET.register_namespace("atom", ATOM)
ET.register_namespace("podcast", PODCAST)
ET.register_namespace("dbp", DBP)

# Apple's top-level categories, the ones a feed may name on their own.
CATEGORIES = (
    "Arts", "Business", "Comedy", "Education", "Fiction", "Government", "Health & Fitness",
    "History", "Kids & Family", "Leisure", "Music", "News", "Religion & Spirituality",
    "Science", "Society & Culture", "Sports", "Technology", "True Crime", "TV & Film",
)
DEFAULT_CATEGORY = "Leisure"

# The Podcast Index's namespace for podcast:guid, a UUIDv5 of the feed's URL.
GUID_NAMESPACE = uuid.UUID("ead4c236-bf58-58c6-a2c6-a6b28d128cb6")


def build(
    podcast: Podcast,
    urls: Mapping[Path, str],
    feed_url: str | None = None,
    owner_email: str | None = None,
    icons: Mapping[Path, tuple[str, str]] | None = None,
    cuts: Mapping[Path, tuple[int, int, float, float]] | None = None,
) -> bytes:
    """Return the feed of ``podcast`` as XML.

    The result depends only on the arguments (it carries no "generated at"
    time), so an unchanged podcast gives a byte-for-byte unchanged feed and
    nothing has to be uploaded again.

    Parameters
    ----------
    podcast
        The podcast, as read from the library.
    urls
        The public URL of each file in ``podcast.files``.
    feed_url
        The public URL of the feed itself, once it has one.
    owner_email
        The address to name as the feed's owner, if any. Apple asks for one,
        and it is public to whoever has the feed.
    icons
        For each episode given a 16×16 icon, by its audio file: the icon's
        public URL, and a name for its content that changes when it does (the
        URL stays the same). They go in the feed as ``<dbp:icon>``.
    cuts
        For each episode that is published trimmed, by its audio file: the
        size in bytes and the duration in seconds of what is published, which
        are not the library file's, and the seconds it fades in and out over.
        A fade goes in the feed as ``<dbp:fade>``: it changes what is in the
        file without changing its size.

    Returns
    -------
    bytes
        The UTF-8 encoded XML document.
    """
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")

    _add(channel, "title", podcast.title)
    link = podcast.link or feed_url
    if link:
        _add(channel, "link", link)
    _add(channel, "description", podcast.description)
    _add(channel, "language", podcast.language)
    if podcast.episodes:
        _add(channel, "lastBuildDate", format_datetime(podcast.episodes[0].published))
    _add(channel, "generator", "db-podcast")
    if podcast.cover:
        image = ET.SubElement(channel, "image")
        _add(image, "url", urls[podcast.cover])
        _add(image, "title", podcast.title)
        if link:
            _add(image, "link", link)
    if feed_url:
        ET.SubElement(
            channel, _atom("link"), href=feed_url, rel="self", type="application/rss+xml"
        )
    _add(channel, _itunes("author"), podcast.author)
    owner = ET.SubElement(channel, _itunes("owner"))
    _add(owner, _itunes("name"), podcast.author)
    if owner_email:
        _add(owner, _itunes("email"), owner_email)
    category = podcast.category if podcast.category in CATEGORIES else DEFAULT_CATEGORY
    ET.SubElement(channel, _itunes("category"), text=category)
    _add(channel, _itunes("type"), "episodic")
    _add(channel, _itunes("explicit"), "true" if podcast.explicit else "false")
    # A feed for the household: keep it out of the podcast directories, and
    # tell the ones that would copy it elsewhere not to.
    _add(channel, _itunes("block"), "yes")
    locked = _add(channel, _podcast("locked"), "yes")
    if owner_email:
        locked.set("owner", owner_email)
    if feed_url:
        _add(channel, _podcast("guid"), str(feed_guid(feed_url)))
    if podcast.cover:
        ET.SubElement(channel, _itunes("image"), href=urls[podcast.cover])

    for episode in podcast.episodes:
        if cuts and episode.audio in cuts:
            size, duration, fade_in, fade_out = cuts[episode.audio]
        else:
            size, duration, fade_in, fade_out = episode.audio.stat().st_size, episode.duration, 0, 0
        item = ET.SubElement(channel, "item")
        _add(item, "title", episode.title)
        _add(item, "description", episode.description)
        # The file's place in the library, not its URL: Dropbox may hand out a
        # new URL one day, and that should not make every episode look new.
        guid = _add(item, "guid", f"{podcast.name}/{episode.audio.name}")
        guid.set("isPermaLink", "false")
        _add(item, "pubDate", format_datetime(episode.published))
        ET.SubElement(
            item,
            "enclosure",
            url=urls[episode.audio],
            length=str(size),
            type=episode.mime_type,
        )
        if duration is not None:
            _add(item, _itunes("duration"), str(duration))
        _add(item, _itunes("episodeType"), "full")
        if episode.number is not None:
            _add(item, _itunes("episode"), str(episode.number))
        if episode.cover:
            ET.SubElement(item, _itunes("image"), href=urls[episode.cover])
        if icons and episode.audio in icons:
            href, content = icons[episode.audio]
            ET.SubElement(item, f"{{{DBP}}}icon", href=href, width="16", height="16", hash=content)
        if fade_in or fade_out:
            ET.SubElement(item, f"{{{DBP}}}fade", {"in": f"{fade_in:g}", "out": f"{fade_out:g}"})

    ET.indent(rss, space="  ")
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True) + b"\n"


def _add(parent: ET.Element, tag: str, text: str) -> ET.Element:
    element = ET.SubElement(parent, tag)
    element.text = text
    return element


def _itunes(tag: str) -> str:
    return f"{{{ITUNES}}}{tag}"


def _atom(tag: str) -> str:
    return f"{{{ATOM}}}{tag}"


def _podcast(tag: str) -> str:
    return f"{{{PODCAST}}}{tag}"


def feed_guid(feed_url: str) -> uuid.UUID:
    """The Podcast Index's podcast:guid for a feed: its URL without the scheme."""
    parts = urlsplit(feed_url)
    bare = feed_url[len(parts.scheme) + 3:] if parts.scheme else feed_url
    return uuid.uuid5(GUID_NAMESPACE, bare.rstrip("/"))
