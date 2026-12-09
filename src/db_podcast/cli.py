"""Command-line interface.

Subcommands:
    auth            connect to Dropbox, once (opens a page, asks for a code)
    sync            mirror the podcasts to Dropbox and publish their feeds
    check           fetch the published feeds and their files like an app would
    trim            cut the start and the end off a podcast's episodes
    serve           sync on a schedule, with a web GUI

Downloading is fetchit's job: point the library at the folder it fills, and
choose which of its feeds become podcasts, and which episodes, in the GUI of
``serve``. DB_PODCAST_FEEDS is what is published before any choice was made,
and ``--feed`` publishes just the podcasts it names, this once.
"""

import argparse
import fnmatch
import logging
import sys
from dataclasses import replace
from pathlib import Path

from db_podcast import library, sync
from db_podcast.config import (
    APP_KEY_ENV,
    ENV_FILE,
    REFRESH_TOKEN_ENV,
    Config,
    ConfigError,
    get_config,
    save_dotenv,
)
from db_podcast.icons import Icons
from db_podcast.remote import DropboxRemote, RemoteError, authorization
from db_podcast.selection import Selection, episode_key
from db_podcast.trim import Trim, Trimmer, available, clock, seconds, trimmable

logger = logging.getLogger("db_podcast")

APP_CONSOLE_URL = "https://www.dropbox.com/developers/apps"


def _cmd_auth(args: argparse.Namespace, config: Config) -> int:
    app_key = args.app_key or config.app_key
    if not app_key:
        print(f"Create an app at {APP_CONSOLE_URL} (see the README), then paste its")
        app_key = input("App key: ").strip()
    flow = authorization(app_key)
    print("\nOpen this page, allow access, and copy the code it shows:\n")
    print(f"  {flow.start()}\n")
    result = flow.finish(input("Code: ").strip())
    save_dotenv({APP_KEY_ENV: app_key, REFRESH_TOKEN_ENV: result.refresh_token})
    print(f"\nConnected. The app key and token are in {Path(ENV_FILE).resolve()}.")
    return 0


def _cmd_sync(args: argparse.Namespace, config: Config) -> int:
    published = sync.sync(
        config.library,
        _remote(config),
        prune=not args.no_prune,
        dry_run=args.dry_run,
        names=args.feed,
        selection=_selection(config),
        owner_email=config.owner_email,
        icons=Icons(config.icons),
        trimmer=Trimmer(config.trimmed),
    )
    if not published:
        logger.warning("No podcasts found in %s.", config.library)
    for item in published:
        episodes = f"{len(item.podcast.episodes)} episode(s)"
        logger.info("%s: %s  %s", item.podcast.title, episodes, item.feed_url or "(dry run)")
    return 0


def _cmd_check(args: argparse.Namespace, config: Config) -> int:
    remote = _remote(config)
    in_dropbox = {name.lower() for name in remote.list()}
    published = []
    selection = _selection(config)
    for podcast in selection.choose(library.scan(config.library, args.feed), bool(args.feed)):
        feed_name = f"{podcast.name}/{library.FEED_FILE}"
        if feed_name.lower() in in_dropbox:
            published.append(sync.Published(podcast, remote.url(feed_name)))
        else:
            logger.warning("%s: not in Dropbox yet; run `db-podcast sync`.", podcast.name)
    return 0 if sync.check(published) else 1


def _cmd_trim(args: argparse.Namespace, config: Config) -> int:
    """Show what is cut off a podcast's episodes, or change it."""
    found = library.scan(config.library, [args.podcast])
    # A feed with audio and video is two podcasts under one title.
    exact = [p for p in found if p.name.casefold() == args.podcast.strip().casefold()]
    if len(exact or found) > 1:
        names = ", ".join(repr(p.name) for p in found)
        raise library.LibraryError(f"{args.podcast!r} is more than one podcast: {names}. Name one of them.")
    podcast = (exact or found)[0]
    selection = _selection(config)
    times = (args.start, args.end, args.fade_in, args.fade_out)
    changing = any(time is not None for time in times) or args.clear
    if changing:
        if args.clear and any(time is not None for time in times):
            raise library.LibraryError("--clear takes the cut away; leave out --start, --end and the fades.")
        cut = None if args.clear else Trim(*(time or 0.0 for time in times))
        keys = _episodes(podcast, args.episode) if args.episode else None
        selection.set_trim(podcast, cut, keys)
        selection.save()
        if not available():
            logger.warning("ffmpeg is not installed here; the machine that syncs needs it to trim.")
    default = selection.default_trim(podcast)
    logger.info("%s: %s for every episode without a cut of its own.", podcast.name, str(default).capitalize())
    for episode in podcast.episodes:
        own = selection.own_trim(podcast, episode)
        cut = selection.trim(podcast, episode)
        if not trimmable(episode.audio):
            note = "video, not trimmed"
        else:
            note = str(cut) + (" (its own)" if own is not None else "")
            left = (episode.duration or 0) - cut.start - cut.end
            if cut and episode.duration is not None:
                note += f", leaves {clock(max(left, 0))} of {clock(episode.duration)}" if left >= 1 else \
                    f": longer than its {clock(episode.duration)}, so it is published whole"
        logger.info("  %s  %s", episode_key(podcast, episode), note)
    if changing:
        logger.info("Saved. Dropbox follows at the next `db-podcast sync`.")
    return 0


def _episodes(podcast: library.Podcast, patterns: list[str]) -> list[str]:
    """The episodes of ``podcast`` that ``patterns`` name, as their keys.

    A pattern is an episode's file (its path inside the podcast's folder) or
    its title, ignoring case, and may have ``*`` and ``?`` in it.
    """
    keys = []
    for pattern in patterns:
        wanted = pattern.strip().casefold()
        found = [
            episode_key(podcast, e) for e in podcast.episodes
            if any(fnmatch.fnmatchcase(name.casefold(), wanted)
                   for name in (episode_key(podcast, e), e.audio.name, e.title))
        ]
        if not found:
            raise library.LibraryError(f"No episode of {podcast.name} is called {pattern!r}.")
        keys.extend(found)
    return list(dict.fromkeys(keys))


def _time(value: str) -> float:
    try:
        return seconds(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _cmd_serve(args: argparse.Namespace, config: Config) -> int:
    from db_podcast.server import serve

    serve(
        library_override=Path(args.library).expanduser() if args.library else None,
        host=args.host,
        port=args.port,
        on_start=args.on_start,
    )
    return 0


def _selection(config: Config) -> Selection:
    """The choices made in the GUI; the first time, what is published now."""
    selection = Selection.load(config.selection, config.feeds)
    try:
        podcasts = library.scan(config.library)
    except library.LibraryError:
        return selection  # said again, and better, by what runs next
    if selection.adopt(podcasts):
        logger.info("Wrote down what is published now in %s.", config.selection)
    return selection


def _remote(config: Config) -> DropboxRemote:
    app_key, refresh_token = config.credentials()
    return DropboxRemote(app_key, refresh_token, config.remote_root)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="db-podcast", description="Host podcasts in Dropbox.")
    parser.add_argument(
        "--library",
        help="fetchit's library, or a folder with one sub-folder per podcast (default: ~/fetchit)",
    )
    parser.add_argument(
        "--feed",
        action="append",
        metavar="NAME",
        help="publish only this podcast, this once (repeatable; default: what is chosen in the GUI)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    auth = commands.add_parser("auth", help="connect to Dropbox, once")
    auth.add_argument("--app-key", help="the app key of your Dropbox app")
    auth.set_defaults(run=_cmd_auth)

    sync_ = commands.add_parser("sync", help="mirror the library to Dropbox, publish the feeds")
    sync_.add_argument(
        "--dry-run", action="store_true", help="only say what would be uploaded and deleted"
    )
    sync_.add_argument(
        "--no-prune", action="store_true", help="keep Dropbox files that left the library"
    )
    sync_.set_defaults(run=_cmd_sync)

    check = commands.add_parser("check", help="fetch the published feeds like an app would")
    check.set_defaults(run=_cmd_check)

    trim = commands.add_parser(
        "trim",
        help="cut the start and the end off a podcast's episodes",
        description="Cut the start and the end off a podcast's episodes before they go to Dropbox, "
                    "and fade what is left in and out. "
                    "Without a time or --clear it only shows what is cut now. "
                    "The library's own files are left as they are.",
    )
    trim.add_argument("podcast", help="the podcast, by its name or title")
    trim.add_argument("--start", type=_time, metavar="TIME",
                      help="cut this much off the start: seconds, or m:ss (e.g. 1:30)")
    trim.add_argument("--end", type=_time, metavar="TIME", help="cut this much off the end")
    trim.add_argument("--fade-in", type=_time, metavar="TIME",
                      help="fade in over this much of what is left; a copy that fades is encoded again")
    trim.add_argument("--fade-out", type=_time, metavar="TIME", help="fade out over this much")
    trim.add_argument("--episode", action="append", metavar="NAME",
                      help="only this episode, by its file or title; * matches anything (repeatable). "
                           "Without it the cut is the podcast's: for every episode that has none of "
                           "its own, and for new ones")
    trim.add_argument("--clear", action="store_true",
                      help="take the cut away: the podcast's, or with --episode those episodes' own")
    trim.set_defaults(run=_cmd_trim)

    serve = commands.add_parser(
        "serve",
        help="sync on a schedule, with a web GUI",
        description="Sync at the times in DB_PODCAST_SCHEDULE (e.g. 02:00,07:00) and serve a GUI.",
    )
    serve.add_argument("--host", default="127.0.0.1", help="address to listen on (default: 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8099, help="port to listen on (default: 8099)")
    serve.add_argument("--on-start", choices=("wait", "dry-run", "run"), default="wait",
                       help="what to do at once, before the schedule takes over (default: wait)")
    serve.set_defaults(run=_cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        config = get_config()
        if args.library:
            config = replace(config, library=Path(args.library).expanduser())
        return args.run(args, config)
    except (ConfigError, library.LibraryError, RemoteError) as error:
        logger.error("%s", error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
