"""Pilot: find playlists and new songs related to one of your YouTube Music playlists.

Read-only: never changes your account. API responses are cached in ~/.ytmusic/discovery_cache.

Usage:
  py discover.py <playlist url or id> [--seeds 30] [--radio 5] [--max-playlists 150] [--query "extra search"]

Writes discovery/<playlist title>.html (report) and discovery/<playlist title>.json (data).
"""
import argparse
import datetime
import hashlib
import html
import json
import math
import pathlib
import random
import re
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from ytmusicapi import YTMusic

HERE = pathlib.Path(__file__).parent
OUT = HERE / "discovery"
CACHE = pathlib.Path.home() / ".ytmusic" / "discovery_cache"
AUTH = pathlib.Path.home() / ".ytmusic" / "browser.json"
ATV = "MUSIC_VIDEO_TYPE_ATV"
RECENT_BOOST = {2026: 1.5, 2025: 1.2}  # favor recent releases (written Dec 2026)
NEW_ARTIST_BOOST = 1.3
WORKERS = 4


# ---------- helpers ----------

def call(name, fn, *a, **kw):
    """Cached API call. Failures return None and are not cached."""
    key = hashlib.sha1(json.dumps([name, a, kw], sort_keys=True).encode()).hexdigest()
    f = CACHE / f"{key}.json"
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    err = None
    for attempt in range(3):
        try:
            r = fn(*a, **kw)
            f.write_text(json.dumps(r), "utf-8")
            return r
        except Exception as e:  # network hiccups, odd pages
            err = f"{type(e).__name__}: {str(e)[:150]}"
            time.sleep(1.5 * (attempt + 1))
    print(f"  ! {name} {a}: {err}", file=sys.stderr)
    return None


def norm(s):
    s = unicodedata.normalize("NFKC", s or "").lower().replace("&", "and")
    s = re.sub(r"\(.*?\)|\[.*?\]", "", s)
    s = re.sub(r"\s-\s.*$", "", s)
    s = re.sub(r"\b(feat|ft)\.?\s.*$", "", s)
    s = re.sub(r"[^\w ]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def artists(t):
    return [a["name"] for a in (t.get("artists") or []) if a.get("name")]


def skey(t):
    a = artists(t)
    return f"{norm(a[0]) if a else ''}|{norm(t.get('title'))}"


def slim(t):
    al = t.get("album") if isinstance(t.get("album"), dict) else None
    return {"videoId": t["videoId"], "title": t.get("title"), "artists": artists(t),
            "album": {"name": al.get("name"), "id": al.get("id")} if al else None,
            "videoType": t.get("videoType")}


def pl_id(item):
    pid = item.get("playlistId") or item.get("browseId") or ""
    pid = pid.removeprefix("VL")
    # PL = user playlists, RDCLAK5uy = YouTube Music editorial; skip albums, mixes, channels
    return pid if pid.startswith(("PL", "RDCLAK5uy")) else None


def author_name(a):
    return a.get("name") if isinstance(a, dict) else a


def out_stem(title, pid):
    """File name from the playlist title; adds the id only if another playlist already has that name."""
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title or "").strip(" .")[:100].strip(" .") or pid
    f = OUT / f"{stem}.json"
    if f.exists() and json.loads(f.read_text("utf-8"))["source"]["id"] != pid:
        stem = f"{stem} ({pid})"
    return stem


def pmap(fn, items):
    with ThreadPoolExecutor(WORKERS) as ex:
        return list(ex.map(fn, items))


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("playlist")
    ap.add_argument("--seeds", type=int, default=30, help="source songs to explore one by one")
    ap.add_argument("--radio", type=int, default=5, help="playlist radio samples")
    ap.add_argument("--max-playlists", type=int, default=150)
    ap.add_argument("--query", action="append", default=[], help="extra playlist search")
    args = ap.parse_args()

    CACHE.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(exist_ok=True)
    yt = YTMusic(str(AUTH))
    m = re.search(r"list=([\w-]+)", args.playlist)
    pid = (m.group(1) if m else args.playlist).removeprefix("VL")

    log = lambda *x: print(*x, file=sys.stderr, flush=True)
    src = call("get_playlist", yt.get_playlist, pid, limit=None, related=True, suggestions_limit=50)
    tracks = [t for t in src["tracks"] if t.get("videoId")]
    me = author_name(src.get("author"))
    src_keys = {skey(t) for t in tracks}
    src_vids = {t["videoId"] for t in tracks}
    src_artists = {norm(a) for t in tracks for a in artists(t)}
    log(f"Source: {src['title']} ({len(tracks)} tracks, {len(src_artists)} artists)")

    pools = defaultdict(lambda: {"sources": Counter(), "title": None, "label": None})
    songs = defaultdict(lambda: {"sources": Counter(), "score": 0.0, "item": None})

    def add_pl(item, source):
        p = pl_id(item)
        label = item.get("description") or item.get("author") or ""
        if not p or p == pid or (me and me in str(label)):
            return
        e = pools[p]
        e["sources"][source] += 1
        e["title"] = e["title"] or item.get("title")
        e["label"] = e["label"] or label

    def add_song(t, source, w):
        if not t or not t.get("videoId"):
            return
        vt = t.get("videoType")
        if vt and vt != ATV:  # songs only, no music videos / uploads
            return
        k = skey(t)
        if k.startswith("|") or k in src_keys or t["videoId"] in src_vids:
            return
        e = songs[k]
        e["sources"][source] += 1
        e["score"] += w
        if e["item"] is None or (not e["item"].get("album") and t.get("album")):
            e["item"] = slim(t)

    # 1. Playlist radio: roughly what plays after the playlist; changes every call
    log(f"Playlist radio x{args.radio}")
    for i in range(args.radio):
        w = call(f"radio{i}", yt.get_watch_playlist, playlistId="RDAMPL" + pid, limit=50)
        for t in (w or {}).get("tracks", []):
            add_song(t, "playlist radio", 3.0 / args.radio)

    # 2. Suggestions shelf (owned playlists)
    seen = set()
    for t in src.get("suggestions", []):
        if t.get("videoId") not in seen:
            seen.add(t.get("videoId"))
            add_song(t, "suggestions", 2.0)

    # 3. YTM's related playlists (owned playlists)
    for r in src.get("related", []):
        add_pl(r, "yt related")

    # 4. Per-song: song radio + Related tab (similar songs, recommended playlists, similar artists)
    random.seed(pid)
    seeds = random.sample(tracks, min(args.seeds, len(tracks)))
    log(f"Exploring {len(seeds)} seed songs")

    def seed_work(t):
        w = call("watch", yt.get_watch_playlist, videoId=t["videoId"], limit=25)
        rel = call("related", yt.get_song_related, w["related"]) if w and w.get("related") else None
        return w, rel

    similar_artists = Counter()
    for w, rel in pmap(seed_work, seeds):
        for x in (w or {}).get("tracks", [])[1:]:
            add_song(x, "song radio", 0.5)
        for sec in rel or []:
            title = (sec.get("title") or "").lower()
            for c in sec.get("contents") or []:
                if "might also like" in title:
                    add_song(c, "song related", 1.0)
                elif "playlist" in title:
                    add_pl(c, "song related")
                elif "similar artists" in title and c.get("title"):
                    similar_artists[c["title"]] += 1

    # 5. Community playlist search
    top_artists = [a for a, _ in Counter(artists(t)[0] for t in tracks if artists(t)).most_common(5)]
    queries = [src["title"]] + top_artists
    queries += [f"{artists(t)[0]} {t['title']}" for t in seeds[:6] if artists(t)] + args.query
    log(f"Searching community playlists: {len(queries)} queries")
    for res in pmap(lambda q: call("search", yt.search, q, filter="community_playlists", limit=20), queries):
        for r in res or []:
            add_pl(r, "search")

    # Fetch candidate playlists (multi-signal hits first)
    prio = {"yt related": 0, "song related": 1, "search": 2}
    ranked = sorted(pools, key=lambda p: (-sum(pools[p]["sources"].values()),
                                          min(prio[s] for s in pools[p]["sources"]), p))
    ranked = ranked[:args.max_playlists]
    log(f"Fetching {len(ranked)} of {len(pools)} candidate playlists")
    fetched = dict(zip(ranked, pmap(lambda p: call("get_playlist", yt.get_playlist, p, limit=200), ranked)))

    # Score playlists
    plist = []
    for p, d in fetched.items():
        if not d or not d.get("tracks"):
            continue
        name = author_name(d.get("author"))
        if me and name == me:
            continue
        T = [t for t in d["tracks"] if t.get("videoId")]
        if len(T) < 8:
            continue
        keys = {skey(t) for t in T}
        vids = {t["videoId"] for t in T}
        matched = {skey(t) for t in tracks if skey(t) in keys or t["videoId"] in vids}
        is_src_artist = lambda t: any(norm(a) in src_artists for a in artists(t))
        artist_tracks = [t for t in T if skey(t) not in src_keys and is_src_artist(t)]
        new_tracks = [t for t in T if skey(t) not in src_keys and not is_src_artist(t)]
        plist.append({
            "id": p, "title": d.get("title"), "author": name or "YouTube Music",
            "n": len(T), "total": d.get("trackCount"),
            "atv": sum(t.get("videoType") == ATV for t in T) / len(T),
            "matched": matched, "artist_tracks": len(artist_tracks),
            "new_tracks": len(new_tracks),
            "new_artists": len({norm(a) for t in new_tracks for a in artists(t)}),
            "sources": dict(pools[p]["sources"]), "tracks": T,
        })

    df = Counter(k for pl in plist for k in pl["matched"])
    N = max(len(plist), 1)
    for pl in plist:
        song_w = sum(math.log(1 + N / df[k]) for k in pl["matched"])  # rare shared songs count more
        rel = (song_w + 0.5 * math.sqrt(pl["artist_tracks"])) / math.sqrt(max(pl["n"], 20)) * pl["atv"]
        pl["relevance"] = rel
        pl["new_share"] = pl["new_tracks"] / pl["n"]
        pl["score"] = rel * (0.5 + pl["new_share"])  # relevant AND has something new
    plist.sort(key=lambda x: -x["score"])

    # Songs from the best playlists
    top = [pl for pl in plist[:20] if pl["score"] > 0]
    mx = top[0]["score"] if top else 1
    for pl in top:
        for t in pl["tracks"]:
            add_song(t, "top playlists", 2.0 * pl["score"] / mx)

    # Release years for the leading candidates
    cand = sorted(songs.values(), key=lambda e: -e["score"])[:120]
    album_ids = sorted({e["item"]["album"]["id"] for e in cand
                        if e["item"].get("album") and e["item"]["album"].get("id")})
    log(f"Looking up {len(album_ids)} album years")
    years = dict(zip(album_ids, pmap(lambda a: (call("get_album", yt.get_album, a) or {}).get("year"), album_ids)))
    for e in cand:
        y = years.get((e["item"].get("album") or {}).get("id"))
        e["year"] = int(y) if y and str(y).isdigit() else None
        e["new_artist"] = not any(norm(a) in src_artists for a in e["item"]["artists"])
        e["final"] = e["score"] * RECENT_BOOST.get(e["year"], 1.0) * (NEW_ARTIST_BOOST if e["new_artist"] else 1.0)
    cand.sort(key=lambda e: -e["final"])

    write_report(pid, src, tracks, pools, fetched, plist, cand, similar_artists, songs)


def pick(cands, cond, n, per_artist=2):
    out, count = [], Counter()
    for e in cands:
        lead = (e["item"]["artists"] or ["?"])[0]
        if cond(e) and count[lead] < per_artist:
            out.append(e)
            count[lead] += 1
        if len(out) == n:
            break
    return out


CSS = """
:root{--bg:#fbfaf8;--fg:#1d1b19;--mute:#6b655e;--line:#e4dfd8;--link:#a3172b;--chip:#f0ece6}
@media (prefers-color-scheme:dark){:root{--bg:#171513;--fg:#ece8e3;--mute:#a59e95;--line:#35312c;--link:#ff8f9c;--chip:#26231f}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:40px 20px 80px}
h1{font-size:2rem;line-height:1.2;margin:0 0 8px;text-wrap:balance}
h2{font-size:1.3rem;margin:48px 0 4px}
p{margin:0 0 12px}
.mute{color:var(--mute);font-size:.9rem}
a{color:var(--link);text-decoration:none}
a:hover{text-decoration:underline}
a:focus-visible{outline:2px solid var(--link);outline-offset:2px}
nav{display:flex;flex-wrap:wrap;gap:8px;margin:20px 0 0}
nav a{background:var(--chip);border-radius:6px;padding:8px 12px;font-size:.9rem}
ol{list-style:none;margin:16px 0 0;padding:0}
li{display:grid;grid-template-columns:2.2rem minmax(0,1fr) auto;gap:0 8px;padding:12px 0;border-top:1px solid var(--line);overflow-wrap:anywhere}
.n{color:var(--mute);font-variant-numeric:tabular-nums}
.t{font-weight:600}
.y{color:var(--mute);font-variant-numeric:tabular-nums}
.songs li{padding:8px 0}
"""

SIGNAL_NAMES = {"yt related": "YouTube Music's related playlists", "song related": "songs' Related tabs",
                "search": "playlist search", "song radio": "song radio", "playlist radio": "playlist radio",
                "suggestions": "Suggestions", "top playlists": "top playlists"}


def esc(s):
    return html.escape(str(s if s is not None else ""))


def link(url, text):
    return f'<a href="{esc(url)}" target="_blank" rel="noopener">{esc(text)}</a>'


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def write_report(pid, src, tracks, pools, fetched, plist, cand, similar_artists, songs):
    src_titles = {skey(t): t.get("title") for t in tracks}
    name = lambda s: SIGNAL_NAMES.get(s, s)
    tally = lambda c: ", ".join(f"{esc(name(k))} {v}" for k, v in c.most_common()) or "none"

    def playlist_items():
        out = []
        for i, pl in enumerate(plist[:15], 1):
            ex = ", ".join(sorted(src_titles.get(k) or k for k in pl["matched"])[:3])
            facts = [plural(len(pl["matched"]), "shared song"), plural(pl["new_artists"], "new artist"),
                     plural(pl["artist_tracks"], "other song") + " by your artists"]
            via = ", ".join(name(s) for s in pl["sources"])
            out.append(
                f'<li><span class="n">{i}</span><div>'
                f'<div class="t">{link("https://music.youtube.com/playlist?list=" + pl["id"], pl["title"])}</div>'
                f'<div>{esc(" · ".join(facts))}</div>'
                f'<div class="mute">By {esc(pl["author"])}. Found through {esc(via)}.'
                f'{" Shared songs include " + esc(ex) + "." if ex else ""}</div>'
                f'</div><span class="y">{plural(pl["total"] or pl["n"], "track")}</span></li>')
        return "\n".join(out)

    def song_section(anchor, title, rows):
        items = []
        for i, e in enumerate(rows, 1):
            it = e["item"]
            sig = ", ".join(f"{name(k)} ×{v}" for k, v in e["sources"].most_common())
            items.append(
                f'<li><span class="n">{i}</span><div>'
                f'<span class="t">{link("https://music.youtube.com/watch?v=" + it["videoId"], it["title"])}</span> '
                f'{esc(", ".join(it["artists"]))}<div class="mute">{esc(sig)}</div></div>'
                f'<span class="y">{e["year"] or ""}</span></li>')
        body = f'<ol class="songs">{"".join(items)}</ol>' if items else '<p class="mute">None found.</p>'
        return f'<h2 id="{anchor}">{esc(title)}</h2>{body}'

    pl_src = Counter(s for p in pools.values() for s in p["sources"])
    song_src = Counter(s for e in songs.values() for s in e["sources"])
    top_pl_src = Counter(s for pl in plist[:15] for s in pl["sources"])
    top_song_src = Counter(s for e in cand[:40] for s in e["sources"])
    similar = ", ".join(f"{a} ({c})" for a, c in similar_artists.most_common(15))

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Discovery: {esc(src['title'])}</title>
<style>{CSS}</style>
</head>
<body>
<main>
<h1>Discovery: {esc(src['title'])}</h1>
<p class="mute">Based on {link("https://music.youtube.com/playlist?list=" + pid, "your playlist")} of {len(tracks)} tracks. Run {datetime.date.today()}.</p>
<nav><a href="#playlists">Playlists</a><a href="#new-artists">New artists</a><a href="#recent">Recent releases</a><a href="#known">Artists you have</a><a href="#method">How it was found</a></nav>
<h2 id="playlists">Recommended playlists</h2>
<p class="mute">Ranked by how many of your songs each one shares, with rarer songs counting more, and by how much of it is new to you.</p>
<ol>
{playlist_items()}
</ol>
{song_section("new-artists", "Songs by new artists", pick(cand, lambda e: e["new_artist"], 25))}
{song_section("recent", "Recent releases (2025–2026)", pick(cand, lambda e: (e["year"] or 0) >= 2025, 15))}
{song_section("known", "New songs from artists already on the playlist", pick(cand, lambda e: not e["new_artist"], 10))}
{f'<h2>Similar artists</h2><p>{esc(similar)}</p>' if similar else ''}
<h2 id="method">How it was found</h2>
<p>{len(pools)} candidate playlists found, {len(fetched)} fetched, {len(plist)} usable. {len(songs)} candidate songs. Years are album years, so remasters and compilations can look newer than the song.</p>
<p class="mute">Candidate playlists by source: {tally(pl_src)}.<br>
Top 15 playlists by source: {tally(top_pl_src)}.<br>
Candidate songs by source: {tally(song_src)}.<br>
Top 40 songs by source: {tally(top_song_src)}.</p>
</main>
</body>
</html>
"""
    stem = out_stem(src["title"], pid)
    report = OUT / f"{stem}.html"
    report.write_text(page, "utf-8")
    data = {
        "source": {"id": pid, "title": src["title"], "tracks": len(tracks)},
        "playlists": [{k: (sorted(v) if k == "matched" else v) for k, v in pl.items() if k != "tracks"}
                      for pl in plist],
        "songs": [{**e["item"], "year": e["year"], "new_artist": e["new_artist"], "score": round(e["final"], 3),
                   "sources": dict(e["sources"])} for e in cand],
        "similar_artists": similar_artists.most_common(),
    }
    (OUT / f"{stem}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), "utf-8")
    print(report)


if __name__ == "__main__":
    main()
