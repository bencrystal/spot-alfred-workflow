#!/usr/bin/env python3
"""spot — control Spotify from Alfred without bringing the app forward.

  spot.py filter [--shuffle] "<query>"   -> Alfred script-filter JSON
  spot.py do '<json arg>'                -> perform an action, print notification text
  spot.py login | refresh-playlists | fetch-art <url>...
"""
import base64, hashlib, http.server, json, os, random, re, secrets, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request, webbrowser

HOME = os.path.expanduser("~")
DATA = os.environ.get("alfred_workflow_data") or HOME + "/Library/Application Support/Alfred/Workflow Data/com.bencrystal.spot"
CACHE = os.environ.get("alfred_workflow_cache") or HOME + "/Library/Caches/com.runningwithcrayons.Alfred/Workflow Data/com.bencrystal.spot"
WF_DIR = os.path.dirname(os.path.abspath(__file__))
ICONS = os.path.join(WF_DIR, "icons")
CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
MARKET = os.environ.get("SPOTIFY_MARKET", "US") or "US"
REDIRECT_URI = (os.environ.get("SPOTIFY_REDIRECT_URI") or "http://127.0.0.1:15298/callback").strip()
try:
    REDIRECT_PORT = urllib.parse.urlparse(REDIRECT_URI).port or 15298
except ValueError:
    REDIRECT_PORT = 15298
SCOPES = ("user-read-playback-state user-modify-playback-state user-read-currently-playing "
          "user-library-read user-library-modify playlist-read-private playlist-read-collaborative "
          "user-follow-modify user-read-private")
AUTH_FILE = os.path.join(DATA, "auth.json")
PLAYLISTS_FILE = os.path.join(DATA, "playlists.json")
SEARCH_TTL = 600
PLAYLISTS_TTL = 6 * 3600

for d in (DATA, CACHE, os.path.join(CACHE, "art"), os.path.join(CACHE, "search")):
    os.makedirs(d, exist_ok=True)


# ---------------------------------------------------------------- helpers
def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def log(msg):
    try:
        lp = os.path.join(CACHE, "spot.log")
        if os.path.exists(lp) and os.path.getsize(lp) > 200000:
            os.remove(lp)
        with open(lp, "a") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def icon(name):
    return {"path": os.path.join(ICONS, name + ".png")}


def spawn(*args):
    """Run a detached copy of this script in the background."""
    subprocess.Popen([sys.executable, os.path.abspath(__file__)] + list(args),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def osa(script):
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())
    return r.stdout.strip()


def spotify_running():
    try:
        return osa('tell application "System Events" to (name of processes) contains "Spotify"') == "true"
    except RuntimeError:
        return False


def uri_id(uri):
    return uri.rsplit(":", 1)[-1]


def web_url(uri):
    parts = uri.split(":")
    if parts[1] == "user" and parts[-1] == "collection":
        return "https://open.spotify.com/collection/tracks"
    return "https://open.spotify.com/%s/%s" % (parts[1], parts[2])


# ---------------------------------------------------------------- auth / API
def _token_post(fields):
    if CLIENT_SECRET:
        basic = base64.b64encode(("%s:%s" % (CLIENT_ID, CLIENT_SECRET)).encode()).decode()
    else:
        fields = dict(fields, client_id=CLIENT_ID)  # public (PKCE-only) client
        basic = None
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request("https://accounts.spotify.com/api/token", data=data)
    if basic:
        req.add_header("Authorization", "Basic " + basic)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def app_token():
    path = os.path.join(CACHE, "app_token.json")
    tok = read_json(path, {})
    if tok.get("expires_at", 0) > time.time() + 30:
        return tok["access_token"]
    if not CLIENT_ID:
        raise RuntimeError("Add your Spotify Client ID in Configure Workflow")
    if not CLIENT_SECRET:
        raise RuntimeError("Run `spot login` first (or add a Client Secret in Configure Workflow)")
    j = _token_post({"grant_type": "client_credentials"})
    j["expires_at"] = time.time() + j.get("expires_in", 3600)
    write_json(path, j)
    return j["access_token"]


def user_auth():
    return read_json(AUTH_FILE, None)


def user_token():
    a = user_auth()
    if not a or not a.get("refresh_token"):
        return None
    if a.get("expires_at", 0) > time.time() + 30:
        return a["access_token"]
    try:
        j = _token_post({"grant_type": "refresh_token", "refresh_token": a["refresh_token"], "client_id": CLIENT_ID})
    except urllib.error.HTTPError as e:
        if e.code in (400, 401):
            os.remove(AUTH_FILE)
            return None
        raise
    a["access_token"] = j["access_token"]
    a["expires_at"] = time.time() + j.get("expires_in", 3600)
    if j.get("refresh_token"):
        a["refresh_token"] = j["refresh_token"]
    write_json(AUTH_FILE, a)
    return a["access_token"]


def api(path, params=None, method="GET", body=None, user=False):
    """Call the Web API. Returns (status, json|None). user=True requires a login."""
    tok = user_token() if (user or user_auth()) else None
    if tok is None:
        if user:
            return 401, {"error": {"message": "login needed"}}
        tok = app_token()
    url = "https://api.spotify.com/v1" + path
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + tok)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            try:
                return r.status, (json.loads(raw) if raw.strip() else None)
            except ValueError:
                return r.status, None
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, None


def market_param():
    return {"market": "from_token"} if user_auth() else {"market": MARKET}


# ---------------------------------------------------------------- data
def cached_search(q, types):
    key = hashlib.sha1(("%s|%s|%s" % (q.lower(), types, bool(user_auth()))).encode()).hexdigest()
    path = os.path.join(CACHE, "search", key + ".json")
    c = read_json(path)
    if c and c.get("t", 0) > time.time() - SEARCH_TTL:
        return c["r"]
    params = {"q": q, "type": types, "limit": 6}
    params.update(market_param())
    st, r = api("/search", params)
    if st != 200:
        raise RuntimeError((r or {}).get("error", {}).get("message", "HTTP %s" % st))
    write_json(path, {"t": time.time(), "r": r})
    return r


def user_playlists():
    pl = read_json(PLAYLISTS_FILE, {})
    if user_auth() and pl.get("t", 0) < time.time() - PLAYLISTS_TTL:
        spawn("refresh-playlists")
    return pl.get("items", [])


def refresh_playlists():
    if not user_auth():
        return
    items, url = [], "/me/playlists"
    params = {"limit": 50}
    for _ in range(20):
        st, r = api(url, params, user=True)
        if st != 200 or not r:
            break
        for p in r.get("items") or []:
            if not p:
                continue
            items.append({"name": p["name"], "uri": p["uri"], "owner": (p.get("owner") or {}).get("display_name", ""),
                          "tracks": (p.get("tracks") or {}).get("total", 0), "images": p.get("images") or []})
        if not r.get("next"):
            break
        url, params = r["next"].replace("https://api.spotify.com/v1", ""), None
    write_json(PLAYLISTS_FILE, {"t": time.time(), "items": items})


# ---------------------------------------------------------------- artwork
def art_path(images, missing):
    """Return a local icon path for the smallest image; queue a download when absent."""
    imgs = [i for i in (images or []) if i and i.get("url")]
    if not imgs:
        return None
    imgs.sort(key=lambda i: i.get("width") or 10 ** 6)
    url = imgs[0]["url"]
    p = os.path.join(CACHE, "art", hashlib.sha1(url.encode()).hexdigest() + ".jpg")
    if os.path.exists(p):
        return p if os.path.getsize(p) > 0 else None
    missing.append(url)
    return None


def fetch_art(urls):
    for url in urls:
        p = os.path.join(CACHE, "art", hashlib.sha1(url.encode()).hexdigest() + ".jpg")
        if os.path.exists(p):
            continue
        try:
            with urllib.request.urlopen(url, timeout=8) as r:
                data = r.read()
        except Exception:
            data = b""
        with open(p + ".tmp", "wb") as f:
            f.write(data)
        os.replace(p + ".tmp", p)


# ---------------------------------------------------------------- player state
def player_state():
    if not spotify_running():
        return None
    try:
        out = osa('''tell application "Spotify"
set t to ""
try
set t to (name of current track) & "\n" & (artist of current track) & "\n" & (album of current track) & "\n" & (id of current track)
end try
return (player state as text) & "\n" & (shuffling as text) & "\n" & (repeating as text) & "\n" & (sound volume as text) & "\n" & t
end tell''')
    except RuntimeError:
        return None
    parts = out.split("\n")
    s = {"state": parts[0], "shuffle": parts[1] == "true", "repeat": parts[2] == "true", "volume": parts[3]}
    if len(parts) >= 8:
        s.update({"name": parts[4], "artist": parts[5], "album": parts[6], "uri": parts[7]})
    return s


# ---------------------------------------------------------------- items
TYPE_WORDS = {
    "artist": "artist", "a": "artist", "ar": "artist", "art": "artist",
    "album": "album", "al": "album", "alb": "album",
    "playlist": "playlist", "pl": "playlist", "p": "playlist", "list": "playlist",
    "track": "track", "t": "track", "song": "track", "s": "track", "tr": "track",
    "play": None, "shuf": None, "shuffle": None, "sh": None,
}
TYPE_LABEL = {"artist": "Artist", "album": "Album", "playlist": "Playlist", "track": "Song"}


def play_item(title, subtitle, uri, kind, ikon, shuffle_default, context=None, extra_sub=""):
    base = {"action": "play", "uri": uri, "type": kind, "name": title}
    if context:
        base["context"] = context
    a_play = dict(base, shuffle=False)
    a_shuf = dict(base, shuffle=True)
    main, alt = (a_shuf, a_play) if shuffle_default else (a_play, a_shuf)
    verb_main = "Shuffle" if shuffle_default else "Play"
    verb_alt = "Play in order" if shuffle_default else "Shuffle"
    logged = bool(user_auth())
    mods = {
        "cmd": {"arg": json.dumps(alt), "subtitle": "%s %s" % (verb_alt, title)},
        "alt": {"arg": json.dumps({"action": "open", "uri": uri, "name": title}), "subtitle": "Show %s in Spotify" % title},
    }
    if kind == "track":
        mods["ctrl"] = {"arg": json.dumps({"action": "queue", "uri": uri, "name": title}),
                        "subtitle": "Add to queue" + ("" if logged else " (run `spot login` first)"), "valid": logged}
    if kind in ("track", "album", "artist", "playlist"):
        save_label = {"track": "Add to Liked Songs", "album": "Save album to library",
                      "artist": "Follow artist", "playlist": "Save playlist to library"}[kind]
        mods["shift"] = {"arg": json.dumps({"action": "save", "uri": uri, "type": kind, "name": title}),
                         "subtitle": save_label + ("" if logged else " (run `spot login` first)"), "valid": logged}
    return {
        "title": title,
        "subtitle": "%s · %s%s   ↩ %s  ⌘ %s  ⌥ show" % (TYPE_LABEL.get(kind, kind.title()), subtitle, extra_sub, verb_main.lower(), verb_alt.lower()),
        "arg": json.dumps(main),
        "icon": ikon,
        "text": {"copy": web_url(uri), "largetype": title},
        "mods": mods,
    }


def search_items(q, kind, shuffle_default):
    items, missing = [], []
    ql = q.lower()
    # user's own playlists first (local, instant)
    if kind in (None, "playlist"):
        words = ql.split()
        mine = [p for p in user_playlists() if all(w in p["name"].lower() for w in words)]
        mine.sort(key=lambda p: (not p["name"].lower().startswith(ql), p["name"].lower()))
        for p in mine[: 6 if kind else 3]:
            sub = "by %s · %d tracks" % (p["owner"] or "you", p["tracks"])
            items.append(play_item(p["name"], sub, p["uri"], "playlist",
                                   {"path": art_path(p.get("images"), missing) or icon("playlist")["path"]}, shuffle_default))
        if "liked" in ql or "like songs" in ql or ql in "liked songs":
            items.append(liked_item(shuffle_default))
    types = kind or "artist,album,playlist,track"
    try:
        r = cached_search(q, types)
    except Exception as e:
        if not user_auth():
            items.append(cmd("Log in to Spotify to search", "↩ one-time browser login · %s" % e, "login", "login"))
        else:
            items.append({"title": "Spotify search failed", "subtitle": str(e), "valid": False, "icon": icon("help")})
        return items, missing
    arts = [x for x in (r.get("artists") or {}).get("items") or [] if x]
    albs = [x for x in (r.get("albums") or {}).get("items") or [] if x]
    pls = [x for x in (r.get("playlists") or {}).get("items") or [] if x]
    trs = [x for x in (r.get("tracks") or {}).get("items") or [] if x]
    seen = {i["arg"] for i in items}

    def ai(x):
        f = (x.get("followers") or {}).get("total") or 0
        g = ", ".join((x.get("genres") or [])[:2])
        sub = " · ".join(s for s in [g, "{:,} followers".format(f) if f else ""] if s) or "artist"
        return play_item(x["name"], sub, x["uri"], "artist",
                         {"path": art_path(x.get("images"), missing) or icon("artist")["path"]}, shuffle_default)

    def li(x):
        artist = ", ".join(a["name"] for a in x.get("artists") or [])
        sub = "%s · %s" % (artist, (x.get("release_date") or "")[:4])
        return play_item(x["name"], sub, x["uri"], "album",
                         {"path": art_path(x.get("images"), missing) or icon("album")["path"]}, shuffle_default)

    def pi(x):
        sub = "by %s · %s tracks" % ((x.get("owner") or {}).get("display_name", "?"), (x.get("tracks") or {}).get("total", "?"))
        return play_item(x["name"], sub, x["uri"], "playlist",
                         {"path": art_path(x.get("images"), missing) or icon("playlist")["path"]}, shuffle_default)

    def ti(x):
        artist = ", ".join(a["name"] for a in x.get("artists") or [])
        alb = x.get("album") or {}
        sub = "%s · %s" % (artist, alb.get("name", ""))
        return play_item(x["name"], sub, x["uri"], "track",
                         {"path": art_path(alb.get("images"), missing) or icon("track")["path"]}, shuffle_default,
                         context=alb.get("uri"))

    if kind:
        conv = {"artist": (arts, ai), "album": (albs, li), "playlist": (pls, pi), "track": (trs, ti)}[kind]
        order = [(x, conv[1]) for x in conv[0]]
    else:
        # exact-name matches first, then round-robin across types
        order = []
        exact = [(x, f) for lst, f in ((arts, ai), (albs, li), (pls, pi)) for x in lst if x["name"].lower() == ql]
        order += exact
        lanes = [list(zip(arts[:3], [ai] * 3)), list(zip(albs[:3], [li] * 3)), list(zip(trs[:4], [ti] * 4)), list(zip(pls[:2], [pi] * 2))]
        for i in range(4):
            for lane in lanes:
                if i < len(lane):
                    order.append(lane[i])
    for x, f in order:
        it = f(x)
        if it["arg"] not in seen:
            seen.add(it["arg"])
            items.append(it)
    if not items:
        items.append({"title": "No results for “%s”" % q, "valid": False, "icon": icon("help")})
    return items, missing


def liked_item(shuffle_default):
    uid = (user_auth() or {}).get("user_id")
    if not uid:
        return cmd("Liked Songs", "run `spot login` first", "login", "liked")
    it = play_item("Liked Songs", "your saved tracks", "spotify:user:%s:collection" % uid, "liked", icon("liked"), shuffle_default)
    it["mods"].pop("shift", None)
    return it


def cmd(title, subtitle, action, ikon, **kw):
    a = dict({"action": action}, **kw)
    return {"title": title, "subtitle": subtitle, "arg": json.dumps(a), "icon": icon(ikon)}


def now_playing_item():
    s = player_state()
    if not s:
        return {"title": "Spotify is not running", "subtitle": "↩ launch it in the background", "arg": json.dumps({"action": "launch"}), "icon": icon("nowplaying")}
    if not s.get("name"):
        return cmd("Nothing playing", "Type to search · ↩ play/pause", "playpause", "nowplaying")
    state = {"playing": "▶", "paused": "⏸", "stopped": "⏹"}.get(s["state"], s["state"])
    sub = "%s %s · %s · 🔀 %s · 🔊 %s%%   ↩ play/pause  ⌘ next  ⌥ show" % (
        state, s["album"], s["artist"], "on" if s["shuffle"] else "off", s["volume"])
    return {"title": "%s — %s" % (s["name"], s["artist"]), "subtitle": sub,
            "arg": json.dumps({"action": "playpause"}), "icon": icon("nowplaying"),
            "text": {"copy": web_url(s["uri"]) if s.get("uri", "").startswith("spotify:track") else s["name"], "largetype": "%s\n%s" % (s["name"], s["artist"])},
            "mods": {"cmd": {"arg": json.dumps({"action": "next"}), "subtitle": "Next track"},
                     "alt": {"arg": json.dumps({"action": "open", "uri": s.get("uri", ""), "name": s["name"]}), "subtitle": "Show in Spotify"},
                     "shift": {"arg": json.dumps({"action": "like"}), "subtitle": "Add to Liked Songs"}}}


COMMANDS = [
    # (names, title, subtitle, action, icon)
    (("next", "skip"), "Next track", "⏭", "next", "next"),
    (("prev", "previous", "back"), "Previous track", "⏮", "prev", "prev"),
    (("pause", "stop"), "Pause", "⏸", "pause", "pause"),
    (("play", "resume"), "Play / resume", "▶ — or keep typing to search", "resume", "play"),
    (("pp", "toggle"), "Play / pause", "⏯", "playpause", "playpause"),
    (("shuffle", "shuf"), "Toggle shuffle", "🔀 — or keep typing: shuf <name> shuffles it", "shuffle", "shuffle"),
    (("repeat",), "Toggle repeat", "🔁", "repeat", "repeat"),
    (("like", "love", "heart"), "Like this song", "💚 add the current track to Liked Songs", "like", "liked"),
    (("liked", "likes", "favorites"), "Liked Songs", "play your saved tracks   ⌘ shuffle", "__liked__", "liked"),
    (("vol", "volume"), "Volume", "spot vol <0–100>", "__vol__", "volume"),
    (("mute",), "Mute / unmute", "🔇", "mute", "mute"),
    (("open", "show", "app"), "Open Spotify", "bring the app to the front", "open", "open"),
    (("dev", "device", "devices", "connect", "speaker"), "Devices", "move playback to a Spotify Connect device", "__devices__", "volume"),
    (("login", "auth"), "Log in to Spotify", "one-time: enables your playlists, Liked Songs, queue", "login", "login"),
    (("logout",), "Log out", "forget the Spotify login", "logout", "login"),
    (("refresh",), "Refresh playlists", "re-download your playlist list", "refresh", "playlist"),
    (("help", "?"), "Help", "spot <anything> · spot a|al|pl|t <name> · shuf <name> · next prev pause like vol", "help", "help"),
]


def command_items(word, rest):
    out = []
    for names, title, sub, action, ikon in COMMANDS:
        if not any(n.startswith(word) for n in names):
            continue
        exact = word in names
        if action == "__devices__":
            if not exact:
                continue
            if not user_auth():
                out.append((0, cmd("Devices need `spot login`", "", "noop", "volume")))
                continue
            for d in devices():
                if rest.strip() and rest.strip().lower() not in d["name"].lower():
                    continue
                it = cmd(("● " if d.get("is_active") else "") + d["name"], "%s · vol %s%%   ↩ move playback here" % (d.get("type"), d.get("volume_percent")),
                         "transfer", "volume", device=d["id"], name=d["name"])
                out.append((0, it))
            continue
        if action == "__liked__":
            it = liked_item(False)
        elif action == "__vol__":
            if exact and rest.strip().isdigit():
                v = max(0, min(100, int(rest.strip())))
                it = cmd("Set volume to %d%%" % v, "🔊", "volume", "volume", value=v)
            else:
                s = player_state() or {}
                it = cmd("Volume: %s%%" % s.get("volume", "?"), "type a number: spot vol 50", "noop", "volume")
                it["valid"] = False
        elif action == "login":
            a = user_auth()
            if a:
                it = cmd("Logged in as %s" % a.get("user_id", "?"), "↩ log in again", action, ikon)
            else:
                it = cmd(title, sub, action, ikon)
        elif action == "help":
            it = cmd(title, sub, "noop", ikon)
            it["valid"] = False
        else:
            it = cmd(title, sub, action, ikon)
        if exact and action not in ("__vol__",) and rest.strip() and action not in ("resume", "shuffle"):
            continue  # "next foo" is not a command
        out.append((0 if exact else 1, it))
    out.sort(key=lambda x: x[0])
    return [it for _, it in out]


def filter_cmd(argv):
    shuffle_default = False
    if argv and argv[0] == "--shuffle":
        shuffle_default = True
        argv = argv[1:]
    q = " ".join(argv).strip()
    items, missing = [], []
    if not q:
        a = user_auth()
        items.append(now_playing_item())
        items += [cmd("Play / pause", "⏯   ⌘ next  ⌥ previous", "playpause", "playpause"),
                  cmd("Next track", "⏭", "next", "next"),
                  cmd("Previous track", "⏮", "prev", "prev"),
                  cmd("Toggle shuffle", "🔀", "shuffle", "shuffle"),
                  cmd("Like this song", "💚 add the current track to Liked Songs", "like", "liked"),
                  liked_item(False)]
        items[1]["mods"] = {"cmd": {"arg": json.dumps({"action": "next"}), "subtitle": "Next track"},
                            "alt": {"arg": json.dumps({"action": "prev"}), "subtitle": "Previous track"}}
        if not a:
            items.append(cmd("Log in to Spotify", "one-time: enables your playlists, Liked Songs, queue, likes", "login", "login"))
        items.append(cmd("Help", "spot <anything> · spot a|al|pl|t <name> · shuf <name> · next prev pause like vol", "noop", "help"))
        items[-1]["valid"] = False
    else:
        words = q.split()
        first = words[0].lower()
        rest = q[len(words[0]):].strip()
        kind = None
        if not shuffle_default and first in ("shuf", "shuffle", "sh") and rest:
            shuffle_default = True
            q = rest
            words = q.split(); first = words[0].lower(); rest = q[len(words[0]):].strip()
        if first in TYPE_WORDS and rest:
            kind = TYPE_WORDS[first]
            if first in ("shuf", "shuffle"):
                shuffle_default = True
            q = rest
        elif first in TYPE_WORDS and not rest and first in ("a", "al", "pl", "t", "s", "p", "ar", "art", "tr", "alb", "list"):
            pass
        if not shuffle_default and not kind:
            items += command_items(first, rest)
        is_vol = first in ("vol", "volume") and rest.strip().isdigit()
        if len(q) >= 2 and not is_vol and not (first in TYPE_WORDS and not rest and first not in ("play", "shuf", "shuffle", "sh")):
            si, missing = search_items(q, kind, shuffle_default)
            items += si
        elif not items:
            items.append({"title": "Keep typing…", "subtitle": "spot a|al|pl|t <name> to narrow by artist / album / playlist / song", "valid": False, "icon": icon("help")})
    out = {"items": items}
    if missing:
        spawn("fetch-art", *missing[:20])
        out["rerun"] = 0.6
    print(json.dumps(out))


# ---------------------------------------------------------------- actions
def frontmost():
    try:
        return osa('tell application "System Events" to name of first application process whose frontmost is true')
    except RuntimeError:
        return ""


def spotify_visible():
    try:
        return osa('tell application "System Events" to visible of process "Spotify"') == "true"
    except RuntimeError:
        return None  # not running


class Focus:
    """Remember what was in front, and put it back if Spotify stole focus."""
    def __enter__(self):
        self.app = frontmost()
        self.vis = spotify_visible()
        return self

    def __exit__(self, *a):
        deadline = time.time() + 1.5
        while time.time() < deadline:
            time.sleep(0.15)
            if frontmost() == "Spotify" and self.app and self.app != "Spotify":
                try:
                    osa('tell application "System Events" to set frontmost of process "%s" to true' % self.app.replace('"', '\\"'))
                except RuntimeError:
                    pass
                break
        if self.vis is not True:  # was hidden or not running
            try:
                osa('tell application "System Events" to set visible of process "Spotify" to false')
            except RuntimeError:
                pass


def ensure_spotify():
    if spotify_running():
        return
    subprocess.run(["open", "-g", "-j", "-a", "Spotify"])
    for _ in range(40):
        time.sleep(0.5)
        try:
            osa('tell application "Spotify" to player state')
            time.sleep(1.0)
            return
        except RuntimeError:
            pass


def pick_random_track(uri, kind):
    """A random playable track URI inside a context, via the Web API (None if unavailable)."""
    try:
        sid = uri_id(uri)
        if kind == "artist":
            st, r = api("/artists/%s/top-tracks" % sid, market_param())
            trs = [t["uri"] for t in (r or {}).get("tracks") or [] if t.get("uri")]
            return random.choice(trs) if trs else None
        if kind == "album":
            path, key = "/albums/%s/tracks" % sid, lambda i: i
        elif kind == "playlist":
            path, key = "/playlists/%s/items" % sid, lambda i: i.get("item") or i.get("track")
        elif kind == "liked":
            if not user_auth():
                return None
            path, key = "/me/tracks", lambda i: i.get("track")
        else:
            return None
        st, r = api(path, dict({"limit": 1}, **market_param()), user=(kind == "liked"))
        if st == 404 and kind == "playlist":
            path = "/playlists/%s/tracks" % sid
            st, r = api(path, dict({"limit": 1}, **market_param()))
        total = (r or {}).get("total") or 0
        if st != 200 or not total:
            return None
        for _ in range(3):
            st, r = api(path, dict({"limit": 1, "offset": random.randrange(total)}, **market_param()), user=(kind == "liked"))
            items = (r or {}).get("items") or []
            t = key(items[0]) if items else None
            if t and t.get("uri", "").startswith("spotify:track:"):
                return t["uri"]
    except Exception:
        pass
    return None


def premium():
    return (user_auth() or {}).get("product") == "premium"


def devices():
    st, r = api("/me/player/devices", user=True)
    return (r or {}).get("devices") or [] if st == 200 else []


def local_device(wait=False):
    """The Spotify Connect id of this Mac's app (launching it hidden if needed)."""
    for attempt in range(20 if wait else 1):
        devs = devices()
        comps = [d for d in devs if d.get("type") == "Computer"]
        active = [d for d in devs if d.get("is_active")]
        if active:
            return active[0]["id"]
        if comps:
            return comps[0]["id"]
        if not wait:
            return None
        if attempt == 0:
            ensure_spotify()
        time.sleep(0.6)
    return None


def api_play(a):
    """Play through the Web API (no focus change). Returns message, or None to fall back to AppleScript."""
    uri, kind, shuffle = a["uri"], a.get("type", ""), a.get("shuffle", False)
    if kind == "liked":
        return None
    dev = local_device(wait=True)
    if not dev:
        return None
    body = {}
    if kind == "track":
        if a.get("context"):
            body = {"context_uri": a["context"], "offset": {"uri": uri}}
        else:
            body = {"uris": [uri]}
    else:
        body = {"context_uri": uri}
        if kind in ("album", "playlist"):
            start = pick_random_track(uri, kind) if shuffle else None
            body["offset"] = {"uri": start} if start else {"position": 0}
    api("/me/player/shuffle", {"state": "true" if shuffle else "false", "device_id": dev}, method="PUT", user=True)
    st, r = api("/me/player/play", {"device_id": dev}, method="PUT", body=body, user=True)
    if st not in (200, 204):
        log("api play %s: %s" % (st, r))
        return None  # 403 = not Premium / restricted, 404 = no device: fall back to AppleScript
    # the context switch can reset shuffle; verify and re-apply once it is playing
    for _ in range(6):
        time.sleep(0.4)
        st, p = api("/me/player", user=True)
        if st == 200 and p and p.get("is_playing"):
            if bool(p.get("shuffle_state")) != shuffle:
                api("/me/player/shuffle", {"state": "true" if shuffle else "false", "device_id": dev}, method="PUT", user=True)
            if shuffle and "offset" not in body:
                api("/me/player/next", {"device_id": dev}, method="POST", user=True)  # jump to a random track
            break
    return "%s %s" % ("🔀 Shuffling" if shuffle else "▶ Playing", a.get("name", ""))


def set_shuffle_applescript(want):
    """Set Spotify's shuffle after a context starts, verifying it stuck."""
    for _ in range(6):
        try:
            if osa('tell application "Spotify" to player state') == "playing":
                v = osa('tell application "Spotify"\nset shuffling to %s\nreturn shuffling as text\nend tell' % ("true" if want else "false"))
                if (v == "true") == want:
                    time.sleep(0.4)
                    v = osa('tell application "Spotify" to shuffling as text')
                    if (v == "true") == want:
                        return True
        except RuntimeError:
            pass
        time.sleep(0.35)
    return False


def do_play(a):
    msg = None
    log("play %s front=%s auth=%s premium=%s" % (a.get("uri"), frontmost(), bool(user_auth()), premium()))
    try:
        msg = api_play(a)
    except Exception as e:
        import traceback
        log("api_play exception: %r\n%s\nenv: data=%s cache=%s id=%s" % (e, traceback.format_exc(), DATA, CACHE, CLIENT_ID[:6]))
        msg = None
    log("api_play -> %r front=%s" % (msg, frontmost()))
    if msg:
        return msg
    log("falling back to AppleScript")
    uri, kind, shuffle = a["uri"], a.get("type", ""), a.get("shuffle", False)
    with Focus():
        ensure_spotify()
        if shuffle:
            ctx = a.get("context") if kind == "track" else uri
            ctx_kind = "album" if kind == "track" else kind
            start = uri if kind == "track" else pick_random_track(ctx, ctx_kind)
            played = False
            if start and ctx:
                try:
                    osa('tell application "Spotify" to play track "%s" in context "%s"' % (start, ctx))
                    played = True
                except RuntimeError:
                    pass
            if not played:
                osa('tell application "Spotify" to play track "%s"' % (ctx or uri))
            set_shuffle_applescript(True)
            if not played and kind != "track":
                osa('tell application "Spotify" to next track')
            verb = "🔀 Shuffling"
        else:
            if kind == "track" and a.get("context"):
                try:
                    osa('tell application "Spotify" to play track "%s" in context "%s"' % (uri, a["context"]))
                except RuntimeError:
                    osa('tell application "Spotify" to play track "%s"' % uri)
            else:
                osa('tell application "Spotify" to play track "%s"' % uri)
            set_shuffle_applescript(False)
            verb = "▶ Playing"
    return "%s %s" % (verb, a.get("name", ""))


def current_track_uri():
    try:
        return osa('tell application "Spotify" to id of current track')
    except RuntimeError:
        return ""


def do_save(uri, kind, name):
    sid = uri_id(uri)
    calls = {"track": ("/me/tracks", {"ids": sid}), "album": ("/me/albums", {"ids": sid}),
             "artist": ("/me/following", {"type": "artist", "ids": sid}),
             "playlist": ("/me/playlists/%s/followers" % sid, None)}
    if kind not in calls:
        return "Can't save that"
    st, r = api("/me/library", {"uris": uri}, method="PUT", user=True)
    if st in (400, 404, 405, 410):
        path, params = calls[kind]
        st, r = api(path, params, method="PUT", user=True)
    if st == 401:
        return "Run `spot login` first"
    if st not in (200, 201, 204):
        return "Spotify error %s: %s" % (st, (r or {}).get("error", {}).get("message", ""))
    return {"track": "💚 Liked %s", "album": "💾 Saved %s", "artist": "➕ Following %s", "playlist": "💾 Saved %s"}[kind] % name


def do_login():
    if not CLIENT_ID:
        return "Set SPOTIFY_CLIENT_ID in Configure Workflow first"
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(12)
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if qs.get("state", [""])[0] == state and qs.get("code"):
                got["code"] = qs["code"][0]
                msg = "✅ Spotify is connected to Alfred. You can close this tab."
            else:
                got["error"] = qs.get("error", ["unexpected request"])[0]
                msg = "❌ Login failed: " + got["error"]
            body = ("<html><body style='font:20px -apple-system;padding:40px'>%s</body></html>" % msg).encode()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass

    try:
        srv = http.server.HTTPServer(("127.0.0.1", REDIRECT_PORT), H)
    except OSError as e:
        return "Port %d busy: %s" % (REDIRECT_PORT, e)
    srv.timeout = 180
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "client_id": CLIENT_ID, "response_type": "code", "redirect_uri": REDIRECT_URI, "scope": SCOPES,
        "code_challenge_method": "S256", "code_challenge": challenge, "state": state})
    webbrowser.open(url)
    deadline = time.time() + 180
    while not got and time.time() < deadline:
        srv.handle_request()
    srv.server_close()
    if "code" not in got:
        return "Login %s" % got.get("error", "timed out")
    try:
        j = _token_post({"grant_type": "authorization_code", "code": got["code"], "redirect_uri": REDIRECT_URI,
                         "client_id": CLIENT_ID, "code_verifier": verifier})
    except urllib.error.HTTPError as e:
        return "Token exchange failed: %s" % e.read().decode()[:200]
    auth = {"access_token": j["access_token"], "refresh_token": j.get("refresh_token"),
            "expires_at": time.time() + j.get("expires_in", 3600)}
    write_json(AUTH_FILE, auth)
    st, me = api("/me", user=True)
    if st == 200 and me:
        auth["user_id"] = me.get("id")
        auth["product"] = me.get("product")
        auth["display_name"] = me.get("display_name")
        write_json(AUTH_FILE, auth)
    refresh_playlists()
    n = len(read_json(PLAYLISTS_FILE, {}).get("items", []))
    return "✅ Logged in as %s · %d playlists loaded" % (auth.get("display_name") or auth.get("user_id"), n)


def do_cmd(a):
    act = a.get("action")
    if act == "play":
        return do_play(a)
    if act == "launch":
        with Focus():
            ensure_spotify()
        return ""
    if act == "login":
        return do_login()
    if act == "logout":
        if os.path.exists(AUTH_FILE):
            os.remove(AUTH_FILE)
        if os.path.exists(PLAYLISTS_FILE):
            os.remove(PLAYLISTS_FILE)
        return "Logged out of Spotify"
    if act == "refresh":
        refresh_playlists()
        return "%d playlists loaded" % len(read_json(PLAYLISTS_FILE, {}).get("items", []))
    if act == "noop":
        log("noop: client_id=%s redirect=%s keyword=%s" % (bool(CLIENT_ID), REDIRECT_URI, os.environ.get("keyword_spot")))
        return ""
    if act == "open":
        uri = a.get("uri", "")
        if uri.startswith("spotify:"):
            subprocess.run(["open", "-a", "Spotify", uri])
        else:
            subprocess.run(["open", "-a", "Spotify"])
        return ""
    if act == "queue":
        st, r = api("/me/player/queue", {"uri": a["uri"]}, method="POST", user=True)
        if st == 401:
            return "Run `spot login` first"
        if st == 404:
            return "Nothing is playing — start something first"
        if st not in (200, 204):
            return "Queue failed (%s): %s" % (st, (r or {}).get("error", {}).get("message", ""))
        return "➕ Queued %s" % a.get("name", "")
    if act == "save":
        return do_save(a["uri"], a["type"], a.get("name", ""))
    if act == "transfer":
        st, r = api("/me/player", method="PUT", body={"device_ids": [a["device"]], "play": True}, user=True)
        if st not in (200, 204):
            return "Transfer failed (%s): %s" % (st, (r or {}).get("error", {}).get("message", ""))
        return "🔊 Playing on %s" % a.get("name", "")
    if act == "like":
        uri, name = "", ""
        st, p = api("/me/player/currently-playing", user=True)
        if st == 200 and p and (p.get("item") or {}).get("uri", "").startswith("spotify:track:"):
            uri, name = p["item"]["uri"], p["item"].get("name", "")
        else:
            uri = current_track_uri()
            if uri.startswith("spotify:track:"):
                name = osa('tell application "Spotify" to name of current track')
        if not uri.startswith("spotify:track:"):
            return "No track playing"
        return do_save(uri, "track", name)
    # simple AppleScript controls
    if not spotify_running() and act != "volume":
        return "Spotify isn't running"
    with Focus():
        if act == "next":
            osa('tell application "Spotify" to next track')
        elif act == "prev":
            osa('tell application "Spotify" to previous track')
        elif act == "pause":
            osa('tell application "Spotify" to pause')
        elif act == "resume":
            osa('tell application "Spotify" to play')
        elif act == "playpause":
            osa('tell application "Spotify" to playpause')
        elif act == "shuffle":
            v = osa('tell application "Spotify"\nset shuffling to not shuffling\nreturn shuffling as text\nend tell')
            return "🔀 Shuffle %s" % ("on" if v == "true" else "off")
        elif act == "repeat":
            v = osa('tell application "Spotify"\nset repeating to not repeating\nreturn repeating as text\nend tell')
            return "🔁 Repeat %s" % ("on" if v == "true" else "off")
        elif act == "volume":
            osa('tell application "Spotify" to set sound volume to %d' % int(a.get("value", 50)))
            return ""
        elif act == "mute":
            prev = read_json(os.path.join(CACHE, "mute.json"), {})
            cur = int(osa('tell application "Spotify" to sound volume'))
            if cur > 0:
                write_json(os.path.join(CACHE, "mute.json"), {"v": cur})
                osa('tell application "Spotify" to set sound volume to 0')
            else:
                osa('tell application "Spotify" to set sound volume to %d' % int(prev.get("v", 60)))
    return ""


def main():
    argv = sys.argv[1:]
    if not argv:
        return
    mode = argv[0]
    if mode == "filter":
        filter_cmd(argv[1:])
    elif mode == "do":
        try:
            a = json.loads(argv[1]) if len(argv) > 1 else {}
        except Exception:
            a = {}
        try:
            msg = do_cmd(a)
        except Exception as e:
            msg = "spot: %s" % e
        if msg:
            print(msg)
    elif mode == "login":
        print(do_login())
    elif mode == "refresh-playlists":
        refresh_playlists()
    elif mode == "fetch-art":
        fetch_art(argv[1:])


if __name__ == "__main__":
    main()
