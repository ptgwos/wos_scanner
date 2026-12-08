#!/usr/bin/env python3
"""Fetch the status of all facilities of a state (Whiteout Stats API, ONE request) and store it in Supabase (table fac_state).

- facilities.html shows PROTECTED / VULNERABLE and a countdown from this table
- the facilities are matched by their X/Y coordinates (the API ids are not used by the page)
- API key: environment variable WOS_API_KEY (never from a file)
- write access: the secret FAC_SYNC_SECRET (GitHub secret) - the database function fac_state_put checks it
- the Supabase URL and the public key come from eventplan-config.js (same as the pages), or from SUPABASE_URL / SUPABASE_KEY
- the API answers from its cache first and refreshes in the background: when 'fresh' is false the script asks again after retry_after
- nothing is written if the answer looks incomplete (fewer than MIN_ROWS facilities)

Usage:  python tools/update_facilities.py            # fetch and store
        python tools/update_facilities.py --dry-run  # fetch and print only (needs only WOS_API_KEY)
"""
import json, os, pathlib, re, sys, time, urllib.error, urllib.request

API = os.environ.get('WOS_API_BASE', 'https://api.whiteoutstats.com/v1')
KID = os.environ.get('FAC_KID', '646')
MIN_ROWS = 60
UA = 'state646-board/1.0 (+https://www.state646.com)'
ROOT = pathlib.Path(__file__).resolve().parent.parent
DRY = '--dry-run' in sys.argv

key = os.environ.get('WOS_API_KEY', '').strip()
if not key: sys.exit('WOS_API_KEY is not set')

def http(url, headers=None, body=None, timeout=60, tries=4):
    for i in range(tries):
        h = {'User-Agent': UA, 'Accept': 'application/json'}; h.update(headers or {})
        data = None
        if body is not None: data = json.dumps(body).encode('utf-8'); h['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode('utf-8') or 'null')
        except urllib.error.HTTPError as e:
            txt = ''
            try: txt = e.read().decode('utf-8', 'replace')[:300]
            except Exception: pass
            if e.code == 429 and i < tries - 1:
                wait = int(e.headers.get('Retry-After') or 20); print(f'  429, waiting {wait}s', flush=True); time.sleep(min(wait, 90)); continue
            sys.exit(f'HTTP {e.code} from {url.split("?")[0]}: {txt}')
        except urllib.error.URLError as e:
            if i < tries - 1: time.sleep(5); continue
            sys.exit(f'No connection to {url.split("?")[0]}: {e}')

def fetch_facilities():
    url = f'{API}/states/{KID}/facilities'
    hdr = {'Authorization': 'Bearer ' + key}
    d = http(url, hdr)
    for _ in range(3):      # cached answer with a queued refresh: ask again once it has had time
        if not (isinstance(d, dict) and d.get('fresh') is False and d.get('refresh') == 'queued'): break
        wait = (d.get('retry_after') or 2) + 1
        print(f'  cached data, refresh queued - asking again in {wait}s', flush=True); time.sleep(wait)
        d = http(url, hdr)
    if not (isinstance(d, dict) and isinstance(d.get('facilities'), list)): sys.exit('Unexpected answer from the API (no facilities list)')
    return d

def rows_from(d):
    out = []
    for f in d['facilities']:
        if not isinstance(f.get('x'), int) or not isinstance(f.get('y'), int): continue
        o = f.get('owner') if isinstance(f.get('owner'), dict) else {}
        out.append({'x': f['x'], 'y': f['y'], 'api_id': f.get('facility_id'), 'state': str(f.get('state') or 'unknown'),
                    'owner': o.get('abbr') or '', 'end_time': f.get('end_time') if isinstance(f.get('end_time'), (int, float)) else None,
                    'verified': bool(f.get('verified')), 'src_updated': f.get('updated_at') if isinstance(f.get('updated_at'), (int, float)) else None})
    return out

def supabase():
    url, k = os.environ.get('SUPABASE_URL', '').strip().rstrip('/'), os.environ.get('SUPABASE_KEY', '').strip()
    if not (url and k):
        cfg = (ROOT / 'eventplan-config.js').read_text(encoding='utf-8')
        mu = re.search(r'''\burl\b["']?\s*:\s*["']([^"']+)["']''', cfg); mk = re.search(r'''\bkey\b["']?\s*:\s*["']([^"']+)["']''', cfg)
        if not (mu and mk): sys.exit('No Supabase URL / key found (eventplan-config.js)')
        url, k = mu.group(1).strip().rstrip('/'), mk.group(1).strip()
    return url, k

d = fetch_facilities()
rows = rows_from(d)
cnt = {}
for r in rows: cnt[r['state']] = cnt.get(r['state'], 0) + 1
print(f'{len(rows)} facilities (API total {d.get("total")}), fresh={d.get("fresh")}, states: {cnt}', flush=True)
if len(rows) < MIN_ROWS: sys.exit(f'Only {len(rows)} facilities in the answer (expected at least {MIN_ROWS}) - nothing written')
if DRY:
    print('dry run: nothing written'); sys.exit(0)

secret = os.environ.get('FAC_SYNC_SECRET', '').strip()
if not secret: sys.exit('FAC_SYNC_SECRET is not set')
url, k = supabase()
h = {'apikey': k}
if k.startswith('eyJ'): h['Authorization'] = 'Bearer ' + k
n = http(url + '/rest/v1/rpc/fac_state_put', h, {'p_secret': secret, 'p_rows': rows})
print(f'stored {n} rows in fac_state')
