#!/usr/bin/env python3
"""Troop levels of the strong players (furnace FC8 - FC10) from the Whiteout Stats API.

Who is asked: the current members of the fed alliances (data/players.json) whose furnace level is FC8..FC10
(furnace level 70..80; FC bucket = floor(level / 5) - 6, like roster.html). Settings through environment variables:
    TROOPS_FC_MIN (default 8), TROOPS_FC_MAX (default 10)   which FC levels are asked
    TROOPS_WAIT   (default 30)   seconds the API may take to refresh stale profiles before answering (0 = answer at once from storage)
    TROOPS_PAUSE  (default 9)    seconds between two calls of 50 players (Frosty: 360 requests/min; use 55 for the standard key)

Modes:
    python tools/update_troops.py --probe 3     TEST: asks only 3 players (2 of the FC10 players + the ids in TROOPS_PROBE_IDS),
                                                prints the raw answer and writes data/troops_probe.json, changes nothing else
    python tools/update_troops.py               full run: writes data/troops.json = {updated, fc: [min, max], players: {id: {...raw answer...}}}

Cost: one request per player (batches of 50 ids, GET /players?ids=...&include=troops). Only the standard library.
The key comes from the environment variable WOS_API_KEY (GitHub secret), never from a file.
"""
import json, os, sys, time, urllib.parse, urllib.request, urllib.error, pathlib, datetime

API = os.environ.get('WOS_API_BASE', 'https://api.whiteoutstats.com/v1')
UA = 'state646-board/1.0 (+https://www.state646.com)'
ROOT = pathlib.Path(__file__).resolve().parent.parent
PLAYERS = ROOT / 'data' / 'players.json'
OUT = ROOT / 'data' / 'troops.json'
PROBE = ROOT / 'data' / 'troops_probe.json'
FC_MIN = int(os.environ.get('TROOPS_FC_MIN', '8')); FC_MAX = int(os.environ.get('TROOPS_FC_MAX', '10'))
WAIT = int(os.environ.get('TROOPS_WAIT', '30')); PAUSE = float(os.environ.get('TROOPS_PAUSE', '9'))
BATCH = 50
RETRIES = int(os.environ.get('TROOPS_RETRIES', '2')); RETRY_PAUSE = int(os.environ.get('TROOPS_RETRY_PAUSE', '45'))   # second/third try for players the API had no troops for yet
KEY = os.environ.get('WOS_API_KEY', '').strip()


def fc_bucket(lv):
    lv = int(lv or 0)
    return min(10, lv // 5 - 6) if lv >= 35 else 0


def pick_ids():
    """Chief ids of the current members with furnace FC_MIN..FC_MAX, strongest furnace first (then power)."""
    d = json.loads(PLAYERS.read_text(encoding='utf-8'))
    members = set(i for a in (d.get('alliances') or {}).values() for i in (a.get('m') or []))
    rows = [(i, p) for i, p in (d.get('players') or {}).items() if i in members and FC_MIN <= fc_bucket(p.get('f')) <= FC_MAX]
    rows.sort(key=lambda r: (-(r[1].get('f') or 0), -(r[1].get('p') or 0)))
    return [i for i, _ in rows], d


def get(path):
    """GET with retries (429 -> wait, 5xx -> retry). Returns (parsed JSON, headers) or (None, {})."""
    for attempt in range(4):
        req = urllib.request.Request(API + path, headers={'Authorization': 'Bearer ' + KEY, 'User-Agent': UA, 'Accept': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read().decode('utf-8')), dict(r.headers)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = 20
                try: wait = max(5, min(70, int(e.headers.get('Retry-After', '20'))))
                except Exception: pass
                print(f'  429, waiting {wait}s', flush=True); time.sleep(wait); continue
            if e.code >= 500:
                time.sleep(5 * (attempt + 1)); continue
            body = ''
            try: body = e.read().decode('utf-8', 'replace')[:300]
            except Exception: pass
            print(f'  HTTP {e.code}: {body}', flush=True); return None, {}
        except Exception as e:
            print(f'  error: {e}', flush=True); time.sleep(5 * (attempt + 1))
    return None, {}


def players_in(data):
    """The player objects of an answer, whatever its exact shape: {players: [...]}, {players: {id: {...}}}, a list, or a dict keyed by id."""
    def pid(o):
        for k in ('chief_id', 'fid', 'id'):
            if o.get(k) is not None: return str(o[k])
        return None
    out = {}
    def walk(x, depth=0):
        if depth > 3: return
        if isinstance(x, list):
            for o in x:
                if isinstance(o, dict) and pid(o): out[pid(o)] = o
        elif isinstance(x, dict):
            if pid(x) and depth > 0: out[pid(x)] = x; return
            for k, v in x.items():
                if isinstance(v, dict) and k.isdigit() and not pid(v): v = dict(v, chief_id=k)
                if isinstance(v, dict) and pid(v) and k.isdigit(): out[pid(v)] = v
                elif isinstance(v, (list, dict)): walk(v, depth + 1)
    walk(data)
    return out


def slim(o):
    """Keeps only what the pages need: per type [tier, fire crystal level], when the API checked it, and whether it was fresh."""
    t = {}
    for x in (o.get('troops') or []):
        if isinstance(x, dict) and x.get('type'):
            t[str(x['type'])] = [x.get('tier'), x.get('fire_crystal_level')]
    return {'t': t, 'c': int(o.get('troops_checked_at') or 0), 'fresh': bool(o.get('fresh'))}


def fetch(ids):
    q = {'ids': ','.join(ids), 'include': 'troops'}
    if WAIT: q['wait'] = str(WAIT)
    data, hdr = get('/players?' + urllib.parse.urlencode(q, safe=','))
    return data, hdr


def probe(n):
    ids, d = pick_ids()
    extra = [i for i in os.environ.get('TROOPS_PROBE_IDS', '').replace(' ', '').split(',') if i]
    sample = list(dict.fromkeys(ids[:max(1, n - len(extra))] + extra))
    print(f'{len(ids)} players with FC{FC_MIN}-FC{FC_MAX}; probing {sample}', flush=True)
    data, hdr = fetch(sample)
    print('top-level keys:', sorted(data.keys()) if isinstance(data, dict) else type(data).__name__)
    pl = players_in(data)
    print(f'players found in the answer: {len(pl)}')
    for i, o in list(pl.items())[:3]:
        print(f'--- {i}: keys {sorted(o.keys())}')
        print(json.dumps(o, ensure_ascii=False, indent=1)[:2500])
    PROBE.parent.mkdir(parents=True, exist_ok=True)
    PROBE.write_text(json.dumps({'asked': sample, 'headers': {k: v for k, v in (hdr or {}).items() if k.lower().startswith(('x-', 'retry'))}, 'answer': data}, ensure_ascii=False, indent=1), encoding='utf-8')
    print('written: data/troops_probe.json')


def why(o):
    """Short reason why a player came back without troops."""
    if o is None: return 'not in the answer'
    bits = ['refresh=' + str(o.get('refresh'))]
    if o.get('ok') is False: bits.append('ok=false')
    for k in ('error', 'message', 'reason', 'detail', 'retry_after'):
        if o.get(k): bits.append(k + '=' + str(o[k])[:60])
    if isinstance(o.get('troops'), list) and not o['troops']: bits.append('troops empty')
    elif 'troops' not in o: bits.append('no troops key')
    return ', '.join(bits)


def full():
    ids, d = pick_ids()
    print(f'{len(ids)} players with FC{FC_MIN}-FC{FC_MAX} (of {sum(len(a.get("m") or []) for a in (d.get("alliances") or {}).values())} members)', flush=True)
    old = {}
    try: old = json.loads(OUT.read_text(encoding='utf-8'))
    except Exception: pass
    res = dict((old.get('players') or {})); got = set(); stale = 0
    reasons = {}
    todo = list(ids)
    for rnd in range(1 + RETRIES):
        if not todo: break
        if rnd:
            print(f'round {rnd + 1}: {len(todo)} players without troops, asking again in {RETRY_PAUSE}s', flush=True); time.sleep(RETRY_PAUSE)
        miss = []
        for n in range(0, len(todo), BATCH):
            chunk = todo[n:n + BATCH]
            if n: time.sleep(PAUSE)
            data, hdr = fetch(chunk)
            pl = players_in(data) if data else {}
            for i in chunk:
                o = pl.get(i)
                if o and o.get('troops'):
                    if o.get('fresh') is False: stale += 1
                    res[i] = slim(o); got.add(i)
                else:
                    miss.append(i); reasons[i] = why(o)
            left = (hdr or {}).get('X-RateLimit-Remaining-Day')
            print(f'  batch {n // BATCH + 1}: {sum(1 for i in chunk if i in got)}/{len(chunk)} with troops' + (f', {left} requests left today' if left else ''), flush=True)
        todo = miss
    gone = [i for i in res if i not in set(ids)]
    for i in gone: res.pop(i, None)            # no longer in the group (left, or furnace below FC8)
    if todo:
        cnt = {}
        for i in todo: cnt[reasons[i]] = cnt.get(reasons[i], 0) + 1
        print(f'WITHOUT troops after {RETRIES + 1} round(s): {len(todo)} players. Reasons:')
        for r, c in sorted(cnt.items(), key=lambda x: -x[1]): print(f'  {c} x {r}')
        print('  ids (first 10): ' + ', '.join(todo[:10]))
        print(f'::warning::{len(todo)} players returned no troop data (see log)')
    if not got:
        print('nothing could be fetched, file left as it was'); sys.exit(1)
    new = {'fc': [FC_MIN, FC_MAX], 'players': res}
    j = lambda o: json.dumps(o, sort_keys=True, ensure_ascii=False)
    if j({'fc': old.get('fc'), 'players': old.get('players')}) == j(new):
        print(f'no changes ({len(got)} players, {stale} with stale data)'); return
    new['updated'] = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(OUT) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f: f.write(json.dumps(new, ensure_ascii=False, separators=(',', ':'), sort_keys=True))
    os.replace(tmp, OUT)
    print(f'written: {len(got)} players now, {len(res)} in the file ({stale} with stale data, {len(todo)} without troops, {len(gone)} removed)')


if __name__ == '__main__':
    if not KEY: sys.exit('WOS_API_KEY is not set.')
    if '--probe' in sys.argv:
        k = sys.argv.index('--probe'); probe(int(sys.argv[k + 1]) if len(sys.argv) > k + 1 and sys.argv[k + 1].isdigit() else 3)
    else:
        full()
