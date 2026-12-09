# db-podcast

Host podcasts in Dropbox.

db-podcast publishes chosen feeds from a media library as podcasts.
`db-podcast sync` mirrors their files to Dropbox, gets the public URL of every
file, and writes and uploads a feed per podcast that links to them. The feed's
own URL is what you subscribe to in a podcast app.

The library is the one [fetchit](https://github.com/bertcoerver/fetchit)
downloads into: it reads RSS and podcast feeds, ARTE, NPO Start, YouTube and
Bayam magazine links, and files them in a folder that db-podcast, rssignal and
Jellyfin all read. db-podcast downloads nothing itself, and never writes to the
library.

## Installation

```bash
pip install db-podcast
```

## Connecting to Dropbox (once)

A free Dropbox account is enough. It holds 2 GB, and Dropbox pauses shared
links that are downloaded more than 20 GB a day.

1. Go to <https://www.dropbox.com/developers/apps> and choose **Create app**:
   **Scoped access**, **App folder**, and any name. With "App folder" the app
   can only see `Apps/<name>` in your Dropbox, and nothing else in it.
2. On the app's **Permissions** tab tick `files.metadata.read`,
   `files.content.write`, `sharing.read` and `sharing.write`, and press
   **Submit**. Do this before the next step: a token only carries the
   permissions the app had when it was made.
3. Copy the **App key** from the **Settings** tab and run:

   ```bash
   db-podcast auth
   ```

   It asks for the key, shows a page to open, and asks for the code that page
   gives you. The key and a long-lived token are written to `.env` in the
   current folder. The app secret is not needed.

## The library

Point db-podcast at fetchit's library — `~/fetchit` by default, `/media/fetchit`
on Home Assistant — and choose which of its feeds to publish:

```bash
export DB_PODCAST_LIBRARY=~/fetchit
export DB_PODCAST_FEEDS="Bureau Buitenland, Mes premières Belles Histoires"
```

A podcast is any feed in `podcasts/` (audio) or `shows/` (video — podcast apps play
video too) that has something to play. With `DB_PODCAST_FEEDS` empty, none of
them is published until you switch it on. Names are the feeds' names in fetchit.json, or their titles, ignoring
case. That is only where it starts: the first sync writes down what is published
in `DB_PODCAST_SELECTION`'s file, and from then on that file decides — edited in
the GUI of `db-podcast serve` — and a podcast that is new in the library waits
there, switched off, until you switch it on. Titles, descriptions, dates, episode numbers and artwork all come from what
fetchit recorded beside each file; a series keeps its season folders in Dropbox.

A feed that has both audio and video in the library is two podcasts; the video one
is called `<name> (shows)`.

A folder made by hand works too, one sub-folder per podcast:

```
~/Podcasts/
    my-show/
        podcast.json            optional: title, description, author, language, link, explicit
        cover.png               optional: the podcast's artwork
        un-petit-air.mp3        an episode
        un-petit-air.png        optional: its artwork (same name as the audio)
        un-petit-air.json       optional: title, description, published (ISO date), number
```

A folder with audio files in it is already a podcast. Without the JSON files,
titles come from the audio tags or the file names, dates from the files'
modification times, and the newest episode's artwork doubles as the podcast's.

Keep the library out of iCloud Drive and similar: a file the cloud has evicted
from disk looks deleted, and the sync would delete it from Dropbox too.

## Usage

```bash
db-podcast sync             # upload what is new or changed, delete what is gone, publish the feeds
db-podcast sync --dry-run   # only say what would be uploaded and deleted
db-podcast check            # fetch the published feeds and their files like an app would
db-podcast trim "My Show"   # show, or change, what is cut off its episodes (below)
```

`sync` ends with the URL of each feed. It stays the same for as long as the
feed is not deleted from Dropbox, so subscribing is a one-time thing. Anyone
who has the URL can listen; nobody can find it without.

The library is the truth: a file removed from it — pruned by fetchit's
`keep_days`, say — is removed from Dropbox on the next `sync` (`--no-prune` keeps
it), and so is a feed you stop publishing. An episode's URL lives and dies with
its file. If the library is missing or empty, nothing is deleted.

```bash
db-podcast --feed "Bureau Buitenland" sync   # just this one, this time
```

The feed itself is built in a temporary folder and uploaded from there; nothing is
written to the library. What Dropbox already has is compared by content, so an
unchanged feed is not uploaded again.

### Trimming episodes

A long intro, or the credits after the story, can be cut off before an episode
goes to Dropbox. This needs [ffmpeg](https://ffmpeg.org) on the machine that
syncs.

```bash
db-podcast trim "My Show" --start 1:30              # every episode loses its first 1:30, new ones too
db-podcast trim "My Show" --start 1:30 --end 20     # and its last 20 seconds
db-podcast trim "My Show" --start 1:30 --fade-in 2 --fade-out 3   # what is left fades in over 2 seconds, out over 3
db-podcast trim "My Show" --start 45 --episode "2026-11-0*" --episode "The pilot"   # only these
db-podcast trim "My Show" --start 0 --episode "The pilot"    # this one stays whole
db-podcast trim "My Show" --clear --episode "The pilot"      # this one follows the podcast's cut again
db-podcast trim "My Show" --clear                   # nothing is cut any more
db-podcast trim "My Show"                           # show what is cut now
```

A time is seconds, or `m:ss`. Without `--episode` the cut is the podcast's: for
every episode that has none of its own, and for the ones still to come. An
episode is named by its file or its title, ignoring case; `*` matches anything.
A cut is given whole: a time that is left out is none, so `--start 1:30` alone
also takes away the cut off the end and the fades. The GUI of
`db-podcast serve` does the same from a podcast's tab, with a player to find
the place to cut and the episode's waveform to drag the cuts and the fades on.

The cuts are kept with the other choices (`DB_PODCAST_SELECTION`), and the next
`sync` follows them. The library's file is left as it is: a shorter copy is
made in `DB_PODCAST_TRIMMED` and uploaded in the episode's place, under the
same name, so the episode keeps its URL — an app that already downloaded it
keeps what it has. The audio is not encoded again, so it loses nothing, and the
cut lands within a few hundredths of a second of where you asked. A fade is the
exception: it changes the sound, so an episode that fades in or out is encoded
again, at the bitrate it had. An episode shorter than its cut is published
whole, with a warning. Video is not trimmed.

### Bayam

Bayam magazine links are a fetchit source now: put them in a feed's `urls` in
fetchit.json, and publish that feed here. See fetchit's README.

### Configuration

Environment variables, or lines in `.env` (see `.env.example`):

| Variable | Default | |
|---|---|---|
| `DB_PODCAST_APP_KEY` | | written by `db-podcast auth` |
| `DB_PODCAST_REFRESH_TOKEN` | | written by `db-podcast auth` |
| `DB_PODCAST_LIBRARY` | `~/fetchit` | also `--library` |
| `DB_PODCAST_FEEDS` | none | comma-separated feed names: what is published until the first sync writes down the choices |
| `DB_PODCAST_REMOTE_ROOT` | `/podcasts` | the folder in Dropbox to mirror to |
| `DB_PODCAST_OWNER_EMAIL` | | optional: the feeds' owner address (`itunes:email`), which Apple asks for |
| `DB_PODCAST_SELECTION` | `~/.config/db-podcast/selection.json` | what is chosen in the GUI's podcast tabs |
| `DB_PODCAST_TRIMMED` | `~/.cache/db-podcast/trimmed` | the trimmed copies of episodes; made again when gone |
| `DB_PODCAST_API_TOKEN` | | optional: lets other machines `POST /api/fetched` to `db-podcast serve` with `Authorization: Bearer <token>` |
| `DB_PODCAST_YOTO_CLIENT_ID` | | optional: the client ID of an app on dashboard.yoto.dev, for Yoto playlists (below) |
| `DB_PODCAST_YOTO` | `~/.config/db-podcast/yoto.json` | the Yoto sign-in and the playlists made so far |

## Development

```bash
pip install -e ".[dev]"
pytest
```

### As a service, with a GUI

```bash
DB_PODCAST_SCHEDULE=02:00,07:00,15:30 db-podcast serve   # http://127.0.0.1:8099/
```

`db-podcast serve` stays running, syncs at those times, and serves a page listing
every podcast, whether it is published, and its subscribe URL, with sync / dry
run / check buttons. Each podcast has a tab where it is switched on or off, its
episodes are ticked, and new episodes are added automatically or wait to be
ticked. Those choices go to `DB_PODCAST_SELECTION`'s file, never the library,
and `sync` follows them from the command line as well. Only this machine may open it, unless `DB_PODCAST_GUI_FROM`
lists other addresses.

It also takes **`POST /api/fetched`** with `{"feeds": ["Bureau Buitenland"]}` —
what fetchit's `notify` sends after a run that downloaded something. A sync
starts if one of the feeds is a published podcast (or one more is queued behind
a job under way); no `feeds` at all always syncs. It answers `202`, to the GUI's
addresses and to anyone presenting `DB_PODCAST_API_TOKEN` as a bearer token.
See [the add-on's docs](addon/DOCS.md#syncing-as-soon-as-fetchit-downloads).

### Yoto playlists

With `DB_PODCAST_YOTO_CLIENT_ID` set, the GUI can make a published audio podcast
a "make your own" playlist on a [Yoto](https://yotoplay.com) player: a track per
episode, streamed from Dropbox or (a tick per podcast) copied to Yoto, with the
artwork as cover and icons. Sign in
from the GUI's Status, press **Create Yoto playlist** in a podcast's tab, and
link the playlist to a card in Yoto's app; every sync after that brings it up
to date. The app on <https://dashboard.yoto.dev/> has to be a public client with
the callback URL `http://127.0.0.1:8787/callback` and the scopes
`user:content:manage` and `offline_access`. See
[the add-on's docs](addon/DOCS.md#playing-a-podcast-on-a-yoto-player).

The icon an episode shows on the player's display is 16 by 16 pixels: its
artwork scaled down, unless you give it one of its own in the podcast's tab
(**Choose…**): one of Yoto's own icons, or a picture of yours. Those icons are kept in an `icons` folder beside the choices,
go to Dropbox as `<audio file>.icon.png`, and are named in the feed as
`<dbp:icon href="…" width="16" height="16" hash="…"/>` in db-podcast's own
namespace, which podcast apps skip.

## Running it on Home Assistant

[`addon/`](addon/DOCS.md) is a Home Assistant add-on that syncs on a schedule,
next to the fetchit add-on that fills the library.

## Release

```bash
./tag_release.sh patch             # or minor / major: the Python package
make addon-release VERSION=x.y.z   # the Home Assistant add-on
```
