"""Create a private playlist from matches.json, then read it back to verify the order.

Usage:
  py build.py "<playlist title>" [--overrides overrides.json]

The overrides file replaces picks you changed after reviewing match.py's results.
It maps song number to videoId, for example {"3": "<videoId>"}.
"""
import argparse
import json
import pathlib
import re
import sys
from collections import Counter

from ytmusicapi import YTMusic

HERE = pathlib.Path(__file__).parent
AUTH = pathlib.Path.home() / ".ytmusic" / "browser.json"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("title")
    ap.add_argument("--overrides", type=pathlib.Path, help="JSON file of song number -> videoId")
    args = ap.parse_args()

    safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", args.title).strip(" .")
    if not safe_title:
        sys.exit("The title needs at least one letter or number.")
    result = HERE / f"{safe_title}.playlist.json"
    if result.exists():
        sys.exit(f"Refusing to run: {result} exists, so the playlist was already created.")

    matches = json.loads((HERE / "matches.json").read_text(encoding="utf-8"))
    overrides = {}
    if args.overrides:
        overrides = {int(n): v for n, v in json.loads(args.overrides.read_text(encoding="utf-8")).items()}
    unknown = [n for n in overrides if not 1 <= n <= len(matches)]
    if unknown:
        sys.exit(f"Overrides for songs that aren't in matches.json: {unknown}")

    ids = [overrides.get(i) or (m["candidates"][0]["videoId"] if m["candidates"] else None)
           for i, m in enumerate(matches, 1)]
    unmatched = [i for i, v in enumerate(ids, 1) if not v]
    if not ids or unmatched:
        sys.exit(f"No match for songs {unmatched}. Add them to an overrides file." if ids else "matches.json is empty.")
    repeated = [v for v, n in Counter(ids).items() if n > 1]
    if repeated:
        sys.exit(f"Duplicate songs: {[i for i, v in enumerate(ids, 1) if v in repeated]}. Fix songs.txt or add overrides.")

    yt = YTMusic(str(AUTH))
    playlist_id = yt.create_playlist(args.title, "", privacy_status="PRIVATE", video_ids=ids)
    if not isinstance(playlist_id, str):
        sys.exit(f"Create failed: {str(playlist_id)[:300]}")
    result.write_text(json.dumps({"playlistId": playlist_id, "videoIds": ids}, indent=2), encoding="utf-8")

    tracks = yt.get_playlist(playlist_id, limit=None)["tracks"]
    actual = [t.get("videoId") for t in tracks]
    print("Playlist:", f"https://music.youtube.com/playlist?list={playlist_id}")
    print("Tracks:", len(actual), "| order matches:", actual == ids)
    for i, (want, t) in enumerate(zip(ids, tracks), 1):
        artists = ", ".join(a["name"] for a in t.get("artists") or [])
        flag = "" if t.get("videoId") == want and t.get("isAvailable", True) else "  <-- CHECK"
        print(f"{i:2} {artists} - {t.get('title')} {t.get('duration')}{flag}")


if __name__ == "__main__":
    main()
