"""Find songs in a Spotify album/playlist that a YouTube Music playlist lacks, match them, optionally add.

Usage:
  py spotify_sync.py <spotify_url> <ytm_playlist_id> <out.json>            # read-only: diff + match
  py spotify_sync.py --add <out.json> <ytm_playlist_id> [--include N,N]    # add confident matches (+ listed flagged ones)
"""
import json
import os
import pathlib
import re
import sys
import time
import unicodedata
import urllib.request
from difflib import SequenceMatcher

from ytmusicapi import YTMusic

AUTH = pathlib.Path.home() / ".ytmusic" / "browser.json"
VERSION_WORDS = ("live", "remix", "karaoke", "tribute", "cover", "instrumental",
                 "acoustic", "demo", "re-recorded", "rerecorded", "sped up", "slowed")
CONFIDENT = 1.6   # title+artist score threshold
DUR_TOL = 8       # seconds


def norm(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"\(.*?\)|\[.*?\]| - .*$", "", text.lower().replace("&", "and"))
    return re.sub(r"[^a-z0-9 ]", "", text).strip()


def sim(a, b):
    return SequenceMatcher(None, norm(a), norm(b)).ratio()


def spotify_tracks(url):
    kind, sid = re.search(r"open\.spotify\.com/(?:intl-\w+/)?(album|playlist)/(\w+)", url).groups()
    req = urllib.request.Request(f"https://open.spotify.com/embed/{kind}/{sid}",
                                 headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
    data = json.loads(re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
                                html, re.S).group(1))
    ent = data["props"]["pageProps"]["state"]["data"]["entity"]
    tracks = [{"artist": t.get("subtitle", "").replace(" ", " "), "title": t["title"],
               "dur": round((t.get("duration") or 0) / 1000)} for t in ent.get("trackList", [])]
    return ent.get("name"), tracks


def first_artist(a):
    return re.split(r",|&| feat\.? | x | vs\.? ", a, flags=re.I)[0]


def already_has(sp, existing):
    for e in existing:
        if sim(sp["title"], e["title"]) > 0.85 and sim(first_artist(sp["artist"]), first_artist(e["artists"])) > 0.7:
            return e
    return None


def score(sp, r):
    artists = ", ".join(a["name"] for a in r.get("artists") or [])
    title = r.get("title") or ""
    a = first_artist(sp["artist"])
    s = sim(sp["title"], title) + max(sim(a, artists), 1.0 if norm(a) and norm(a) in norm(artists) else 0)
    if any(w in title.lower() and w not in sp["title"].lower() for w in VERSION_WORDS):
        s -= 0.5
    return s, artists


def match(yt, sp):
    q = f"{re.sub(r' - .*$', '', sp['title'])} {first_artist(sp['artist'])}"
    best = []
    for filt in ("songs", "videos"):
        for r in yt.search(q, filter=filt, limit=10):
            if not r.get("videoId"):
                continue
            s, artists = score(sp, r)
            dur = r.get("duration_seconds")
            ddiff = abs(dur - sp["dur"]) if dur and sp["dur"] else None
            if ddiff is not None and ddiff > DUR_TOL:
                s -= min(0.4, ddiff / 60)
            best.append({"videoId": r["videoId"], "title": r.get("title"), "artists": artists,
                         "album": (r.get("album") or {}).get("name"), "dur": dur, "ddiff": ddiff,
                         "type": filt, "score": round(s, 2)})
        if best and max(b["score"] for b in best) >= CONFIDENT:
            break  # songs results were good enough; skip video search
    best.sort(key=lambda b: (b["score"], b["type"] == "songs"), reverse=True)
    return best[:4]


def read_playlist(yt, pid):
    pl = yt.get_playlist(pid, limit=None)
    return pl, [{"videoId": t.get("videoId"), "title": t.get("title") or "",
                 "artists": ", ".join(a["name"] for a in t.get("artists") or [])} for t in pl["tracks"]]


def cmd_match(url, pid, out):
    yt = YTMusic(str(AUTH))
    name, sp = spotify_tracks(url)
    pl, existing = read_playlist(yt, pid)
    have_ids = {e["videoId"] for e in existing}
    print(f"Spotify '{name}': {len(sp)} tracks | YTM '{pl['title']}': {len(existing)} tracks\n")
    results = []
    for i, t in enumerate(sp, 1):
        hit = already_has(t, existing)
        row = {"n": i, **t}
        if hit:
            row["status"] = "have"
            row["have"] = f"{hit['artists']} - {hit['title']}"
        else:
            cands = match(yt, t)
            row["candidates"] = cands
            top = cands[0] if cands else None
            if top and top["videoId"] in have_ids:
                row["status"] = "have"
                row["have"] = f"{top['artists']} - {top['title']} (same video)"
            elif top and top["score"] >= CONFIDENT and (top["ddiff"] is None or top["ddiff"] <= DUR_TOL):
                row["status"] = "add"
            else:
                row["status"] = "flag"
            time.sleep(0.3)
        results.append(row)
        c = (row.get("candidates") or [{}])[0]
        detail = row.get("have") or f"{c.get('artists')} - {c.get('title')} [{c.get('type')}, {c.get('score')}, Δ{c.get('ddiff')}s]"
        print(f"{i:3} {row['status']:4} | {t['artist']} - {t['title']} => {detail}")
    pathlib.Path(out).write_text(json.dumps({"spotify": name, "playlist": pid, "rows": results},
                                            indent=1, ensure_ascii=False), encoding="utf-8")
    counts = {s: sum(r["status"] == s for r in results) for s in ("have", "add", "flag")}
    print(f"\n{counts} -> {out}")


def cmd_add(out, pid, include):
    data = json.loads(pathlib.Path(out).read_text(encoding="utf-8"))
    assert data["playlist"] == pid, "playlist id does not match the match file"
    rows = [r for r in data["rows"] if r["status"] == "add" or r["n"] in include]
    ids = []
    for r in rows:
        pick = r.get("pick", 0)
        ids.append(r["candidates"][pick]["videoId"])
    yt = YTMusic(str(AUTH))
    before_ids = {e["videoId"] for e in read_playlist(yt, pid)[1]}
    ids = [v for v in dict.fromkeys(ids) if v not in before_ids]
    print(f"Adding {len(ids)} songs...")
    resp = yt.add_playlist_items(pid, ids, duplicates=False)
    print("status:", resp.get("status") if isinstance(resp, dict) else resp)
    time.sleep(2)
    after_ids = {e["videoId"] for e in read_playlist(yt, pid)[1]}
    missing = [v for v in ids if v not in after_ids]
    print(f"Playlist now {len(after_ids)} unique videos; not found after add: {missing or 'none'}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "--add":
        inc = set()
        if "--include" in a:
            inc = {int(x) for x in a[a.index("--include") + 1].split(",") if x}
        cmd_add(a[1], a[2], inc)
    else:
        cmd_match(*a)
