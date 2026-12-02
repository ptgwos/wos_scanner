#!/usr/bin/env python3
"""Leading State: transfer score (board "state_transfer") of the top 100 of every state in the bracket (Whiteout Stats API).

    data/leading.json              latest status of all states (read by leading.html)
    data/leading/YYYY-MM-DD.json   one snapshot per day (history), date = day the game captured the boards (UTC)
    data/leading/index.json        list of the available days

Cost: ONE request per state (GET /states/<kid>/ranks?board=state_transfer&limit=100). Bracket 536-803 = 268 requests (the daily limit is 5000).
Merged states (e.g. 631 -> 646: the API answers for the old number with the data of the new one) are recognised by identical top-100 data and counted once.
States that do not exist (any more), e.g. 631 after a merger, are detected (HTTP 4xx or an empty answer), remembered under "gone" and only
checked again every GONE_RECHECK days, so they cost (almost) nothing and never break the run.
A state that fails for other reasons (timeout, 5xx) keeps its old values and is marked "stale".
Two brackets: A (data/leading.json, data/leading/, data/leading_scores.json) and an optional B (data/leading_b.json, data/leading_b/,
data/leading_scores_b.json), switchable on leading.html. States that lie in both brackets are fetched only once per run.
Bracket: set by the super admin in access.html (Supabase table ld_settings, public read, read with the URL/key from eventplan-config.js);
environment WOS_FIRST / WOS_LAST override it (tests); fallback = the bracket of the last data/leading.json, then 536-803.
When the bracket changes, the old history is moved to data/leading_archive/<first>-<last>/ and the new one starts fresh.
Settings (environment): WOS_FIRST / WOS_LAST (bracket), WOS_PAUSE (seconds between requests, default 1.2), WOS_MAXMIN (stop after this many minutes
and keep the rest as it was, default 40), WOS_FORCE_GONE=1 (check the "gone" states again now), WOS_KIDS="646,622" (only these states, for tests).
Only the Python standard library. The key comes from the environment variable WOS_API_KEY (GitHub secret).
"""
import json, os, re, shutil, sys, time, urllib.request, urllib.error

BASE = os.environ.get('WOS_API_BASE', 'https://api.whiteoutstats.com/v1')
UA = 'state646-board/1.0 (+https://www.state646.com)'
OUT = os.environ.get('WOS_OUT', 'data')
FIRST, LAST = 536, 803                  # the bracket that is being processed (set per bracket in run_slot())
BRK = {}                                # {'a': (first, last, source), 'b': (first, last, source) or None}
CACHE = {}                              # kid -> (code, entry): a state in both brackets costs one request
NAMES = {'a': ('leading.json', 'leading', 'leading_scores.json', 'leading_archive'), 'b': ('leading_b.json', 'leading_b', 'leading_scores_b.json', 'leading_archive_b')}
PAUSE = float(os.environ.get('WOS_PAUSE', '1.2'))
MAXMIN = float(os.environ.get('WOS_MAXMIN', '40'))
GONE_RECHECK = 14                       # days
BOARD = 'state_transfer'
ALIASES = ('state_transfer', 'migrant_score')      # the API now names this board 'migrant_score' in its answer (seen 2026-11-16); both are accepted
NOTE = []
KEY = os.environ.get('WOS_API_KEY', '').strip()
if not KEY:
    sys.exit('WOS_API_KEY is not set.')
T0 = time.time()


DIAG = []      # what the API really answered when a state gave no ranking (printed for the first few, helps to find out why)


def diag(msg):
    if len(DIAG) < 3:
        DIAG.append(msg); print('  diagnosis: ' + msg, flush=True)


def get(path, timeout=40, tries=3):
    """Returns (status, json). status: 200 ok | 'gone' (HTTP 400/403/404/410: the state does not exist or is not served) | 'err' (everything else)."""
    for attempt in range(tries):
        req = urllib.request.Request(BASE + path, headers={'Authorization': 'Bearer ' + KEY, 'User-Agent': UA, 'Accept': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return 200, json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = 20
                try: wait = max(5, min(70, int(e.headers.get('Retry-After', '20'))))
                except Exception: pass
                print(f'  429, waiting {wait}s', flush=True); time.sleep(wait); continue
            if e.code in (400, 403, 404, 410):
                try: body = e.read().decode('utf-8', 'replace')[:300].replace('\n', ' ')
                except Exception: body = ''
                diag(f'{path} -> HTTP {e.code} {body}')
                return 'gone', None
            if e.code == 401: sys.exit('HTTP 401: the API key is not accepted (WOS_API_KEY).')
            if e.code >= 500: time.sleep(5 * (attempt + 1)); continue
            return 'err', None
        except Exception as e:
            print(f'  error: {e}', flush=True); time.sleep(5 * (attempt + 1))
    return 'err', None


def write_usage(path, by):
    """data/usage.json: remaining API allowance (GET /usage is free). Never breaks the run."""
    try:
        req = urllib.request.Request(BASE + '/usage', headers={'Authorization': 'Bearer ' + KEY, 'User-Agent': UA, 'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=30) as r: d = json.loads(r.read().decode('utf-8'))
        dl = d.get('daily') or {}
        if not d.get('ok') or not isinstance(dl.get('remaining'), int): return
        out = {'frosty': bool(d.get('frosty')), 'daily': {k: dl.get(k) for k in ('limit', 'used', 'remaining', 'resets_at')},
               'minute_limit': (d.get('minute') or {}).get('limit'), 'updated': int(time.time()), 'by': by}
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        with open(path + '.tmp', 'w', encoding='utf-8') as f: json.dump(out, f, separators=(',', ':'))
        os.replace(path + '.tmp', path)
        print(f"usage: {dl.get('remaining')} of {dl.get('limit')} requests left today", flush=True)
    except Exception as e:
        print(f'usage skipped: {e}', flush=True)


def load(p):
    try:
        with open(p, encoding='utf-8') as f: return json.load(f)
    except Exception:
        return None


def resolve_ranges(old_a, old_b):
    """Brackets: environment (tests) > Supabase table ld_settings (set in access.html) > last leading.json > 536-803. B only when set (or environment)."""
    fa = la = fb = lb = None; src_a = src_b = 'default'
    if old_a.get('first') and old_a.get('last'): fa, la, src_a = int(old_a['first']), int(old_a['last']), 'last run'
    if old_b.get('first') and old_b.get('last'): fb, lb, src_b = int(old_b['first']), int(old_b['last']), 'last run'
    url, key = os.environ.get('SUPABASE_URL', '').strip().rstrip('/'), os.environ.get('SUPABASE_KEY', '').strip()
    if not (url and key):
        try:    # no secrets needed: the public URL and key from eventplan-config.js (as in update_players.py)
            cfg = open('eventplan-config.js', encoding='utf-8').read()
            mu = re.search(r'''\burl\b["']?\s*:\s*["']([^"']+)["']''', cfg); mk = re.search(r'''\bkey\b["']?\s*:\s*["']([^"']+)["']''', cfg)
            if mu and mk: url, key = mu.group(1).strip().rstrip('/'), mk.group(1).strip()
        except Exception:
            pass
    if url and key:
        h = {'apikey': key, 'Accept': 'application/json', 'User-Agent': UA}
        if key.startswith('eyJ'): h['Authorization'] = 'Bearer ' + key
        rows = None
        for cols, two in (('first_kid,last_kid,first_kid_b,last_kid_b', True), ('first_kid,last_kid', False)):     # the second form works before the SQL update was run
            try:
                with urllib.request.urlopen(urllib.request.Request(url + '/rest/v1/ld_settings?select=' + cols + '&id=eq.1', headers=h), timeout=30) as r:
                    rows = json.loads(r.read().decode('utf-8'))
                break
            except Exception as e:
                print(f'bracket setting not readable with columns {cols} ({e})', flush=True)
        if rows:
            r0 = rows[0]
            try:
                if int(r0['first_kid']) <= int(r0['last_kid']): fa, la, src_a = int(r0['first_kid']), int(r0['last_kid']), 'access.html setting'
                if r0.get('first_kid_b') and r0.get('last_kid_b') and int(r0['first_kid_b']) <= int(r0['last_kid_b']): fb, lb, src_b = int(r0['first_kid_b']), int(r0['last_kid_b']), 'access.html setting'
                elif 'first_kid_b' in r0: fb = lb = None                   # B was switched off in access.html
            except Exception as e:
                print(f'bracket setting unusable ({e})', flush=True)
    ef, el = os.environ.get('WOS_FIRST', '').strip(), os.environ.get('WOS_LAST', '').strip()
    if ef and el: fa, la, src_a = int(ef), int(el), 'environment'
    ebf, ebl = os.environ.get('WOS_FIRST_B', '').strip(), os.environ.get('WOS_LAST_B', '').strip()
    if ebf and ebl: fb, lb, src_b = int(ebf), int(ebl), 'environment'
    if not (fa and la): fa, la, src_a = 536, 803, 'default'
    BRK['a'] = (fa, la, src_a); BRK['b'] = (fb, lb, src_b) if (fb and lb) else None
    print(f'Bracket A {fa}-{la} (source: {src_a})' + (f', bracket B {fb}-{lb} (source: {src_b})' if BRK['b'] else ', no bracket B'), flush=True)


def stamp(t):
    return time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(t)) if t else 'unknown'


SCORES = {}


def fetch_state(kid):
    """-> ('ok', entry) | ('gone', None) | ('err', None); the second element is True when it came from the cache (no request was made)"""
    if kid in CACHE: return CACHE[kid][0], CACHE[kid][1], True
    code, e = fetch_state_net(kid)
    CACHE[kid] = (code, e)
    return code, e, False


def fetch_state_net(kid):
    code, d = get(f'/states/{kid}/ranks?board={BOARD}&limit=100')
    if code != 200: return code, None
    b = None
    for al in ALIASES:                                      # the requested name first, then the alias
        for x in (d or {}).get('boards') or []:
            if x.get('key') == al and b is None: b = x
    if b is not None and b.get('key') != BOARD and not NOTE:
        NOTE.append(1); print(f"  note: the API answers with board '{b.get('key')}' instead of '{BOARD}' - accepted (same ranking assumed, please compare the scores).", flush=True)
    rows = [r for r in ((b or {}).get('rows') or []) if isinstance(r.get('score'), (int, float))]
    if not rows:
        bl = [(x.get('key'), len(x.get('rows') or []), (x.get('rows') or [{}])[0] if x.get('rows') else None) for x in ((d or {}).get('boards') or [])]
        diag(f'{BOARD} for state {kid} -> HTTP 200 but no usable rows; top-level keys {sorted((d or {}).keys())}; boards {str(bl)[:300]}')
        return 'gone', None                       # answered, but there is no ranking: the state does not exist (any more)
    scores = [float(r['score']) for r in rows]
    cap = (b or {}).get('captured_at')
    # Merged states: the API may answer for the old number with the data of the state it was merged into. If the answer names its own state, remember it.
    own = None
    for src in (d, b or {}):
        for f in ('kid', 'state', 'state_id', 'stateId'):
            v = (src or {}).get(f)
            if isinstance(v, int) or (isinstance(v, str) and v.isdigit()): own = int(v); break
        if own: break
    SCORES[str(kid)] = sorted((int(x) for x in scores), reverse=True)      # research file: all scores of this state (no extra API call)
    return 'ok', {'kid': own, 's': int(sum(scores)), 'n': len(scores), 't1': int(max(scores)), 'c': int(min(scores)), 'cap': int(float(cap)) if cap else None}


def dedupe(states, gone, today):
    """Merged states: several numbers that answer with the very same top 100 are ONE state. Keep one, the others go to "gone" and "merged"."""
    OWN = int(os.environ.get('WOS_OWN', '646') or 646)
    groups = {}
    for k, v in states.items(): groups.setdefault((v.get('s'), v.get('n'), v.get('t1'), v.get('c')), []).append(k)
    merged = {}
    for ks in groups.values():
        if len(ks) < 2: continue
        def score(k):                                   # the real state: the one the API names itself, else our own state, else the highest number
            v = states[k]; return (v.get('kid') == int(k), int(k) == OWN, int(k))
        keep = max(ks, key=score)
        for k in ks:
            if k != keep:
                merged[k] = int(keep); states.pop(k, None); gone[k] = today
    return merged


def run_slot(slot, old):
    """One bracket (slot 'a' or 'b'). Returns the exit code part (0 or 1)."""
    global FIRST, LAST
    FJ, FD, FS, FA = NAMES[slot]
    FIRST, LAST = BRK[slot][0], BRK[slot][1]
    SCORES.clear()
    print(f'===== Bracket {slot.upper()}: states {FIRST}-{LAST} =====', flush=True)
    only = [int(x) for x in re.findall(r'\d+', os.environ.get('WOS_KIDS', ''))]
    kids = only or list(range(FIRST, LAST + 1))
    # a different bracket (new transfer cycle): start fresh; the old history is archived once the new data is there
    changed = bool(old.get('first') and old.get('last')) and (int(old['first']), int(old['last'])) != (FIRST, LAST) and not only
    if changed:
        print(f"The bracket changed ({old['first']}-{old['last']} -> {FIRST}-{LAST}): the history starts fresh, the old one is archived.", flush=True)
        prev_old, old = old, {}
    else:
        prev_old = None
    states, gone = dict(old.get('states') or {}), dict(old.get('gone') or {})
    today = time.strftime('%Y-%m-%d', time.gmtime())
    force_gone = os.environ.get('WOS_FORCE_GONE', '') == '1'
    n_req = n_ok = n_err = n_gone = n_skip = 0
    fails_in_row = 0; lost_prev = 0
    print(f'Leading State: {len(kids)} states ({kids[0]}-{kids[-1]}), board {BOARD}', flush=True)
    for kid in kids:
        k = str(kid)
        if k in gone and not force_gone:
            try: age = (time.mktime(time.strptime(today, '%Y-%m-%d')) - time.mktime(time.strptime(gone[k], '%Y-%m-%d'))) / 86400
            except Exception: age = 99
            if age < GONE_RECHECK: n_skip += 1; continue
        if (time.time() - T0) / 60 > MAXMIN:
            print(f'Time limit of {MAXMIN:g} min reached at state {kid}; the remaining states keep their old values.', flush=True); break
        code, e, cached = fetch_state(kid); n_req += 0 if cached else 1
        if code == 'ok':
            if n_ok == 0 and k in states: print(f"  check state {k}: top-1 before {states[k].get('t1')}, now {e.get('t1')}; sum before {states[k].get('s')}, now {e.get('s')}", flush=True)
            states[k] = e; gone.pop(k, None); n_ok += 1; fails_in_row = 0
        elif code == 'gone':
            if k in states: lost_prev += 1
            states.pop(k, None); gone[k] = today; n_gone += 1; fails_in_row = 0
            if n_ok == 0 and lost_prev >= 10:
                # the states that worked last time all answer without a ranking: the board is closed or the API changed. Do not burn the daily allowance on the rest.
                print(f'The first {lost_prev} states that had data before all answer without a ranking: the board seems to be closed (or the API changed). Stopping, old files are kept.', flush=True); break
        else:
            n_err += 1; fails_in_row += 1
            if k in states: states[k]['stale'] = True
            if fails_in_row >= 8: print('8 failures in a row: the API seems to have a problem, stopping. Old values are kept.', flush=True); break
        if not cached: time.sleep(PAUSE)
    merged = dedupe(states, gone, today)
    if merged: print('Merged states (identical data, dropped): ' + ', '.join(f'{a} -> {b}' for a, b in sorted(merged.items())), flush=True)
    old_merged = dict(old.get('merged') or {}); old_merged.update(merged)
    merged = {a: b for a, b in old_merged.items() if a in gone}
    caps = [v['cap'] for v in states.values() if v.get('cap') and not v.get('stale')]
    cap = max(caps) if caps else old.get('captured')
    for k, v in states.items():
        if k in {str(x) for x in kids} and not v.get('stale'): v.pop('stale', None)
    out = {'sample': False, 'board': BOARD, 'first': FIRST, 'last': LAST, 'captured': cap, 'updated': int(time.time()),
           'states': dict(sorted(states.items(), key=lambda kv: int(kv[0]))), 'gone': dict(sorted(gone.items(), key=lambda kv: int(kv[0]))), 'merged': merged}
    print(f'{n_req} requests: {n_ok} ok, {n_gone} without ranking (gone), {n_err} failed, {n_skip} known-gone skipped. Game capture {stamp(cap)}.', flush=True)
    if n_ok == 0:
        print('Nothing usable was fetched, files left as they were.'); return 1
    # research file data/leading_scores.json: the top-100 scores of every state (written on every run, also when nothing else changed)
    os.makedirs(OUT, exist_ok=True)
    try:
        oldsc = load(os.path.join(OUT, FS)) or {}
        sc = dict(oldsc.get('states') or {}); sc.update(SCORES)
        sc = {k: v for k, v in sc.items() if k in out['states']}
        with open(os.path.join(OUT, FS) + '.tmp', 'w', encoding='utf-8') as f:
            json.dump({'captured': cap, 'updated': int(time.time()), 'states': dict(sorted(sc.items(), key=lambda kv: int(kv[0])))}, f, separators=(',', ':'))
        os.replace(os.path.join(OUT, FS) + '.tmp', os.path.join(OUT, FS))
    except Exception as e:
        print(f'scores file skipped: {e}', flush=True)
    same = old.get('states') == out['states'] and old.get('gone') == out['gone'] and old.get('merged') == out['merged'] and old.get('captured') == cap
    if same:
        print('Nothing changed since the last run, nothing written.'); return 0
    if prev_old is not None:                                  # archive the history of the old bracket
        ad = os.path.join(OUT, FA, f"{prev_old['first']}-{prev_old['last']}")
        os.makedirs(ad, exist_ok=True)
        try:
            with open(os.path.join(ad, 'leading_final.json'), 'w', encoding='utf-8') as f: json.dump(prev_old, f, ensure_ascii=False, separators=(',', ':'))
            ld = os.path.join(OUT, FD)
            for fn in (os.listdir(ld) if os.path.isdir(ld) else []):
                if fn.endswith('.json'): shutil.move(os.path.join(ld, fn), os.path.join(ad, fn))
            print(f'Old history archived in {ad}', flush=True)
        except Exception as e:
            print(f'archiving failed: {e}', flush=True)
    os.makedirs(os.path.join(OUT, FD), exist_ok=True)
    day = time.strftime('%Y-%m-%d', time.gmtime(cap)) if cap else today
    snap = {'captured': cap, 's': {k: [v['s'], v['n'], v.get('c')] for k, v in out['states'].items() if not v.get('stale')}}
    for path, data in ((os.path.join(OUT, FJ), out), (os.path.join(OUT, FD, day + '.json'), snap)):
        with open(path + '.tmp', 'w', encoding='utf-8') as f: json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(path + '.tmp', path)
    d = os.path.join(OUT, FD)
    days = sorted(f[:-5] for f in os.listdir(d) if re.fullmatch(r'\d{4}-\d{2}-\d{2}\.json', f))
    with open(os.path.join(d, 'index.json') + '.tmp', 'w', encoding='utf-8') as f: json.dump({'dates': days}, f, separators=(',', ':'))
    os.replace(os.path.join(d, 'index.json') + '.tmp', os.path.join(d, 'index.json'))
    print(f'Written: data/{FJ} and data/{FD}/{day}.json ({len(days)} days of history).', flush=True)
    return 1 if n_err > max(3, len(kids) // 20) else 0      # a few failed states are no reason to mark the whole run as failed


def main():
    old = {s_: (load(os.path.join(OUT, NAMES[s_][0])) or {}) for s_ in ('a', 'b')}
    for s_ in old:
        if old[s_].get('sample'): old[s_] = {}
    resolve_ranges(old['a'], old['b'])
    # the run_slot code reads "old" for its own bracket; the bracket-change test uses old['first'/'last']
    rc = 0
    for slot in ('a', 'b'):
        if not BRK.get(slot): continue
        rc = max(rc, run_slot(slot, old[slot]))
    write_usage(os.path.join(OUT, 'usage.json'), 'leading state job')
    return rc


if __name__ == '__main__':
    sys.exit(main())
