"""Tests for db_podcast.icons."""

import io

import pytest
from PIL import Image

from db_podcast import library
from db_podcast.icons import IconError, Icons, make, remote_name


def png(size, paint=lambda x, y: (x * 16 % 256, y * 16 % 256, 0, 255), mode="RGBA"):
    image = Image.new("RGBA", (size, size) if isinstance(size, int) else size)
    for x in range(image.width):
        for y in range(image.height):
            image.putpixel((x, y), paint(x, y))
    data = io.BytesIO()
    image.convert(mode).save(data, format="PNG")
    return data.getvalue()


def pixels(data):
    with Image.open(io.BytesIO(data)) as image:
        assert image.size == (16, 16) and image.mode == "RGBA" and image.format == "PNG"
        return image.tobytes()


def test_a_sixteen_by_sixteen_picture_keeps_its_pixels():
    source = png(16)
    assert pixels(make(source)) == pixels(source)
    # Without transparency it gets some, the same picture otherwise.
    assert pixels(make(png(16, mode="RGB"))) == pixels(source)


def test_pixel_art_saved_larger_gives_a_pixel_per_block():
    assert pixels(make(png(160, lambda x, y: ((x // 10) * 16, (y // 10) * 16, 0, 255)))) == pixels(png(16))


def test_any_other_picture_is_cropped_square_and_scaled_down():
    wide = make(png((300, 100), lambda x, y: (255, 0, 0, 255) if 100 <= x < 200 else (0, 0, 255, 255)))
    assert set(pixels(wide)[i:i + 4] for i in range(0, 1024, 4)) == {b"\xff\x00\x00\xff"}  # the middle


def test_what_is_no_picture_is_refused():
    with pytest.raises(IconError):
        make(b"not a picture")


@pytest.fixture
def show(tmp_path):
    folder = tmp_path / "library" / "show" / "s1"
    folder.mkdir(parents=True)
    (folder / "one.mp3").write_bytes(b"one")
    (folder / "one.png").write_bytes(png(64))
    (folder / "two.mp3").write_bytes(b"two")
    (podcast,) = library.scan(tmp_path / "library")
    return podcast, {e.audio.stem: e for e in podcast.episodes}, Icons(tmp_path / "icons")


def test_an_icon_is_kept_beside_the_choices_not_in_the_library(show, tmp_path):
    podcast, episodes, icons = show
    assert icons.given(podcast, episodes["one"]) is None
    icons.give(podcast, episodes["one"], png(32))
    assert icons.given(podcast, episodes["one"]) == tmp_path / "icons" / "show" / "s1" / "one.mp3.png"
    assert remote_name(podcast, episodes["one"]) == "show/s1/one.mp3.icon.png"
    assert sorted(p.name for p in (tmp_path / "library" / "show" / "s1").iterdir()) == ["one.mp3", "one.png", "two.mp3"]
    icons.take(podcast, episodes["one"])
    icons.take(podcast, episodes["one"])  # twice is fine
    assert icons.given(podcast, episodes["one"]) is None


def test_what_is_shown_is_the_icon_or_else_the_artwork_scaled_down(show):
    podcast, episodes, icons = show
    scaled = icons.shown(podcast, episodes["one"])
    assert pixels(scaled)
    # No artwork of its own: the podcast's, which borrowed the other episode's.
    assert icons.shown(podcast, episodes["two"]) == scaled
    icons.give(podcast, episodes["two"], png(16))
    assert pixels(icons.shown(podcast, episodes["two"])) == pixels(png(16))


def test_a_refused_picture_leaves_the_icon_as_it_was(show):
    podcast, episodes, icons = show
    icons.give(podcast, episodes["one"], png(16))
    with pytest.raises(IconError):
        icons.give(podcast, episodes["one"], b"nothing")
    assert pixels(icons.given(podcast, episodes["one"]).read_bytes()) == pixels(png(16))
