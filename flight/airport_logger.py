#!/usr/bin/env python3
"""CREATE48 airport traffic logger.
Polls a public ADS-B feed (adsb.lol, fallback airplanes.live) and counts takeoffs and landings at the area
airports on the site map (Sea-Tac, Boeing Field, Renton). Writes one file per run under <out>/airport-runs/ and
rebuilds <out>/airports.json: per-hour averages and the average time between movements for the latest run, the
last 24 hours and the last 7 days. Read-only use of public data; no keys.
"""
import argparse, json, math, os, sys, time, datetime, urllib.request, glob
try:
    from zoneinfo import ZoneInfo
    PT = ZoneInfo('America/Los_Angeles')
except Exception:
    PT = datetime.timezone(datetime.timedelta(hours=-8))

AIRPORTS = {  # id: (name, lat, lon, field elevation ft)
    'SEA': ('Sea-Tac', 47.4490, -122.3093, 433),
    'BFI': ('Boeing Field', 47.5300, -122.3020, 21),
    'RNT': ('Renton', 47.4931, -122.2158, 32),
}
CENTER = (47.50, -122.28); RADIUS_NM = 12
FEEDS = ['https://api.adsb.lol/v2/point/{lat}/{lon}/{r}', 'https://api.airplanes.live/v2/point/{lat}/{lon}/{r}']
UA = {'User-Agent': 'create48-site-map-airport-logger/1.0 (+https://create48.github.io/create48-site-map/)'}
K = math.cos(math.radians(47.5))
NEAR_MI = 3.5      # aircraft this close to an airport are watched for ground/air changes
RUNWAY_MI = 2.3    # first/last-seen low aircraft this close count as a takeoff/landing missed on the ground
LOW_AGL = 900      # ft above the field for those missed-on-the-ground cases
DEDUP_S = 600

def xy(lat, lon):
    return ((lon + 122.3) * 69.17 * K, (lat - 47.5) * 69.0)

APT_XY = {k: xy(v[1], v[2]) for k, v in AIRPORTS.items()}

def nearest(p):
    best = None
    for k, q in APT_XY.items():
        d = math.hypot(p[0] - q[0], p[1] - q[1])
        if best is None or d < best[1]:
            best = (k, d)
    return best

def fetch():
    err = None
    for f in FEEDS:
        try:
            r = urllib.request.urlopen(urllib.request.Request(f.format(lat=CENTER[0], lon=CENTER[1], r=RADIUS_NM), headers=UA), timeout=20)
            d = json.load(r)
            return d.get('ac') or d.get('aircraft') or [], f.split('/')[2]
        except Exception as e:
            err = e
    raise err

def run(minutes, interval):
    t0 = time.time(); t_end = t0 + minutes * 60
    last = {}      # hex -> dict(t, apt, dist, gnd, agl, rate, cs, ty)
    events = []; recent = {}; polls = 0; fails = 0; src = {}

    def add(t, hx, apt, kind, o, how):
        key = (hx, apt, kind)
        if key in recent and t - recent[key] < DEDUP_S:
            return
        recent[key] = t
        events.append({'t': int(t), 'apt': apt, 'k': kind, 'hex': hx, 'cs': o.get('cs', ''), 'ty': o.get('ty', ''), 'how': how})

    while time.time() < t_end:
        tick = time.time()
        try:
            ac, s = fetch(); polls += 1; src[s] = src.get(s, 0) + 1
        except Exception:
            fails += 1; time.sleep(interval); continue
        seen = set()
        for a in ac:
            lat, lon, hx = a.get('lat'), a.get('lon'), a.get('hex')
            if lat is None or lon is None or not hx or (a.get('seen_pos') or 0) > 20:
                continue
            apt, dist = nearest(xy(lat, lon))
            if dist > NEAR_MI:
                continue
            elev = AIRPORTS[apt][3]; ab = a.get('alt_baro'); gs = a.get('gs') or 0
            if ab == 'ground':
                gnd, agl = True, 0
            elif isinstance(ab, (int, float)):
                agl = ab - elev; gnd = agl < 75 and gs < 60
            else:
                continue
            rate = a.get('baro_rate') or a.get('geom_rate') or 0
            cur = {'t': tick, 'apt': apt, 'dist': dist, 'gnd': gnd, 'agl': agl, 'rate': rate,
                   'cs': (a.get('flight') or '').strip(), 'ty': a.get('t') or ''}
            prev = last.get(hx); seen.add(hx)
            if prev and tick - prev['t'] < 120 and prev['apt'] == apt:
                if prev['gnd'] and not gnd:
                    add(tick, hx, apt, 'dep', cur, 'ground-air')
                elif not prev['gnd'] and gnd:
                    add(tick, hx, apt, 'arr', cur, 'air-ground')
            elif not gnd and agl < LOW_AGL and dist < RUNWAY_MI and rate > 300:
                add(tick, hx, apt, 'dep', cur, 'first-seen climbing')
            last[hx] = cur
        # aircraft that vanished low and descending near a runway: count as landings
        for hx, o in list(last.items()):
            if hx in seen:
                continue
            if tick - o['t'] > 60:
                if not o['gnd'] and o['agl'] < LOW_AGL and o['dist'] < RUNWAY_MI and o['rate'] < -300:
                    add(o['t'], hx, o['apt'], 'arr', o, 'last-seen descending')
                del last[hx]
        time.sleep(max(1, interval - (time.time() - tick)))
    return {'v': 1, 'start': int(t0), 'end': int(time.time()), 'interval': interval, 'polls': polls,
            'fails': fails, 'sources': src, 'events': sorted(events, key=lambda e: e['t'])}

def stats(runs, apt):
    cov = 0.0; dep = arr = 0; gaps = {'dep': [], 'arr': [], 'all': []}
    for r in runs:
        span = (r['end'] - r['start']) * r['polls'] / max(1, r['polls'] + r['fails'])
        if span <= 0:
            continue
        cov += span
        ev = [e for e in r['events'] if e['apt'] == apt]
        dep += sum(e['k'] == 'dep' for e in ev); arr += sum(e['k'] == 'arr' for e in ev)
        for k in ('dep', 'arr', 'all'):
            ts = [e['t'] for e in ev if k == 'all' or e['k'] == k]
            gaps[k] += [b - a for a, b in zip(ts, ts[1:])]
    h = cov / 3600
    g = lambda k: round(sum(gaps[k]) / len(gaps[k]) / 60, 1) if gaps[k] else None
    return {'hours': round(h, 1), 'dep': dep, 'arr': arr,
            'dep_hr': round(dep / h, 1) if h else None, 'arr_hr': round(arr / h, 1) if h else None,
            'gap_dep': g('dep'), 'gap_arr': g('arr'), 'gap_all': g('all')}

def summarize(out):
    runs = []
    for f in sorted(glob.glob(os.path.join(out, 'airport-runs', '*.json'))):
        try:
            r = json.load(open(f))
        except Exception:
            continue
        if r.get('v') == 1 and r.get('polls'):
            runs.append(r)
    now = time.time(); latest = runs[-1:] if runs else []
    win = {'latest': latest, 'day': [r for r in runs if r['end'] > now - 86400],
           'week': [r for r in runs if r['end'] > now - 7 * 86400]}
    res = {}
    for apt, (name, *_r) in AIRPORTS.items():
        res[apt] = {'name': name}
        for w, rs in win.items():
            res[apt][w] = stats(rs, apt)
    lr = latest[0] if latest else None
    summary = {'asof': datetime.datetime.now(PT).strftime('%Y-%m-%d %H:%M PT'),
               'latest_run': None if not lr else {
                   'from': datetime.datetime.fromtimestamp(lr['start'], PT).strftime('%b %-d, %-I:%M %p'),
                   'to': datetime.datetime.fromtimestamp(lr['end'], PT).strftime('%-I:%M %p')},
               'airports': res}
    json.dump(summary, open(os.path.join(out, 'airports.json'), 'w'), separators=(',', ':'))
    return summary

if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--out', default='fd')
    ap.add_argument('--minutes', type=float, default=54); ap.add_argument('--interval', type=float, default=10)
    ap.add_argument('--summary-only', action='store_true'); a = ap.parse_args()
    os.makedirs(os.path.join(a.out, 'airport-runs'), exist_ok=True)
    if not a.summary_only:
        r = run(a.minutes, a.interval)
        name = datetime.datetime.fromtimestamp(r['start'], datetime.timezone.utc).strftime('%Y%m%dT%H%M')
        json.dump(r, open(os.path.join(a.out, 'airport-runs', name + '.json'), 'w'), separators=(',', ':'))
        c = {}
        for e in r['events']:
            c[e['apt'] + ' ' + e['k']] = c.get(e['apt'] + ' ' + e['k'], 0) + 1
        print(json.dumps({'polls': r['polls'], 'fails': r['fails'], 'counts': c, 'sources': r['sources']}))
    s = summarize(a.out)
    print(json.dumps({k: v['latest'] for k, v in s['airports'].items()}))
