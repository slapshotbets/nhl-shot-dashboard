"""Build the shot dashboard into _site/. Use --update to fetch new games and game situations from the NHL API first."""
import array, base64, csv, datetime, gzip, io, json, math, shutil, sys, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
API = "https://api-web.nhle.com/v1"
GAMES_URL = "https://raw.githubusercontent.com/slapshotbets/nhl-games-dashboard/main/data/games.csv"   # results come from the team history dashboard
FIELDS = "game,event,period,so,sec,kind,sid,home,gid,bid,type,reason,x,y,sit".split(",")
EVENTS = {"goal": "G", "shot-on-goal": "S", "missed-shot": "M", "blocked-shot": "B"}
KINDS = "GSMB"
BACKFILL_GAMES = 4000     # past games to look up game situations for on each run
BACKFILL_MINUTES = 40

FRANCHISES = {
 "Anaheim Ducks":"ANA", "Arizona Coyotes (inactive)":"PHX ARI", "Boston Bruins":"BOS", "Buffalo Sabres":"BUF", "Calgary Flames":"CGY",
 "Carolina Hurricanes":"CAR", "Chicago Blackhawks":"CHI", "Colorado Avalanche":"COL", "Columbus Blue Jackets":"CBJ", "Dallas Stars":"DAL",
 "Detroit Red Wings":"DET", "Edmonton Oilers":"EDM", "Florida Panthers":"FLA", "Los Angeles Kings":"LAK", "Minnesota Wild":"MIN",
 "Montréal Canadiens":"MTL", "Nashville Predators":"NSH", "New Jersey Devils":"NJD", "New York Islanders":"NYI", "New York Rangers":"NYR",
 "Ottawa Senators":"OTT", "Philadelphia Flyers":"PHI", "Pittsburgh Penguins":"PIT", "San Jose Sharks":"SJS", "Seattle Kraken":"SEA",
 "St. Louis Blues":"STL", "Tampa Bay Lightning":"TBL", "Toronto Maple Leafs":"TOR", "Utah Mammoth":"UTA", "Vancouver Canucks":"VAN",
 "Vegas Golden Knights":"VGK", "Washington Capitals":"WSH", "Winnipeg Jets":"ATL WPG",
}
CODE = {c: name for name, codes in FRANCHISES.items() for c in codes.split()}

def get(url):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "nhl-dashboard"}), timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))

def read(name):
    path = ROOT / name
    if not path.exists():
        return []
    opener = gzip.open if name.endswith(".gz") else open
    with opener(path, "rt", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))

def write(name, fields, rows):
    with (ROOT / name).open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

def load_games():
    local = ROOT / "history" / "games.csv"   # only used for testing
    if local.exists():
        text = local.read_text(encoding="utf-8")
    else:
        with urllib.request.urlopen(urllib.request.Request(GAMES_URL, headers={"User-Agent": "nhl-dashboard"}), timeout=120) as r:
            text = r.read().decode("utf-8")
    return {r["id"]: r for r in csv.DictReader(io.StringIO(text)) if int(r["season"]) >= 2005}

def seasons():
    return sorted({int(p.name.split("-")[1].split(".")[0]) for p in ROOT.glob("shots-*.csv.gz")} |
                  {int(p.stem.split("-")[1]) for p in ROOT.glob("new-*.csv")})

def season_rows(year):
    """All shot events of a season. Games fetched by the daily update replace the original copy."""
    new = read(f"new-{year}.csv")
    fetched = {r["game"] for r in new}
    return [r for r in read(f"shots-{year}.csv.gz") if r["game"] not in fetched] + new

def parse(game_id, data):
    """Shot events from one play-by-play feed, plus the names of everyone involved."""
    text = lambda v: v.get("default", "") if isinstance(v, dict) else (v or "")
    roster = {p["playerId"]: p for p in data.get("rosterSpots", [])}
    home_id = data["homeTeam"]["id"]
    rows, names = [], {}
    for play in data.get("plays", []):
        kind = EVENTS.get(play.get("typeDescKey"))
        if not kind:
            continue
        d, pd = play.get("details", {}), play.get("periodDescriptor", {})
        sid = d.get("scoringPlayerId") or d.get("shootingPlayerId")
        for pid in (sid, d.get("goalieInNetId"), d.get("blockingPlayerId")):
            if pid in roster:
                names[str(pid)] = f'{text(roster[pid].get("firstName"))} {text(roster[pid].get("lastName"))}'.strip()
        team = roster.get(sid, {}).get("teamId", d.get("eventOwnerTeamId"))
        m, s = (play.get("timeInPeriod") or "0:00").split(":")
        rows.append({"game": game_id, "event": play.get("eventId", ""), "period": pd.get("number", 0), "so": int(pd.get("periodType") == "SO"),
            "sec": int(m) * 60 + int(s), "kind": kind, "sid": sid or "", "home": int(team == home_id), "gid": d.get("goalieInNetId", ""),
            "bid": d.get("blockingPlayerId", ""), "type": d.get("shotType", ""), "reason": d.get("reason", ""),
            "x": d.get("xCoord", ""), "y": d.get("yCoord", ""), "sit": play.get("situationCode", "")})
    return rows, names

def fetch(game_id):
    return get(f"{API}/gamecenter/{game_id}/play-by-play")

def update_new_games(games):
    recent = str(datetime.date.today() - datetime.timedelta(days=3))
    names = {r["id"]: r["name"] for r in read("players-new.csv")}
    for year in sorted({int(g["season"]) for g in games.values() if int(g["season"]) >= 2026}):
        new = {}
        for r in read(f"new-{year}.csv"):
            new.setdefault(r["game"], []).append(r)
        have = {r["game"] for r in read(f"shots-{year}.csv.gz")} | set(new)
        todo = [g for g in games.values() if int(g["season"]) == year and (g["id"] not in have or g["date"] >= recent)]
        added = 0
        for g in sorted(todo, key=lambda g: g["date"]):
            try:
                rows, found = parse(g["id"], fetch(g["id"]))
            except Exception as e:
                print(f"::warning::No play-by-play for game {g['id']}: {e}")
                continue
            if rows:
                new[g["id"]] = rows
                names.update(found)
                added += 1
            time.sleep(0.2)
        if added:
            write(f"new-{year}.csv", FIELDS, [r for k in sorted(new) for r in new[k]])
        print(f"{year}: fetched shots for {added} games")
    write("players-new.csv", ["id", "name"], [{"id": k, "name": v} for k, v in sorted(names.items())])

def backfill_situations():
    """The original export has no game situation, so look it up a batch at a time, newest seasons first."""
    started, fetched, failures = time.time(), 0, 0
    for year in sorted((y for y in seasons() if y >= 2009), reverse=True):
        done = read(f"sit-{year}.csv")
        have = {r["game"] for r in done}
        todo = sorted({r["game"] for r in read(f"shots-{year}.csv.gz")} - have, reverse=True)
        added = []
        for game_id in todo:
            if fetched >= BACKFILL_GAMES or failures >= 20 or time.time() - started > BACKFILL_MINUTES * 60:
                break
            try:
                rows, _ = parse(game_id, fetch(game_id))
                failures = 0
            except Exception as e:
                failures += 1
                print(f"::warning::Couldn't look up game {game_id}: {e}")
                continue
            added += [{"game": game_id, "event": r["event"], "sit": r["sit"]} for r in rows] or [{"game": game_id, "event": "", "sit": ""}]
            fetched += 1
            time.sleep(0.2)
        if added:
            write(f"sit-{year}.csv", ["game", "event", "sit"], done + added)
            print(f"{year}: added game situations for {len({r['game'] for r in added})} games, {len(todo) - len({r['game'] for r in added})} to go")

def strength(sit, home):
    """1 even strength, 2 power play, 3 shorthanded, 0 unknown. From the shooting team's point of view."""
    try:
        away_g, away_s, home_s, home_g = (int(c) for c in str(int(float(sit))).zfill(4))
    except ValueError:
        return 0
    if away_s + home_s <= 1:   # penalty shot
        return 0
    diff = (home_s - (1 - home_g)) - (away_s - (1 - away_g))   # an extra attacker isn't a power play
    diff = diff if home else -diff
    return 2 if diff > 0 else 3 if diff < 0 else 1

def empty_net(sit, home):
    """True when the team being shot at had pulled its goalie."""
    try:
        away_g, away_s, home_s, home_g = (int(c) for c in str(int(float(sit))).zfill(4))
    except ValueError:
        return False
    return away_s + home_s > 1 and (away_g if home else home_g) == 0

def attack_directions(rows):
    """Which way each team was shooting in each period, judged from its shots that weren't blocked."""
    votes = {}
    for r in rows:
        if r["kind"] != "B" and r["x"] and abs(int(float(r["x"]))) > 25:
            k = (r["game"], r["home"], r["period"])
            votes[k] = votes.get(k, 0) + (1 if float(r["x"]) > 0 else -1)
    return votes

def build(standalone=False):
    games = load_games()
    names = {int(r["id"]): r["name"] for f in ("players.csv", "players-new.csv") for r in read(f)}
    teams = sorted(set(FRANCHISES))
    team_ix = {n: i for i, n in enumerate(teams)}
    players, types, reasons = {0: 0}, {"": 0}, {"": 0}
    ix = lambda table, key: table.setdefault(key, len(table))
    pid = lambda v: ix(players, int(float(v))) if v else 0
    out = ROOT / "_site"
    (out / "s").mkdir(parents=True, exist_ok=True)
    season_games, blobs, total = {}, {}, 0
    model = {}   # (shot type, x cell, y cell) -> [goals, shots on goal]
    for year in seasons():
        rows = [r for r in season_rows(year) if r["so"] != "1" and r["game"] in games]
        sit = {(r["game"], r["event"]): r["sit"] for r in read(f"sit-{year}.csv")}
        ids = sorted({r["game"] for r in rows}, key=lambda g: (games[g]["date"], g))
        game_ix = {g: i for i, g in enumerate(ids)}
        season_games[year] = []
        for g in ids:
            r = games[g]
            season_games[year].append([r["date"], int(r["type"]), team_ix.get(CODE.get(r["a"]), 0), team_ix.get(CODE.get(r["b"]), 0),
                                       int(r["ga"]), int(r["gb"]), r["len"]])
        rows.sort(key=lambda r: (game_ix[r["game"]], int(r["period"]), int(r["sec"])))
        votes = attack_directions(rows)
        cols = {k: array.array(t) for k, t in (("game", "H"), ("sec", "H"), ("sid", "H"), ("gid", "H"), ("bid", "H"), ("kind", "B"),
                ("period", "B"), ("type", "B"), ("reason", "B"), ("x", "b"), ("y", "b"), ("st", "B"))}
        for r in rows:
            home, period = int(r["home"]), int(r["period"])
            x = y = -128
            if r["x"] and r["y"]:
                rx, ry = int(float(r["x"])), int(float(r["y"]))
                d = votes.get((r["game"], r["home"], r["period"]), 0) or -votes.get((r["game"], str(1 - home), r["period"]), 0)
                d = (1 if d > 0 else -1) if d else (1 if rx >= 0 else -1)
                x, y = max(-100, min(100, rx * d)), max(-42, min(42, ry * d))
            situation = r.get("sit") or sit.get((r["game"], r["event"]), "")
            values = (("game", game_ix[r["game"]]), ("sec", (period - 1) * 1200 + int(r["sec"])), ("sid", pid(r["sid"])), ("gid", pid(r["gid"])),
                      ("bid", pid(r["bid"])), ("kind", KINDS.index(r["kind"]) | home << 2), ("period", min(period, 255)),
                      ("type", ix(types, r["type"])), ("reason", ix(reasons, r["reason"])), ("x", x), ("y", y),
                      ("st", strength(situation, home) | empty_net(situation, home) << 2))
            for k, v in values:
                cols[k].append(v)
            # shot quality model: goals per shot on goal, leaving out empty nets
            if x != -128 and r["kind"] in "GS" and r["gid"]:
                cell = model.setdefault((ix(types, r["type"]), (x + 100) // 4, abs(y) // 4), [0, 0])
                cell[0] += r["kind"] == "G"
                cell[1] += 1
        if sys.byteorder == "big":
            for c in cols.values():
                c.byteswap()
        blob = gzip.compress(b"".join(c.tobytes() for c in cols.values()), 6, mtime=0)
        (out / "s" / f"{year}.bin.gz").write_bytes(blob)
        blobs[f"s/{year}.bin.gz"] = blob
        season_games[year] = {"n": len(rows), "games": season_games[year]}
        total += len(rows)
    # League scoring rate by spot and shot type, pulled towards the spot's overall rate when there is little data
    spots, goals, shots = {}, 0, 0
    for (t, cx, cy), (g, n) in model.items():
        s = spots.setdefault((cx, cy), [0, 0])
        s[0] += g; s[1] += n; goals += g; shots += n
    overall = goals / shots if shots else 0.09
    table = []
    for t in range(len(types)):
        for cx in range(51):
            for cy in range(11):
                g, n = spots.get((cx, cy), (0, 0))
                base = (g + 50 * overall) / (n + 50)
                g, n = model.get((t, cx, cy), (0, 0))
                table.append(round(1000 * (g + 50 * base) / (n + 50)))
    order = sorted(players, key=players.get)
    updated = max(g[0] for s in season_games.values() for g in s["games"])
    meta = {"teams": teams, "players": [names.get(p, "Unknown") if p else "" for p in order], "types": list(types), "reasons": list(reasons),
            "seasons": season_games, "xg": table, "updated": updated}
    meta_blob = gzip.compress(json.dumps(meta, separators=(",", ":")).encode(), 6, mtime=0)
    (out / "meta.json.gz").write_bytes(meta_blob)
    blobs["meta.json.gz"] = meta_blob
    shutil.copy(ROOT / "template.html", out / "index.html")
    if standalone:
        last = max(season_games)
        keep = ("meta.json.gz", f"s/{last}.bin.gz", f"s/{last-1}.bin.gz")
        inline = "<script>window.INLINE=" + json.dumps({k: base64.b64encode(blobs[k]).decode() for k in keep}) + "</script>"
        html = (ROOT / "template.html").read_text(encoding="utf-8")
        (ROOT / "preview.html").write_text(html.replace("<!--INLINE-->", inline), encoding="utf-8")
    print(f"{total} shot events through {updated}")

if __name__ == "__main__":
    if "--update" in sys.argv:
        current = load_games()
        update_new_games(current)
        backfill_situations()
    build("--standalone" in sys.argv)
