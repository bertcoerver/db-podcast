"""Cut the start and the end off an episode before it goes to Dropbox.

A long intro, or the credits after the story: how many seconds to take off
either end is chosen per podcast, or per episode (see
:mod:`db_podcast.selection`). The library is only read, so the shorter copy is
made beside db-podcast's own files and uploaded in the original's place, under
the original's name: the episode keeps its URL.

The cutting is ffmpeg's, without decoding: the audio that is left is bit for
bit what it was, and the cut falls on a frame, some hundredths of a second
from where it was asked for. The same file cut the same way gives the same
bytes, so a copy that was lost is made again without being uploaded again.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import mutagen

from db_podcast.library import MEDIA_TYPES, LibraryError

logger = logging.getLogger(__name__)

FFMPEG = "ffmpeg"
# Seconds ffmpeg gets for one file; copying an hour of audio takes a second or two.
TIMEOUT = 600
# What has to be left of an episode for the cut to be made, in seconds.
LEFT_MIN = 1.0


class TrimError(LibraryError):
    """Raised when episodes are to be trimmed and nothing here can do it."""


@dataclass(frozen=True)
class Trim:
    """The seconds to cut off an episode's start and off its end."""

    start: float = 0.0
    end: float = 0.0

    def __bool__(self) -> bool:
        return self.start > 0 or self.end > 0

    def __str__(self) -> str:
        parts = [f"{clock(n)} off the {where}" for n, where in ((self.start, "start"), (self.end, "end")) if n > 0]
        return " and ".join(parts) or "no trim"

    def view(self) -> dict:
        return {"start": self.start, "end": self.end}


@dataclass(frozen=True)
class Cut:
    """An episode's trimmed copy, and what the feed says of it."""

    path: Path
    size: int
    duration: int


PENDING = Cut(Path(), 0, 0)
"""What :meth:`Trimmer.cut` hands back in a dry run for a copy that is still to be made."""


def seconds(value) -> float:
    """``"1:30"``, ``"1:02:03"``, ``"90"`` or ``12.5`` as seconds; nonsense is refused."""
    if isinstance(value, bool):
        raise ValueError(f"{value!r} is not a time like 1:30.")
    if isinstance(value, (int, float)):
        total = float(value)
    else:
        parts = str(value).strip().split(":")
        try:
            if not 1 <= len(parts) <= 3 or any(not p.strip() for p in parts):
                raise ValueError
            numbers = [float(p) for p in parts]
        except ValueError:
            raise ValueError(f"{value!r} is not a time like 1:30.") from None
        if any(n < 0 for n in numbers) or any(n >= 60 for n in numbers[1:]):
            raise ValueError(f"{value!r} is not a time like 1:30.")
        total = 0.0
        for number in numbers:
            total = total * 60 + number
    if not 0 <= total < 24 * 3600:  # also refuses NaN
        raise ValueError(f"{value!r} is not a time like 1:30.")
    return round(total, 2)


def clock(total: float) -> str:
    """Seconds as ``1:30``, ``1:02:03`` or ``0:12.5``."""
    whole = int(total)
    tenths = round((total - whole) * 10)
    if tenths == 10:
        whole, tenths = whole + 1, 0
    hours, minutes, secs = whole // 3600, whole // 60 % 60, whole % 60
    text = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
    return f"{text}.{tenths}" if tenths else text


def trimmable(audio: Path) -> bool:
    """Whether ``audio`` is something to cut: audio, not video.

    Video cut without decoding starts at a keyframe, seconds from where it
    was asked to.
    """
    return MEDIA_TYPES.get(audio.suffix.lower(), "").startswith("audio/")


def available() -> bool:
    """Whether ffmpeg is here to do the cutting."""
    return shutil.which(FFMPEG) is not None


class Trimmer:
    """Makes the trimmed copies, and keeps them in ``folder`` for the next run."""

    def __init__(self, folder: str | Path) -> None:
        self.folder = Path(folder).expanduser()
        self._used: set[Path] = set()

    def _path(self, audio: Path, trim: Trim) -> Path:
        """Where the copy of ``audio`` cut by ``trim`` is kept.

        Named after everything it depends on, so that a file that changed, or
        another cut, is another copy.
        """
        stat = audio.stat()
        what = f"{audio.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{trim.start}|{trim.end}"
        return self.folder / f"{hashlib.sha256(what.encode()).hexdigest()[:24]}{audio.suffix.lower()}"

    def cut(self, audio: Path, trim: Trim, *, make: bool = True) -> Cut | None:
        """The copy of ``audio`` with ``trim`` cut off it, made now if there is none.

        ``None`` when it cannot be made — too short for the cut, or ffmpeg
        would not have it — which is logged, and leaves the episode to be
        published whole. With ``make`` off (a dry run), :data:`PENDING` when
        the copy is not there yet. Without ffmpeg at all, :class:`TrimError`.
        """
        try:
            path = self._path(audio, trim)
            length = _length(audio)
        except OSError as error:
            logger.warning("Cannot trim %s, publishing it whole: %s", audio.name, error)
            return None
        if length is None:
            logger.warning("Cannot trim %s, publishing it whole: its length cannot be read.", audio.name)
            return None
        left = length - trim.start - trim.end
        if left < LEFT_MIN:
            logger.warning(
                "Not trimming %s: it is %s long, and %s would leave nothing of it.",
                audio.name, clock(length), trim,
            )
            return None
        self._used.add(path)
        if not path.is_file():
            if not make:
                return PENDING
            if not available():
                raise TrimError(
                    f"{audio.name} is to be trimmed, and that takes ffmpeg, which is not installed."
                )
            logger.info("Trimming %s: %s", audio.name, trim)
            if not _ffmpeg(audio, path, trim.start, left):
                return None
        return Cut(path, path.stat().st_size, round(left))

    def sweep(self) -> None:
        """Delete the copies no call to :meth:`cut` asked for since this was made."""
        if not self.folder.is_dir():
            return
        for path in self.folder.iterdir():
            if path.is_file() and path not in self._used:
                path.unlink(missing_ok=True)


def _length(audio: Path) -> float | None:
    """How long ``audio`` plays, in seconds."""
    try:
        tags = mutagen.File(audio)
    except mutagen.MutagenError:
        return None
    return float(tags.info.length) if tags is not None and tags.info is not None else None


def _ffmpeg(audio: Path, target: Path, start: float, length: float) -> bool:
    """Copy ``length`` seconds of ``audio`` from ``start`` on to ``target``; say whether it worked."""
    target.parent.mkdir(parents=True, exist_ok=True)
    # Under the suffix of what it is: that is how ffmpeg knows what to write.
    tmp = target.with_name(f"{target.stem}.tmp{target.suffix}")
    command = [
        FFMPEG, "-nostdin", "-v", "error", "-y",
        "-i", str(audio),
        # After the input: every frame is read and the first ones dropped,
        # which finds the place exactly where seeking in an mp3 would guess.
        "-ss", f"{start:.2f}", "-t", f"{length:.2f}",
        # The audio as it is, and its tags. An embedded picture stays behind;
        # the feed names the episode's artwork.
        "-map", "0:a:0", "-c", "copy", "-map_metadata", "0",
        # No ffmpeg version in the file: the same cut is the same bytes.
        "-fflags", "+bitexact",
        str(tmp),
    ]
    try:
        done = subprocess.run(command, capture_output=True, timeout=TIMEOUT, check=False)
        problem = done.stderr.decode("utf-8", "replace").strip()[-500:] if done.returncode else ""
        if not problem and (not tmp.is_file() or not tmp.stat().st_size):
            problem = "ffmpeg wrote nothing."
    except (OSError, subprocess.TimeoutExpired) as error:
        problem = str(error)
    if problem:
        tmp.unlink(missing_ok=True)
        logger.warning("Could not trim %s, publishing it whole: %s", audio.name, problem)
        return False
    tmp.replace(target)
    return True
