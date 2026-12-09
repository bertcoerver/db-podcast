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

A cut can fade in and fade out as well, over so many seconds of what is left.
That changes the sound itself, so a copy that fades is decoded and encoded
again, at the bitrate it had.

:func:`peaks` reads how loud an episode is along its length: the waveform the
GUI draws to choose the cut on.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import subprocess
import sys
import threading
from array import array
from dataclasses import dataclass
from pathlib import Path

import mutagen

from db_podcast.library import MEDIA_TYPES, LibraryError

logger = logging.getLogger(__name__)

FFMPEG = "ffmpeg"
# Seconds ffmpeg gets for one file; copying an hour of audio takes a second or
# two, encoding it again for a fade a minute or so on a small machine.
TIMEOUT = 600
# What has to be left of an episode for the cut to be made, in seconds.
LEFT_MIN = 1.0
# The waveform: the samples a second the audio is read at, the seconds one
# peak covers at least, and the most peaks an episode gets however long it is.
PEAKS_RATE = 4000
PEAK_SECONDS = 0.1
PEAKS_MAX = 50_000
# The bitrates an mp3 can have, in kbit/s.
MP3_RATES = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)


class TrimError(LibraryError):
    """Raised when episodes are to be trimmed and nothing here can do it."""


@dataclass(frozen=True)
class Trim:
    """The seconds to cut off an episode's start and off its end, and to fade over.

    The fades are of what is left: ``fade_in`` its first seconds, ``fade_out``
    its last.
    """

    start: float = 0.0
    end: float = 0.0
    fade_in: float = 0.0
    fade_out: float = 0.0

    def __bool__(self) -> bool:
        return self.start > 0 or self.end > 0 or self.fades

    @property
    def fades(self) -> bool:
        """Whether there is a fade: the sound itself changes, not only its length."""
        return self.fade_in > 0 or self.fade_out > 0

    def __str__(self) -> str:
        parts = [f"{clock(n)} off the {where}" for n, where in ((self.start, "start"), (self.end, "end")) if n > 0]
        parts += [f"a {clock(n)} fade {way}" for n, way in ((self.fade_in, "in"), (self.fade_out, "out")) if n > 0]
        return " and ".join(filter(None, (", ".join(parts[:-1]), *parts[-1:]))) or "no trim"

    def view(self) -> dict:
        return {"start": self.start, "end": self.end, "fade_in": self.fade_in, "fade_out": self.fade_out}


@dataclass(frozen=True)
class Cut:
    """An episode's trimmed copy, and what the feed says of it."""

    path: Path
    size: int
    duration: int
    fade_in: float = 0.0
    fade_out: float = 0.0
    """The seconds it fades over, which its size and its length do not show."""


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
        if trim.fades:
            what += f"|{trim.fade_in}|{trim.fade_out}"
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
        # A fade is of what is left, and no longer than that.
        fade_in, fade_out = round(min(trim.fade_in, left), 2), round(min(trim.fade_out, left), 2)
        self._used.add(path)
        if not path.is_file():
            if not make:
                return PENDING
            if not available():
                raise TrimError(
                    f"{audio.name} is to be trimmed, and that takes ffmpeg, which is not installed."
                )
            logger.info("Trimming %s: %s", audio.name, trim)
            if not _ffmpeg(audio, path, trim.start, left, fade_in, fade_out):
                return None
        return Cut(path, path.stat().st_size, round(left), fade_in, fade_out)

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


def _encoding(audio: Path) -> list[str]:
    """What tells ffmpeg to encode a copy of ``audio`` the way ``audio`` is encoded.

    The codec follows from the copy's suffix, except in an ogg file, which
    holds one of two; the bitrate is the original's, or for an mp3 the next
    one up that an mp3 can have.
    """
    try:
        tags = mutagen.File(audio)
    except mutagen.MutagenError:
        tags = None
    info = getattr(tags, "info", None)
    codec = {"OggOpus": "libopus", "OggVorbis": "libvorbis"}.get(type(tags).__name__)
    options = ["-c:a", codec] if codec else []
    rate = getattr(info, "bitrate", 0)
    if audio.suffix.lower() in (".flac", ".wav") or not isinstance(rate, (int, float)) or rate <= 0:
        return options
    kbit = max(round(rate / 1000), 16)
    if audio.suffix.lower() == ".mp3":
        kbit = next((r for r in MP3_RATES if r >= kbit), MP3_RATES[-1])
    return [*options, "-b:a", f"{kbit}k"]


def _ffmpeg(audio: Path, target: Path, start: float, length: float,
            fade_in: float = 0.0, fade_out: float = 0.0) -> bool:
    """Copy ``length`` seconds of ``audio`` from ``start`` on to ``target``; say whether it worked.

    With a fade, the copy's first ``fade_in`` seconds come up from silence and
    its last ``fade_out`` go down to it, and it is encoded again.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    # Under the suffix of what it is: that is how ffmpeg knows what to write.
    tmp = target.with_name(f"{target.stem}.tmp{target.suffix}")
    if fade_in > 0 or fade_out > 0:
        # Cut inside the filter, and the clock set back to nought, so that the
        # fades count from the copy's own start.
        filters = [f"atrim=start={start:.2f}:duration={length:.2f}", "asetpts=PTS-STARTPTS"]
        if fade_in > 0:
            filters.append(f"afade=t=in:st=0:d={fade_in:.2f}")
        if fade_out > 0:
            filters.append(f"afade=t=out:st={length - fade_out:.2f}:d={fade_out:.2f}")
        how = ["-map", "0:a:0", "-af", ",".join(filters), *_encoding(audio), "-flags:a", "+bitexact"]
    else:
        how = [
            # After the input: every frame is read and the first ones dropped,
            # which finds the place exactly where seeking in an mp3 would guess.
            "-ss", f"{start:.2f}", "-t", f"{length:.2f}",
            # The audio as it is. An embedded picture stays behind; the feed
            # names the episode's artwork.
            "-map", "0:a:0", "-c", "copy",
        ]
    command = [
        FFMPEG, "-nostdin", "-v", "error", "-y",
        "-i", str(audio),
        *how,
        # Its tags, and no ffmpeg version in the file: the same cut is the same bytes.
        "-map_metadata", "0", "-fflags", "+bitexact",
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


def peaks(audio: Path) -> tuple[float, bytes] | None:
    """How loud ``audio`` is along its length: its waveform.

    The seconds one peak covers, and the peaks: a byte each, 255 for the
    loudest places in the file. ``None`` when ffmpeg can make nothing of the
    file; without ffmpeg at all, :class:`TrimError`. Every second of the file
    is decoded, which takes a few seconds for an hour of it.
    """
    if not available():
        raise TrimError("Drawing an episode's waveform takes ffmpeg, which is not installed.")
    try:
        length = _length(audio) or 0.0
    except OSError:
        return None
    # Samples to a peak: a tenth of a second, or more of a very long file.
    step = max(round(PEAK_SECONDS * PEAKS_RATE), -(-int(length * PEAKS_RATE) // PEAKS_MAX))
    command = [
        FFMPEG, "-nostdin", "-v", "error", "-i", str(audio),
        "-map", "0:a:0", "-ac", "1", "-ar", str(PEAKS_RATE), "-f", "s16le", "-",
    ]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    watchdog = threading.Timer(TIMEOUT, process.kill)
    watchdog.start()
    loud: list[int] = []
    try:
        while chunk := process.stdout.read(step * 2):
            samples = array("h", chunk[: len(chunk) & ~1])
            if not samples:
                break
            if sys.byteorder == "big":
                samples.byteswap()
            loud.append(max(max(samples), -min(samples)))
    finally:
        watchdog.cancel()
        process.kill()
        process.wait()
        process.stdout.close()
    if not loud:
        return None
    # Against nearly the loudest place: one click does not make the rest look quiet.
    top = sorted(loud)[(len(loud) - 1) * 99 // 100] or max(loud) or 1
    return step / PEAKS_RATE, bytes(min(peak * 255 // top, 255) for peak in loud)
