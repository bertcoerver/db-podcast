"""The 16×16 picture of an episode, as a Yoto player's display shows it.

An episode's artwork is far too detailed for 256 pixels, and scaled down it is
mostly mush. So an episode can be given a picture drawn for that size instead.
Those are db-podcast's own files, kept beside its choices: the library is only
read. An episode without one shows its artwork scaled down, as before.
"""

import hashlib
import io
from pathlib import Path

from PIL import Image

from db_podcast.library import Episode, Podcast

SIZE = 16
# What an episode's icon is called in Dropbox: its audio file's name, and this.
SUFFIX = ".icon.png"


class IconError(ValueError):
    """Raised when what was handed in cannot be made an icon."""


def make(source: bytes) -> bytes:
    """Return ``source``, any picture, as a 16×16 PNG with transparency.

    A picture of that size already keeps its pixels. So does pixel art saved
    larger, each pixel a block: one pixel is taken from every block. Anything
    else is cropped to a square around its middle and scaled down.
    """
    try:
        with Image.open(io.BytesIO(source)) as opened:
            image = opened.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise IconError(f"That is not a picture db-podcast can read: {error}") from error
    width, height = image.size
    if width != height:
        side = min(width, height)
        left, top = (width - side) // 2, (height - side) // 2
        image = image.crop((left, top, left + side, top + side))
    if image.width != SIZE:
        small = image.resize((SIZE, SIZE), Image.Resampling.NEAREST)
        blocks = image.width % SIZE == 0 and (
            small.resize(image.size, Image.Resampling.NEAREST).tobytes() == image.tobytes()
        )
        image = small if blocks else image.resize((SIZE, SIZE), Image.Resampling.LANCZOS)
    data = io.BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


def digest(path: Path) -> str:
    """A short name for what is in ``path``, which changes when the picture does."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def remote_name(podcast: Podcast, episode: Episode) -> str:
    """Where an episode's icon goes in Dropbox: beside its audio."""
    return f"{podcast.name}/{episode.audio.relative_to(podcast.folder).as_posix()}{SUFFIX}"


class Icons:
    """The icons given to episodes, one PNG each under ``folder``."""

    def __init__(self, folder: str | Path | None) -> None:
        self.folder = Path(folder) if folder is not None else None

    def _path(self, podcast: Podcast, episode: Episode) -> Path | None:
        if self.folder is None:
            return None
        relative = episode.audio.relative_to(podcast.folder).as_posix()
        return self.folder / podcast.name / f"{relative}.png"

    def given(self, podcast: Podcast, episode: Episode) -> Path | None:
        """The icon ``episode`` was given, if it was given one."""
        path = self._path(podcast, episode)
        return path if path is not None and path.is_file() else None

    def give(self, podcast: Podcast, episode: Episode, source: bytes) -> None:
        """Make ``source`` the episode's icon; see :func:`make`."""
        path = self._path(podcast, episode)
        if path is None:
            raise IconError("There is nowhere to keep icons.")
        data = make(source)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def take(self, podcast: Podcast, episode: Episode) -> None:
        """Take the episode's icon away again; it shows its artwork scaled down."""
        path = self._path(podcast, episode)
        if path is not None:
            path.unlink(missing_ok=True)

    def shown(self, podcast: Podcast, episode: Episode) -> bytes | None:
        """The 16×16 PNG the episode shows: its icon, or else its artwork scaled down.

        The scaling is db-podcast's; Yoto does its own of the same artwork,
        which comes close but is not pixel for pixel this.
        """
        given = self.given(podcast, episode)
        if given is not None:
            return given.read_bytes()
        cover = episode.cover or podcast.cover
        if cover is None:
            return None
        try:
            return make(cover.read_bytes())
        except (OSError, IconError):
            return None
