# ytmusic-tools

Python scripts for building YouTube Music playlists and finding new music. They use [ytmusicapi](https://github.com/sigma67/ytmusicapi), an unofficial library, so a change at YouTube can break them.

| Script | What it does | Changes your account? |
|---|---|---|
| `discover.py` | Finds playlists and new songs related to one of your playlists and writes an HTML report | No |
| `match.py` | Searches YouTube Music for each song in `songs.txt` and writes `matches.json` | No |
| `build.py` | Creates a private playlist from `matches.json` | Yes |
| `spotify_sync.py` | Compares a public Spotify album or playlist with a YouTube Music playlist and can add what's missing | Only with `--add` |

## Setup

You need Python 3.10 or later (tested on 3.14). The commands below use `py`, the Windows launcher. On Mac or Linux, use `python3`.

```
py -m pip install -r requirements.txt
```

### Log in

The scripts read your login from `.ytmusic/browser.json` in your home folder, outside this repo. **That file gives access to your account, so never commit or share it.**

1. Create a folder called `.ytmusic` in your home folder.
2. Open https://music.youtube.com in Firefox while signed in.
3. Press F12, open the Network tab and filter for `browse`. Click around the site until a POST request to `browse` appears.
4. Right-click the request and copy its request headers.
5. Run `ytmusicapi browser --file <home folder>/.ytmusic/browser.json` and paste the headers when asked.
6. If the new file has no `authorization` entry, add this line to it. ytmusicapi needs it to recognize a browser login and replaces the value on each request.

   ```
   "authorization": "SAPISIDHASH placeholder",
   ```

When the login expires, repeat these steps.

## Use

### Find related playlists and songs

```
py discover.py "<playlist URL or ID>"
```

The report is saved as `discovery/<playlist title>.html`, with the raw data next to it as `.json`. Responses are cached in `.ytmusic/discovery_cache` in your home folder. Delete that folder to get fresh results.

Options: `--seeds` (songs to explore, default 30), `--max-playlists` (default 150), `--radio` (default 5) and `--query "extra search"`.

YouTube Music's own related playlists and suggestions are only available for playlists you own.

### Build a playlist from a list of songs

1. Create `songs.txt` with one `Artist | Title` per line.
2. Run `py match.py` and review the matches it prints. Low scores are often covers or the wrong song.
3. To change a pick, put the song number and the videoId you want in a JSON file, such as `{"3": "<videoId>"}`.
4. Run `py build.py "<playlist title>" --overrides overrides.json`. Leave out `--overrides` if you have no changes.

### Add missing songs from Spotify

```
py spotify_sync.py "<Spotify URL>" <YouTube Music playlist ID> out.json
py spotify_sync.py --add out.json <YouTube Music playlist ID> --include 4,17
```

The first command only compares and matches. Each song is marked `have`, `add` or `flag`. The second adds the `add` songs, plus any flagged ones you list with `--include`. Spotify playlists must be public.

## What stays out of the repo

`.gitignore` blocks every file except the ones listed in it. To commit a new file, add it there first.
