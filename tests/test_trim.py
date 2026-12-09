"""Tests for trimming episodes: the choices, the cutting (ffmpeg's), and the sync."""

import json
import logging
import shutil
import subprocess
import xml.etree.ElementTree as ET

import mutagen
import pytest

from db_podcast import cli, library, trim
from db_podcast.remote import content_hash
from db_podcast.selection import Selection
from db_podcast.sync import sync
from db_podcast.trim import Trim, Trimmer, clock, seconds
from db_podcast.yoto import Track, _stale
from db_podcast.yoto import parse_feed as yoto_feed

from .test_sync import FakeRemote

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")

ITUNES_DURATION = "{http://www.itunes.com/dtds/podcast-1.0.dtd}duration"


@pytest.mark.parametrize(
    ("value", "expected"),
    [("90", 90.0), ("1:30", 90.0), ("1:02:03", 3723.0), ("0:12.5", 12.5), (12.5, 12.5), (0, 0.0), (" 2:05 ", 125.0)],
)
def test_times_are_seconds_or_minutes_and_seconds(value, expected):
    assert seconds(value) == expected


@pytest.mark.parametrize("value", ["", "a", "1:75", "-5", "1:2:3:4", "1::2", True, -1, float("nan"), "90000"])
def test_a_time_that_is_none_is_refused(value):
    with pytest.raises(ValueError):
        seconds(value)


def test_seconds_are_shown_as_a_clock():
    assert [clock(n) for n in (0, 90, 3723, 12.5, 59.96)] == ["0:00", "1:30", "1:02:03", "0:12.5", "1:00"]
    assert str(Trim(90, 0)) == "1:30 off the start"
    assert str(Trim(90, 5)) == "1:30 off the start and 0:05 off the end"
    assert not Trim() and Trim(0, 1)
    assert str(Trim(90, 5, 2, 3)) == "1:30 off the start, 0:05 off the end, a 0:02 fade in and a 0:03 fade out"
    assert str(Trim(fade_out=3)) == "a 0:03 fade out" and Trim(fade_out=3)


@pytest.fixture
def show(tmp_path):
    """A library with one podcast of two episodes, ten seconds each when ffmpeg is here to make them."""
    folder = tmp_path / "library" / "show"
    folder.mkdir(parents=True)
    for name, month in (("first", 1), ("second", 2)):
        if shutil.which("ffmpeg"):
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
                 "-b:a", "32k", "-metadata", f"title={name}", str(folder / f"{name}.mp3")],
                check=True,
            )
        else:
            (folder / f"{name}.mp3").write_bytes(name.encode())
        (folder / f"{name}.json").write_text(json.dumps({"published": f"2026-0{month}-01T10:00:00+00:00"}))
    return tmp_path / "library"


def _chosen(show, tmp_path):
    (podcast,) = library.scan(show)
    selection = Selection(path=tmp_path / "selection.json")
    selection.set(podcast, published=True)
    return podcast, selection


def test_an_episode_follows_the_podcast_s_cut_unless_it_has_its_own(show, tmp_path):
    podcast, selection = _chosen(show, tmp_path)
    second, first = podcast.episodes
    assert selection.trim(podcast, first) == Trim()

    selection.set_trim(podcast, Trim(3, 1))
    selection.set_trim(podcast, Trim(), ["first.mp3", "not there.mp3"])
    selection.save()
    again = Selection.load(tmp_path / "selection.json")
    assert again.default_trim(podcast) == Trim(3, 1)
    assert again.trim(podcast, second) == Trim(3, 1) and again.own_trim(podcast, second) is None
    # Its own cut, which is none: it stays whole while the rest is trimmed.
    assert again.trim(podcast, first) == Trim() and again.own_trim(podcast, first) == Trim()
    assert again.podcasts["show"]["trims"] == {"first.mp3": {"start": 0.0, "end": 0.0, "fade_in": 0.0, "fade_out": 0.0}}
    # Trimming says nothing about what is published.
    assert again.published(podcast) and again.included(podcast, first)

    again.set_trim(podcast, None, ["first.mp3"])
    assert again.trim(podcast, first) == Trim(3, 1)
    again.set_trim(podcast, None)
    assert again.trim(podcast, first) == Trim() and "trim" not in again.podcasts["show"]

    # A fade alone is a cut to keep too, and a file from before there were fades has none.
    again.set_trim(podcast, Trim(fade_in=2, fade_out=1.5))
    again.save()
    assert Selection.load(tmp_path / "selection.json").trim(podcast, first) == Trim(0, 0, 2, 1.5)
    assert Selection({"podcasts": {"show": {"trim": {"start": 3, "end": 1}}}}).trim(podcast, first) == Trim(3, 1)


def test_a_cut_that_makes_no_sense_in_the_file_is_no_cut(show, tmp_path):
    podcast, _ = _chosen(show, tmp_path)
    selection = Selection({"podcasts": {"show": {"trim": {"start": "soon"}, "trims": {"first.mp3": {"start": -1}}}}})
    assert selection.trim(podcast, podcast.episodes[1]) == Trim()


@needs_ffmpeg
def test_a_trimmed_episode_goes_up_shorter_under_its_own_name(show, tmp_path):
    podcast, selection = _chosen(show, tmp_path)
    selection.set_trim(podcast, Trim(4, 1), ["first.mp3"])
    before = (show / "show" / "first.mp3").read_bytes()
    remote, feeds, cache = FakeRemote(), tmp_path / "feeds", tmp_path / "trimmed"

    (published,) = sync(show, remote, feed_dir=feeds, selection=selection, trimmer=Trimmer(cache))

    assert set(remote.files) == {"show/first.mp3", "show/second.mp3", "show/feed.xml"}
    (copy,) = cache.iterdir()
    assert remote.files["show/first.mp3"] == content_hash(copy)
    assert abs(mutagen.File(copy).info.length - 5) < 0.2
    assert mutagen.File(copy, easy=True)["title"] == ["first"]
    # The library's own file is as it was.
    assert (show / "show" / "first.mp3").read_bytes() == before
    # The feed says what is published: the shorter file.
    items = {i.findtext("title"): i for i in ET.parse(feeds / "show" / "feed.xml").getroot().iter("item")}
    assert items["first"].find("enclosure").get("length") == str(copy.stat().st_size)
    assert items["first"].findtext(ITUNES_DURATION) == "5"
    assert items["second"].findtext(ITUNES_DURATION) == "10"
    assert items["second"].find("enclosure").get("length") == str((show / "show" / "second.mp3").stat().st_size)

    # Nothing goes up twice — not even when the copy was lost and is made again.
    remote.uploads.clear()
    sync(show, remote, selection=selection, trimmer=Trimmer(cache))
    shutil.rmtree(cache)
    sync(show, remote, selection=selection, trimmer=Trimmer(cache))
    assert remote.uploads == []

    # Another cut is another file, under the same name; the copy of the old cut is cleared away.
    selection.set_trim(podcast, Trim(2, 0))
    selection.set_trim(podcast, None, ["first.mp3"])
    sync(show, remote, selection=selection, trimmer=Trimmer(cache))
    assert remote.uploads == ["show/second.mp3", "show/first.mp3", "show/feed.xml"]
    assert len(list(cache.iterdir())) == 2

    # And without a cut the episodes go up whole again.
    selection.set_trim(podcast, None)
    remote.uploads.clear()
    sync(show, remote, selection=selection, trimmer=Trimmer(cache))
    assert remote.uploads == ["show/second.mp3", "show/first.mp3", "show/feed.xml"]
    assert remote.files["show/first.mp3"] == content_hash(show / "show" / "first.mp3")
    assert list(cache.iterdir()) == []


@needs_ffmpeg
def test_a_trimmed_episode_can_fade_in_and_out(show, tmp_path):
    podcast, selection = _chosen(show, tmp_path)
    selection.set_trim(podcast, Trim(2, 2, 3, 2), ["first.mp3"])
    remote, feeds, cache = FakeRemote(), tmp_path / "feeds", tmp_path / "trimmed"
    sync(show, remote, feed_dir=feeds, selection=selection, trimmer=Trimmer(cache))

    (copy,) = cache.iterdir()
    assert abs(mutagen.File(copy).info.length - 6) < 0.2
    assert mutagen.File(copy, easy=True)["title"] == ["first"]
    # Encoded again, at the bitrate it had.
    assert mutagen.File(copy).info.bitrate == 32000
    # It comes up from silence over three seconds, and goes down to it over two.
    step, loud = trim.peaks(copy)
    at = lambda second: loud[round(second / step)]  # noqa: E731
    assert at(0.1) < 30 and 90 < at(1.5) < 170 and at(3.5) > 240 and 90 < at(5) < 170 and at(5.85) < 30
    # The feed says so: a fade changes what is in the file without changing its size.
    feed_file = feeds / "show" / "feed.xml"
    fades = {i.findtext("title"): i.find("{https://github.com/bertcoerver/db-podcast}fade") for i in ET.parse(feed_file).getroot().iter("item")}
    assert fades["first"].attrib == {"in": "3", "out": "2"} and fades["second"] is None
    assert [t.fade for t in yoto_feed(feed_file.read_bytes()).tracks] == ["", "3/2"]

    # The same fade again is the same bytes; another fade is another file, of the same size.
    size = copy.stat().st_size
    remote.uploads.clear()
    shutil.rmtree(cache)
    sync(show, remote, selection=selection, trimmer=Trimmer(cache))
    assert remote.uploads == []
    selection.set_trim(podcast, Trim(2, 2, 1, 2), ["first.mp3"])
    sync(show, remote, selection=selection, trimmer=Trimmer(cache))
    assert remote.uploads == ["show/first.mp3", "show/feed.xml"]
    (copy,) = cache.iterdir()
    assert copy.stat().st_size == size

    # A fade longer than what is left is as long as that.
    made = Trimmer(cache).cut(show / "show" / "first.mp3", Trim(4, 4, 30, 0))
    assert made.duration == 2 and made.fade_in == pytest.approx(2, abs=0.1) and made.fade_out == 0


@needs_ffmpeg
def test_the_waveform_is_how_loud_an_episode_is_along_its_length(show, tmp_path, monkeypatch):
    step, loud = trim.peaks(show / "show" / "first.mp3")
    assert step == 0.1 and abs(len(loud) - 100) <= 2
    assert max(loud) == 255 and min(loud[1:-1]) > 200  # a tone, as loud all the way
    # A very long episode gets no more peaks than a shorter one, each of more seconds.
    monkeypatch.setattr(trim, "PEAKS_MAX", 20)
    step, loud = trim.peaks(show / "show" / "first.mp3")
    assert step == pytest.approx(0.5, abs=0.01) and abs(len(loud) - 20) <= 1
    # What is no audio has no waveform.
    (tmp_path / "noise.mp3").write_bytes(b"not audio")
    assert trim.peaks(tmp_path / "noise.mp3") is None
    monkeypatch.setattr(trim, "FFMPEG", "no-such-ffmpeg")
    with pytest.raises(trim.TrimError, match="ffmpeg"):
        trim.peaks(show / "show" / "first.mp3")


@needs_ffmpeg
def test_a_cut_longer_than_the_episode_leaves_it_whole(show, tmp_path, caplog):
    podcast, selection = _chosen(show, tmp_path)
    selection.set_trim(podcast, Trim(8, 3))
    remote = FakeRemote()
    with caplog.at_level(logging.WARNING):
        sync(show, remote, feed_dir=tmp_path / "feeds", selection=selection, trimmer=Trimmer(tmp_path / "trimmed"))
    assert "Not trimming first.mp3" in caplog.text
    durations = [i.findtext(ITUNES_DURATION) for i in ET.parse(tmp_path / "feeds" / "show" / "feed.xml").getroot().iter("item")]
    assert durations == ["10", "10"]


@needs_ffmpeg
def test_a_dry_run_trims_nothing(show, tmp_path, caplog):
    podcast, selection = _chosen(show, tmp_path)
    selection.set_trim(podcast, Trim(4, 0), ["first.mp3"])
    remote, cache = FakeRemote(), tmp_path / "trimmed"
    with caplog.at_level(logging.INFO):
        sync(show, remote, dry_run=True, selection=selection, trimmer=Trimmer(cache))
    assert "Would trim and upload show/first.mp3" in caplog.text
    assert "Would upload show/second.mp3" in caplog.text
    assert not cache.exists() and remote.uploads == []


def test_without_ffmpeg_a_sync_that_has_to_trim_says_so(show, tmp_path, monkeypatch):
    if not shutil.which("ffmpeg"):
        pytest.skip("the episodes here are not audio without ffmpeg to make them")
    podcast, selection = _chosen(show, tmp_path)
    selection.set_trim(podcast, Trim(4, 0))
    monkeypatch.setattr(trim, "FFMPEG", "no-such-ffmpeg")
    with pytest.raises(trim.TrimError, match="ffmpeg"):
        sync(show, FakeRemote(), selection=selection, trimmer=Trimmer(tmp_path / "trimmed"))


def test_trimming_from_the_command_line(show, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("DB_PODCAST_SELECTION", str(tmp_path / "selection.json"))
    monkeypatch.chdir(tmp_path)
    run = lambda *args: cli.main(["--library", str(show), "trim", "show", *args])  # noqa: E731

    assert run("--start", "1:30", "--end", "5") == 0
    assert run("--start", "0", "--episode", "FIRST*") == 0
    saved = json.loads((tmp_path / "selection.json").read_text())["podcasts"]["show"]
    assert saved["trim"] == {"start": 90.0, "end": 5.0, "fade_in": 0.0, "fade_out": 0.0}
    assert saved["trims"] == {"first.mp3": {"start": 0.0, "end": 0.0, "fade_in": 0.0, "fade_out": 0.0}}
    assert run("--start", "1:30", "--fade-in", "2", "--fade-out", "0:03.5") == 0
    saved = json.loads((tmp_path / "selection.json").read_text())["podcasts"]["show"]
    assert saved["trim"] == {"start": 90.0, "end": 0.0, "fade_in": 2.0, "fade_out": 3.5}
    assert run("--start", "1:30", "--end", "5") == 0

    with caplog.at_level(logging.INFO):
        assert run() == 0
    assert "1:30 off the start and 0:05 off the end for every episode" in caplog.text
    assert "first.mp3  no trim (its own)" in caplog.text

    assert run("--clear", "--episode", "first.mp3") == 0
    assert run("--clear") == 0
    saved = json.loads((tmp_path / "selection.json").read_text())["podcasts"]["show"]
    assert "trim" not in saved and "trims" not in saved
    # An episode that is not there, and a cut that is taken away and given at once.
    assert run("--start", "5", "--episode", "third.mp3") == 1
    assert run("--clear", "--start", "5") == 1
    assert run("--clear", "--fade-in", "5") == 1


def test_yoto_s_copy_of_an_episode_trimmed_since_is_made_again():
    track = Track(title="Ep", url="https://x/ep.mp3", size=500, duration=100)
    assert _stale(None, track)
    assert not _stale({"sha": "a", "of": 500}, track)
    assert _stale({"sha": "a", "of": 800}, track)
    # A copy from before sizes were written down goes by its length, once.
    old = {"sha": "a", "duration": 190}
    assert _stale(old, track) and "of" not in old
    old = {"sha": "a", "duration": 101}
    assert not _stale(old, track) and old["of"] == 500
    # A fade changes the episode and not its size.
    faded = Track(title="Ep", url="https://x/ep.mp3", size=500, duration=100, fade="2/0")
    assert _stale({"sha": "a", "of": 500}, faded) and _stale({"sha": "a", "of": 500, "fade": "1/0"}, faded)
    assert not _stale({"sha": "a", "of": 500, "fade": "2/0"}, faded)
    assert _stale({"sha": "a", "of": 500, "fade": "2/0"}, track)
