# Movie Night

A Netflix-style home screen for the TV in your lounge. A small Python server on a PC builds the rows, keeps your history and
serves the page. The TV shows it: as a packaged app on LG (webOS), or in the web browser on Samsung (Tizen), tablets and phones.

- Rows from IMDb's free datasets: top rated, hidden gems, latest, genres, streaming services, anime, seasonal rows
- **Recommended for you** and **Because you liked X**, learned from thumbs up, thumbs down and what you play
- Continue watching, Watch later, new-episode badges, auto-watched, a separate history for each viewer
- Trailers, title logos, studio logos, cast and similar titles
- Full-screen player: resume, next episode at the real end credits, subtitles, audio tracks, seek, season and episode picker
- Search, side menu, and remote, Magic Remote, mouse and touch support

> **Video source not included.** The app plays what is in `library.json`: your own files, or streams you have the right to
> play. To plug in your own system, replace
> `provider.py` (see [Connect your own system](#connect-your-own-system)).

## Quick start

You need Python 3.10 or later. `ffmpeg` is optional: without it, the next-episode card shows shortly before the end instead of at
the credits.

```
pip install -r requirements.txt
cp config.example.json config.json        # then edit it
cp library.example.json library.json      # three free Blender films to try
python picks.py refresh                    # first load of the IMDb data, see below
python studio.py logos                     # optional: studio logos
python server.py
```

Open `http://<PC address>:8743/tv`. On a PC, use the arrow keys, Enter and Esc.

`picks.py refresh` downloads IMDb's datasets (over 1 GB) and takes several minutes. Run it daily to keep ratings current. Posters,
trailers and plots fill in over the first few minutes after the server starts.

`browse_all: true` shows every IMDb title, including ones you can't play yet. Set it to `false` to show only your library.

**Security:** the server has no login. Run it on a home network only, and never expose the port to the internet.

## Connect your own system

`provider.py` is the only file that knows where video comes from. Titles are IMDb ids (`tt0111161`). Replace these functions:

| Function | Returns |
|---|---|
| `status(id)` | `True` if the title can be played |
| `info(id, title, year, kind, s, e, fresh)` | `{"file", "s", "e", "episodes", "subs"}`, or `None` |
| `episodes(id)` | `[[season, episode, name, air date], ...]` |
| `newest()` | ids, newest first, for the "New in your library" row |
| `series_ids()` | ids of all series, re-checked every 10 minutes for new episodes |
| `hosts()` | hosts the HLS proxy may fetch from |
| `has_sub(url)` | `True` if that subtitle address may be fetched |
| `title_rows()` | rows for titles IMDb's table lacks |
| `media_path(path)`, `LIBRARY` | local files, and the file whose change triggers a rebuild |

`file` is an HLS playlist (`.m3u8`) or an MP4, as a web address or a `/media/...` path. For example, `info()` could ask
Jellyfin or Plex for a stream address.

To use only the front end, keep `web/movies.html` and answer the API below from your own server.

## Put it on the TV

### LG (webOS)

1. On the TV, install **Developer Mode** from the LG Content Store, sign in with an LG developer account, and turn on
   Dev Mode Status and Key Server.
2. On the PC, install the CLI and register the TV:
   ```
   npm install -g @webos-tools/cli
   ares-setup-device
   ares-novacom --device tv --getkey
   ```
3. Set `lg_host`, `lg_mac` and `app_id` in `config.json`, then build and install:
   ```
   python build_apps.py webos 1.0.0
   ares-install --device tv build/com.example.movienight_1.0.0_all.ipk
   ```

Raise the version for each new build. If the PC's address changes, the app searches the network for it. Developer Mode expires
unless you extend it; `devmode_renew.py` does that if you run it a few times a day.

`python lgtv.py pair` (press **Allow** on the TV) enables remote control: `on`, `off`, `vol 15`, `play tt1254207`.

### Samsung (Tizen)

Open `http://<PC address>:8743/tv` in the TV's web browser. Some models move a pointer instead of sending arrow keys; the page
turns pointer moves into focus steps, and goes full screen on the first press. Give the PC a fixed address in your router so the
bookmark keeps working.

`python build_apps.py tizen` creates a launcher app. Installing it needs Tizen Studio and a Samsung certificate.

## How it fits together

```
IMDb datasets ─ picks.py, crew.py ─┐
IMDb, Wikidata ─ meta.py, studio.py ┼─ home.py ─ server.py ─ web/movies.html ─ LG app, Samsung browser, tablet
your video ─ provider.py ───────────┘
```

| File | Job |
|---|---|
| `server.py` | Web server, API, media files with seeking, HLS proxy for browsers that enforce CORS |
| `provider.py` | Video source. Replace this one |
| `picks.py` | IMDb table, row rules (`ROWS`), taste model, history (`state/ledger.sqlite`) |
| `home.py` | Builds the home screen, genre pages and search |
| `meta.py`, `studio.py`, `crew.py` | Plots, cast, trailers and images; studio badges; directors |
| `credits.py` | Finds where the end credits start by reading frames from the stream |
| `lgtv.py`, `samsung.py`, `voice.py` | TV remote control and a voice shortcut |
| `build_apps.py`, `devmode_renew.py` | TV app packages; keeps LG Developer Mode alive |
| `web/movies.html` | The whole front end in one file. Plain ES5, because older TVs run old browsers |

All data lives in `state/`, which Git ignores.

## API

| Request | Answer |
|---|---|
| `GET /api/home` | Hero and rows |
| `GET /api/details?id=` | Plot, cast, trailer, similar titles |
| `GET /api/stream?id=[&s=&e=]` | Stream address, resume position, subtitles, episodes |
| `GET /api/episodes?id=` · `/api/genre?g=` · `/api/search?q=` | Episode list · genre page · search |
| `GET /api/trailer?id=` · `/api/credits?id=&s=&e=` | Trailer address · start of the end credits |
| `GET /img?id=&t=poster\|backdrop\|logo&w=` · `/api/sub?u=` | Images · subtitles |
| `POST /api/progress?id=&s=&e=&t=&d=` | Save the position |
| `POST /api/seen` · `/api/rate?v=1\|-1` · `/api/later?v=1\|0` · `/api/dismiss` (all with `id=`) | Watched · thumbs · Watch later · dismiss new episodes |
| `GET /api/voice?k=&q=play+...` | Voice shortcut, needs `voice_token` |

**Viewers:** add `"profiles": {"alex": "Alex"}` to `config.json` and open `http://<PC address>:8743/alex` once on that device. Alex
then has their own history and recommendations.

## Tests

```
pip install pytest
python -m pytest -q
```

Most tests need the IMDb data and are skipped without it. They use a scratch history, never yours.

## Data and credits

- IMDb datasets are for personal, non-commercial use: <https://developer.imdb.com/non-commercial-datasets/>. Plots, stills and
  trailers come from IMDb's undocumented web API, which can change without notice.
- Logos come from Wikidata and Wikimedia Commons and belong to their owners.
- The player is [hls.js](https://github.com/video-dev/hls.js) (Apache 2.0).
