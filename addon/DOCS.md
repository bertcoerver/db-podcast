# db-podcast — Home Assistant add-on

Publishes chosen feeds from fetchit's library (`/media/fetchit`) as podcasts
through Dropbox, on a schedule. Install the **fetchit** add-on
(`https://github.com/bertcoerver/fetchit`) first: it does the downloading, and
this add-on only reads what it filed.

## Installing

1. **Settings → Add-ons → Add-on Store → ⋮ → Repositories**, and add
   `https://github.com/bertcoerver/db-podcast`.
2. Install **db-podcast**.

## Connecting to Dropbox

Connecting asks you to open a page and paste a code back, and there is no shell
in an add-on to do that in. So do it once on your own computer:

1. Create the Dropbox app as the README describes (scoped access, App folder,
   the four permissions).
2. `pip install db-podcast`, then run `db-podcast auth`. It writes
   `DB_PODCAST_APP_KEY` and `DB_PODCAST_REFRESH_TOKEN` to `.env`.
3. Copy those two values into the add-on's **Configuration** tab as `app_key`
   and `refresh_token`.

The token is long-lived access to that app's folder in your Dropbox; treat it
like a password.

## Configuration

| Option | Default | |
|---|---|---|
| `app_key` | — | Your Dropbox app's key. |
| `refresh_token` | — | From `db-podcast auth`. |
| `feeds` | (none) | Read once, the first time the add-on finds the library: which podcasts start out published. Names from fetchit.json; empty is none of them. After that, the panel decides. |
| `owner_email` | — | Optional. The address the feeds name as their owner (`itunes:email`), which Apple asks for. Anyone with a feed's URL can read it. |
| `remote_root` | `/podcasts` | The folder in Dropbox to mirror to. Anything in it that is not published is deleted. |
| `library` | `/media/fetchit` | fetchit's library. |
| `on_start` | `wait` | `wait`, `dry-run` (say what would be uploaded and deleted) or `run`. |
| `schedule` | `02:00`, `07:00`, `15:30` | Local times to sync at — a little after fetchit's runs. |
| `api_token` | — | Optional. Lets fetchit start a sync as soon as it has downloaded something; see below. |
| `yoto_client_id` | — | Optional. Lets the panel make a published podcast a playlist on a Yoto player; see below. |
| `log_level` | `info` | |

Start it, open the panel, switch on the podcasts to publish in the list, choose
their episodes in each one's tab, and press **Sync now**: each published podcast then shows the URL to subscribe to it
with in a podcast app. The URLs stay the same for as long as
the feeds are published.

## Syncing as soon as fetchit downloads

Rather than wait for the next time in `schedule`, db-podcast can sync the
moment fetchit has downloaded a new episode. After any run that brought
something, fetchit POSTs the names of the feeds that got it to each URL in its
`notify` option:

```json
{"source": "fetchit", "fetched": 2, "feeds": ["Bureau Buitenland", "3Blue1Brown"]}
```

A sync starts if one of those feeds is a podcast that is published here — by
its name in fetchit.json, ignoring case — and the rest are ignored. If a sync
is already going, one more follows it, since the one under way may have read
the library before the new episodes landed. To set it up:

1. Here, set `api_token` to a long random string, and restart the add-on.
2. In fetchit's options, add `http://<hostname>:8099/api/fetched` to `notify`.
   `<hostname>` is on this add-on's **Info** page, something like
   `a67c9053-db-podcast`.
3. Put the same token in fetchit's `notify_token`, and restart fetchit.

fetchit has only the one `notify_token` for every URL in `notify`, so if it
tells rssignal as well, give rssignal's `api_token` and this one the same
value. fetchit's address on Home Assistant's network changes, which is why
this goes by a token rather than by address.

The panel's activity says `fetched` when the news came in. A missed
notification costs nothing: the schedule still syncs as before.

## The panel

The add-on is **db-podcast** in Home Assistant's sidebar — switch on **Show in
sidebar** on its Info page — or **Open Web UI**. It lists every podcast in the
library, whether it is published, and the URL to subscribe to it with, with a
button to copy it; and has buttons to sync now, dry-run, or check the published
feeds the way a podcast app would, with what each printed. The URLs are kept in
the add-on's `/data`, so they are there after a restart; a feed's URL stays the
same for as long as it is published.

Each podcast in the list has a **Publish** switch. A published podcast gets a
tab of its own near the top, with every episode in the library (click a podcast
that is not published to look at it before switching it on):

- **Publish this podcast** switches the whole podcast on or off.
- **Add new episodes automatically**: on, every episode fetchit downloads is
  published at the next sync; off, new episodes wait in the tab, unticked.
  Switching it only decides for episodes still to come.
- **A tick per episode** says whether it is in the feed. Shift-click ticks a
  range.
- **Category**: the Apple Podcasts category the feed names (Leisure unless you
  choose another).

Choices are saved as you click, in `/data/selection.json`, and Dropbox follows
at the next sync (or **Sync now**). A podcast that appears in fetchit's library
later starts **switched off**: it is listed with its episodes, but nothing goes to
Dropbox until you switch it on.

The first time the add-on finds podcasts in the library it writes down what is
published then — what the `feeds` option said — so updating to this version takes
nothing off the air.

## Trimming episodes

A long intro, or the credits after the story, can be cut off before an episode
goes to Dropbox. In a podcast's tab every audio episode has a **Trim…** button.
It opens a window with a player, the episode's waveform, and four times: how
much to cut off the start and off the end, and how long what is left takes to
fade in and to fade out.

- On the waveform, drag the two bars to where the episode should start and
  stop, and the two round knobs to where the fade in is over and where the fade
  out begins. What is published is drawn in colour, as loud as the fades leave
  it. **+** and **−** zoom in and out, for a precise cut in a long episode; the
  arrow keys move the handle that has the focus a second at a time, or a tenth
  with Shift. A click on the waveform moves the player there.
- Or type the times (seconds, or `1:30`), or play the episode to where the
  intro ends and press **Up to where the player is**; for the end, **From where
  the player is**. **Listen from there** and **Listen to where it stops** let
  you hear the cut before saving it, fades included.
- Then choose what it applies to: **This episode**, **All ticked episodes**, or
  **Every episode, and new ones**. The last is the podcast's cut: every episode
  fetchit downloads from then on is trimmed the same way. The button above the
  list of episodes changes that cut on its own.
- An episode trimmed on its own is marked **own**, and keeps its cut when the
  podcast's changes; **Back to the podcast's cut** in its window undoes that.
  To keep one episode whole while the rest is trimmed, save it with both times
  empty.

Dropbox follows at the next sync. The file in fetchit's library is not
touched: the add-on makes a shorter copy in `/data/trimmed` (left out of
backups) and uploads it in the episode's place, so the episode keeps its
address. The audio is not encoded again, so it loses nothing — unless it
fades: a fade changes the sound, so that episode is encoded again, at the
bitrate it had, which takes the sync a little longer the first time. A podcast app
that already downloaded an episode keeps what it has; a Yoto playlist that
streams gets the shorter episode at once, and one that holds copies gets a new
copy of each episode whose cut changed. An episode shorter than its cut is
published whole, and the sync's log says so. Video is not trimmed.

## Playing a podcast on a Yoto player

A published audio podcast can be a "make your own" playlist on a Yoto player:
one track per episode, the podcast's artwork as the cover, each episode's
artwork as the little picture on the player's display. The tracks play
straight from Dropbox, so the player needs Wi-Fi.

Once:

1. On <https://dashboard.yoto.dev/> create an app of the type **public
   client**. Give it the callback URL `http://127.0.0.1:8787/callback` and the
   scopes `user:content:manage` and `offline_access`.
2. Put its client ID in the `yoto_client_id` option and restart the add-on.
3. In the panel's **Status**, press **Sign in** next to Yoto and follow the
   three steps there. After you sign in, the browser lands on a page that
   cannot be loaded, at `127.0.0.1:8787`. That is expected: copy that page's
   address and paste it into the panel.

Then, per podcast: open its tab and press **Create Yoto playlist**, and link
the new playlist to a card in Yoto's app or on the player. Every sync after
that brings the playlist up to date, so a new episode is on the card without
another click. To take over a playlist that exists already, fill in its
five-character ID before pressing the button.

Tick **Copy the audio to Yoto** to have the playlist hold its own copies of
the episodes instead of streaming them from Dropbox. Each episode is then
fetched from Dropbox, sent to Yoto and converted there, once, which takes
about half a minute an episode; the first time, that is every episode. The
card no longer depends on Dropbox's links after that. The tick can be changed
later: change it and press **Update now**. Copies stay in your Yoto account;
db-podcast cannot delete them.

While an episode plays, the player's display shows its icon: 16 by 16 pixels.
By default that is the episode's artwork scaled down, which rarely reads well.
In the podcast's tab, **Choose…** beside an episode opens a window to give it
another: one of Yoto's own icons, which you can search by name, or a picture
of your own. A 16×16 picture is shown pixel for pixel, a larger one is scaled
down. **Reset** goes back to the artwork. The change reaches the feed and the
playlist at the next sync. The icons are kept in `/data/icons`.

A podcast you stop publishing keeps its playlist in Yoto, but the files it
plays are gone from Dropbox; delete the playlist in Yoto's app.

## Things to know

- **The library is the truth.** An episode fetchit prunes (its `keep_days`) is
  deleted from Dropbox on the next sync, and so is an episode you untick or a
  podcast you switch off. Switching a podcast off and on again gives it a new
  subscribe URL.
  A free Dropbox holds 2 GB: give published feeds a `keep_days` in fetchit.json that
  keeps them inside it.
- **Video feeds work too**, and podcast apps play them, but they fill a Dropbox
  quickly.
- `/media` is mapped read-only: this add-on cannot change the library.
