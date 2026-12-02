#!/usr/bin/env python3
"""State Power: daily pull of the state totals and the top-100 boards (Whiteout Stats API).

Own state (646):
    data/power.json                latest status (read by statepower.html)
    data/power/YYYY-MM-DD.json     one snapshot per day (history), date = day the game captured the boards (UTC)
    data/power/index.json          list of the available days (own state), read by statepower.html for the history views
Opponent state (optional, only while data/opponent.json says so, e.g. {"kid": 622, "until": "2026-11-07"}):
    data/power-622.json            latest status of the opponent
    data/power/k622-YYYY-MM-DD.json   history of the opponent
    After the "until" date (UTC, inclusive) the opponent is not fetched any more; to start a new one just edit opponent.json.

Cost per state and run: 1 request (state) + 20 requests (boards) = 21 of the 5000 per day.
Only the Python standard library. The key comes from the environment variable WOS_API_KEY (GitHub secret).
If a board fails, the previous values of that board are kept and the key is listed under "stale".
"""
import json, os, re, sys, time, urllib.request, urllib.error

BASE = os.environ.get('WOS_API_BASE', 'https://api.whiteoutstats.com/v1')
OWN = os.environ.get('WOS_KID', '646')
UA = 'state646-board/1.0 (+https://www.state646.com)'
PAUSE = float(os.environ.get('WOS_PAUSE', '1.2'))
OUT = os.environ.get('WOS_OUT', 'data')
BOARDS = ['personal_power', 'kills', 'single_hero', 'hero_total', 'troop_power', 'building_power', 'research_power',
          'chief_gear', 'chief_charm', 'pet_power', 'island_prosperity',
          'land_of_heroes', 'cave_of_monsters', 'charm_mine', 'research_center', 'gear_forge', 'gaia_heart',
          'state_transfer', 'labyrinth', 'master_power']
# The API renamed the "Real power" board (state_transfer -> migrant_score, 2026-11). It is stored under the old name
# "state_transfer" so that statepower.html and the history stay unchanged; the candidates are tried in this order.
ALIASES = {'state_transfer': ['migrant_score', 'state_transfer']}
KEY = os.environ.get('WOS_API_KEY', '').strip()
if not KEY:
    sys.exit('WOS_API_KEY is not set.')


def get(path):
    """GET with retries (429 -> wait, 5xx -> retry). Returns parsed JSON or None."""
    for attempt in range(4):
        req = urllib.request.Request(BASE + path, headers={'Authorization': 'Bearer ' + KEY, 'User-Agent': UA, 'Accept': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = 20
                try: wait = max(5, min(70, int(e.headers.get('Retry-After', '20'))))
                except Exception: pass
                print(f'  429 on {path}, waiting {wait}s', flush=True); time.sleep(wait); continue
            if e.code >= 500:
                time.sleep(5 * (attempt + 1)); continue
            print(f'  HTTP {e.code} on {path}', flush=True); return None
        except Exception as e:
            print(f'  error on {path}: {e}', flush=True); time.sleep(5 * (attempt + 1))
    return None


def load(p):
    try:
        with open(p, encoding='utf-8') as f: return json.load(f)
    except Exception:
        return None


def stamp(t):
    return time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(t)) if t else 'unknown'


NAME_KEYS = ('nick_name', 'nickname', 'name', 'player_name', 'display_name', 'nick')
NAME_WARNED = []


def pick_name(r):
    """Player name of a board row; the API field has been renamed or empty before, so several keys are tried."""
    for k in NAME_KEYS:
        v = r.get(k)
        if isinstance(v, str) and v.strip(): return v
    return ''


def known_names(old, hist_prefix):
    """Names we already know (uid / chief id -> name), used when the API sends no name: the previous status, the roster
    (data/players.json) and the last day files of this state. Real names only, never the '?' placeholder."""
    kn = {}
    def add(i, n):
        if i is not None and isinstance(n, str) and n and n != '?': kn.setdefault(str(i), n)
    for u, v in (old.get('players') or {}).items(): add(u, v.get('n')); add(v.get('c'), v.get('n'))
    if not hist_prefix:                                     # the roster only knows our own state
        for u, v in ((load(os.path.join(OUT, 'players.json')) or {}).get('players') or {}).items(): add(u, v.get('n'))
    d = os.path.join(OUT, 'power')
    if os.path.isdir(d):
        rx = re.compile('^' + re.escape(hist_prefix) + r'\d{4}-\d{2}-\d{2}\.json$')
        for f in sorted((f for f in os.listdir(d) if rx.match(f)), reverse=True)[:3]:
            for u, v in ((load(os.path.join(d, f)) or {}).get('players') or {}).items(): add(u, v.get('n')); add(v.get('c'), v.get('n'))
    return kn


def run(kid, latest, hist_prefix):
    """Fetch one state. Returns True when something usable was fetched."""
    old = load(os.path.join(OUT, latest)) or {}
    if old.get('sample'): old = {}                      # never carry sample data over
    boards, players, captured, stale = {}, {}, [], []
    KN = known_names(old, hist_prefix); noname = 0

    st = get(f'/states/{kid}')
    fresh_flag = (st or {}).get('fresh')
    if st and isinstance(st.get('state'), dict):
        s = st['state']
        state = {k: s.get(k) for k in ('player_count', 'active_7d', 'alliance_count', 'power')}
        for b in s.get('board_totals') or []:
            state[b.get('key')] = b.get('total')
        for slug, names in ALIASES.items():         # total of a renamed board under its old name
            for n in names:
                if state.get(n) is not None: state[slug] = state[n]; break
    else:
        state = old.get('state'); stale.append('state')
    time.sleep(PAUSE)

    for slug in BOARDS:
        b = None
        for api_slug in ALIASES.get(slug, [slug]):
            d = get(f'/states/{kid}/ranks?board={api_slug}&limit=100')
            for x in (d or {}).get('boards') or []:
                if x.get('key') == api_slug: b = x
            if b and b.get('rows'): break
            b = None
            time.sleep(PAUSE)
        if not b or not b.get('rows'):
            stale.append(slug)
            if slug in (old.get('boards') or {}): boards[slug] = old['boards'][slug]
            time.sleep(PAUSE); continue
        if b.get('captured_at'): captured.append(float(b['captured_at']))
        rows = []
        for r in b['rows']:
            uid = r.get('uid')
            if not uid: continue
            rows.append([uid, r.get('score'), r.get('rank')])
            nm = pick_name(r)
            if not nm:
                noname += 1; nm = KN.get(str(uid)) or KN.get(str(r.get('chief_id'))) or '?'
                if not NAME_WARNED: NAME_WARNED.append(1); print(f'  WARNING: the API sent no player name (keys of a row: {sorted(r.keys())}); using known names where possible', flush=True)
            players[str(uid)] = {'n': nm, 'a': r.get('alliance_abbr') or '', 'v': r.get('avatar_url') or '',
                                 'c': r.get('chief_id') or None}
        boards[slug] = rows
        time.sleep(PAUSE)

    # players that only live in old (stale) boards keep their names
    for slug in stale:
        for uid, _s, _r in boards.get(slug, []):
            if str(uid) not in players and str(uid) in (old.get('players') or {}): players[str(uid)] = old['players'][str(uid)]

    fresh = [k for k in BOARDS if k in boards and k not in stale]
    if not fresh and not state:
        print(f'State {kid}: nothing could be fetched, files left as they were.'); return False

    cap = max(captured) if captured else old.get('captured')
    out = {'sample': False, 'kid': int(kid), 'captured': cap, 'updated': int(time.time()), 'stale': stale,
           'state': state, 'boards': boards, 'players': players}

    if noname: print(f'  {noname} board rows without a name from the API', flush=True)
    same_names = {k: v.get('n') for k, v in (old.get('players') or {}).items()} == {k: v.get('n') for k, v in players.items()}
    if old.get('captured') == cap and not stale and old.get('boards') == boards and same_names:
        print(f'State {kid}: boards unchanged since the last run (game capture {stamp(cap)}, API fresh={fresh_flag}), nothing written.'); return True

    os.makedirs(os.path.join(OUT, 'power'), exist_ok=True)
    day = time.strftime('%Y-%m-%d', time.gmtime(cap)) if cap else time.strftime('%Y-%m-%d', time.gmtime())
    txt = json.dumps(out, ensure_ascii=False, separators=(',', ':'))
    snap = dict(out); snap['players'] = {k: {'n': v['n'], 'a': v['a'], 'c': v.get('c')} for k, v in players.items()}   # history: no avatar URLs
    for path, data in ((os.path.join(OUT, latest), txt), (os.path.join(OUT, 'power', hist_prefix + day + '.json'), json.dumps(snap, ensure_ascii=False, separators=(',', ':')))):
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f: f.write(data)
        os.replace(tmp, path)
    print(f'State {kid} OK {day} (game capture {stamp(cap)}, API fresh={fresh_flag}): {len(fresh)}/{len(BOARDS)} boards, {len(players)} players' + (f', stale: {stale}' if stale else ''), flush=True)
    return True


def update_index():
    """data/power/index.json: sorted list of the own-state day files (the page cannot list a folder on its own)."""
    d = os.path.join(OUT, 'power')
    if not os.path.isdir(d): return
    days = sorted(f[:-5] for f in os.listdir(d) if re.fullmatch(r'\d{4}-\d{2}-\d{2}\.json', f))
    p = os.path.join(d, 'index.json')
    if (load(p) or {}).get('dates') == days: return
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f: json.dump({'dates': days}, f, separators=(',', ':'))
    os.replace(tmp, p)
    print(f'History index updated: {len(days)} days.', flush=True)


ok_own = run(OWN, 'power.json', '')
update_index()

# ---- opponent state: only while data/opponent.json is active (until = last day, UTC, inclusive) ----
opp = load(os.path.join(OUT, 'opponent.json')) or {}
today = time.strftime('%Y-%m-%d', time.gmtime())
kid = str(opp.get('kid') or '').strip()
if kid.isdigit() and kid != OWN and str(opp.get('until') or '') >= today:
    print(f'Opponent state {kid} (until {opp.get("until")})', flush=True)
    try:
        run(kid, f'power-{kid}.json', f'k{kid}-')
    except Exception as e:                               # the opponent must never break the own state
        print(f'Opponent state failed: {e}', flush=True)
elif kid:
    print(f'Opponent state {kid}: not active (until {opp.get("until")}, today {today}).')

if not ok_own:
    sys.exit(1)
