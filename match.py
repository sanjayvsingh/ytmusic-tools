"""Search YouTube Music for each line of songs.txt and write matches.json. Read-only."""
import json
import pathlib
import re
import sys
import time
import unicodedata
from difflib import SequenceMatcher

from ytmusicapi import YTMusic

HERE = pathlib.Path(__file__).parent
AUTH = pathlib.Path.home() / ".ytmusic" / "browser.json"
VERSION_WORDS = ("live", "remix", "karaoke", "tribute", "cover", "instrumental",
                 "acoustic", "demo", "re-recorded", "rerecorded", "edit", "version")


def norm(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9 ]", "", text.lower().replace("&", "and")).strip()


def sim(a, b):
    return SequenceMatcher(None, norm(a), norm(b)).ratio()


def score(want_artist, want_title, r):
    artists = ", ".join(a["name"] for a in r.get("artists") or [])
    title = r.get("title") or ""
    s = sim(want_title, title) + max(sim(want_artist, artists),
                                     1.0 if norm(want_artist) in norm(artists) else 0)
    # Penalize variants unless the request itself names one.
    if any(w in title.lower() and w not in want_title.lower() for w in VERSION_WORDS):
        s -= 0.5
    return s


def summarize(r, s):
    return {
        "videoId": r.get("videoId"),
        "title": r.get("title"),
        "artists": ", ".join(a["name"] for a in r.get("artists") or []),
        "album": (r.get("album") or {}).get("name"),
        "duration": r.get("duration"),
        "score": round(s, 2),
    }


def main():
    yt = YTMusic(str(AUTH))
    matches = []
    for line in (HERE / "songs.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        artist, title = [p.strip() for p in line.split("|", 1)]
        results = yt.search(f"{title} {artist}", filter="songs", limit=10)
        ranked = sorted(((score(artist, title, r), r) for r in results if r.get("videoId")),
                        key=lambda p: p[0], reverse=True)
        candidates = [summarize(r, s) for s, r in ranked[:4]]
        matches.append({"artist": artist, "title": title, "candidates": candidates})
        time.sleep(0.3)

    (HERE / "matches.json").write_text(json.dumps(matches, indent=2, ensure_ascii=False), encoding="utf-8")
    for i, m in enumerate(matches, 1):
        c = (m["candidates"] or [{}])[0]
        print(f"{i:2} {c.get('score', 0):>4} | {m['artist']} - {m['title']} => "
              f"{c.get('artists')} - {c.get('title')} [{c.get('album')}] {c.get('duration')}")


if __name__ == "__main__":
    sys.exit(main())
