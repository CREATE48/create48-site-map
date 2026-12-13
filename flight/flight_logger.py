#!/usr/bin/env python3
"""CREATE48 overflight logger.
Polls a public ADS-B feed (adsb.lol, fallback airplanes.live) for aircraft over King County, rebuilds short
tracks, and counts low passes over each site-map property (read from index.html). Writes one file per run under
<out>/runs/ and rebuilds <out>/overfly.json (rolling 28-day summary). Read-only use of public data; no keys.
"""
import argparse, json, math, os, re, sys, time, datetime, urllib.request, collections, glob
try:
    from zoneinfo import ZoneInfo
    PT = ZoneInfo('America/Los_Angeles')
except Exception:
    PT = datetime.timezone(datetime.timedelta(hours=-8))

CENTER = (47.52, -122.10); RADIUS_NM = 35
FEEDS = ['https://api.adsb.lol/v2/point/{lat}/{lon}/{r}', 'https://api.airplanes.live/v2/point/{lat}/{lon}/{r}']
UA = {'User-Agent': 'create48-site-map-overflight-logger/1.0 (+https://create48.github.io/create48-site-map/)'}
K = math.cos(math.radians(47.5))

def xy(lat, lon):  # miles, local plane
    return ((lon + 122.3) * 69.17 * K, (lat - 47.5) * 69.0)

def seg_dist(p, a, b):  # distance from p to segment ab, and fraction t
    ax, ay = a; bx, by = b; px, py = p
    dx, dy = bx - ax, by - ay; L2 = dx * dx + dy * dy
    t = 0 if L2 == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(ax + t * dx - px, ay + t * dy - py), t

def load_props(index):
    h = open(index, encoding='utf-8').read()
    m = re.search(r'const PROPS=(\[.*?\]);\n', h, re.S)
    out = {}
    if m:
        for p in json.loads(m.group(1)):
            if 'lat' in p and 'lon' in p:
                out[p['id']] = {'name': p['name'], 'xy': xy(p['lat'], p['lon'])}
    return out

def fetch():
    for f in FEEDS:
        try:
            r = urllib.request.urlopen(urllib.request.Request(f.format(lat=CENTER[0], lon=CENTER[1], r=RADIUS_NM), headers=UA), timeout=20)
            d = json.load(r)
            return d.get('ac') or d.get('aircraft') or [], f.split('/')[2]
        except Exception as e:
            err = e
    raise err

def run(props, minutes, interval):
    last = {}; passes = []; seen = {}; polls = 0; fails = 0; src = collections.Counter()
    t_end = time.time() + minutes * 60; t0 = time.time()
    while time.time() < t_end:
        tick = time.time()
        try:
            ac, s = fetch(); polls += 1; src[s] += 1
        except Exception:
            fails += 1; time.sleep(interval); continue
        for a in ac:
            alt = a.get('alt_baro'); lat = a.get('lat'); lon = a.get('lon')
            if lat is None or lon is None or not isinstance(alt, (int, float)) or alt > 10000:
                continue
            if (a.get('seen_pos') or 0) > 20:
                continue
            hx = a.get('hex'); cur = (tick, xy(lat, lon), alt)
            prev = last.get(hx); last[hx] = cur
            if not prev or tick - prev[0] > 75:
                prev = (tick, cur[1], alt)
            for pid, p in props.items():
                if abs(p['xy'][0] - cur[1][0]) > 3 or abs(p['xy'][1] - cur[1][1]) > 3:
                    continue
                d, t = seg_dist(p['xy'], prev[1], cur[1])
                if d > 1.0:
                    continue
                al = prev[2] + (alt - prev[2]) * t
                key = (hx, pid); k0 = seen.get(key)
                if k0 and tick - k0[0] < 900:
                    if d < k0[1]['d']:
                        k0[1].update(d=round(d, 3), alt=int(al))
                    continue
                rec = {'t': int(tick), 'hex': hx, 'cs': (a.get('flight') or '').strip(), 'ty': a.get('t') or '', 'p': pid,
                       'd': round(d, 3), 'alt': int(al), 'gs': a.get('gs')}
                seen[key] = (tick, rec); passes.append(rec)
        time.sleep(max(1, interval - (time.time() - tick)))
    return {'start': int(t0), 'end': int(time.time()), 'interval': interval, 'polls': polls, 'fails': fails,
            'sources': dict(src), 'passes': passes}

def summarize(out, props, days=28):
    files = sorted(glob.glob(os.path.join(out, 'runs', '*.json')))
    cutoff = time.time() - days * 86400
    cov = collections.defaultdict(float)  # covered seconds per PT day
    cnt = collections.defaultdict(lambda: collections.Counter())
    hours = collections.defaultdict(lambda: collections.Counter())
    ops = collections.defaultdict(lambda: collections.Counter())
    for f in files:
        try:
            r = json.load(open(f))
        except Exception:
            continue
        if r['end'] < cutoff or r['polls'] == 0:
            continue
        span = (r['end'] - r['start']) * r['polls'] / max(1, r['polls'] + r['fails'])
        day = datetime.datetime.fromtimestamp(r['start'], PT).date().isoformat()
        cov[day] += span
        for p in r['passes']:
            dt = datetime.datetime.fromtimestamp(p['t'], PT); dd = dt.date().isoformat()
            k = []
            if p['d'] <= 0.5 and p['alt'] < 3000: k.append('h05')
            if p['d'] <= 0.5 and p['alt'] < 1500: k.append('l05')
            if p['d'] <= 1.0 and p['alt'] < 3000: k.append('h1')
            if p['d'] <= 1.0: k.append('a1')
            for x in k: cnt[(p['p'], dd)][x] += 1
            if 'h05' in k or ('h1' in k):
                hours[p['p']][dt.hour] += 1
                op = re.match(r'[A-Z]{3}(?=\d)', p['cs'] or '')
                ops[p['p']][op.group(0) if op else ('GA/other' if p['cs'] else 'unknown')] += 1
    tot_h = sum(cov.values()) / 3600
    res = {}
    for pid in props:
        agg = collections.Counter(); best = (None, 0); pd = []
        for day, s in cov.items():
            c = cnt.get((pid, day), collections.Counter()); agg.update(c)
            if s >= 18 * 3600:
                pd.append((day, c['h05']));
                if c['h05'] > best[1]: best = (day, c['h05'])
        f = 86400 / (sum(cov.values()) or 1)  # scale to per-day
        hr = hours[pid].most_common(1)
        res[pid] = {'h05': round(agg['h05'] * f, 1), 'l05': round(agg['l05'] * f, 1), 'h1': round(agg['h1'] * f, 1),
                    'a1': round(agg['a1'] * f, 1), 'max': list(best) if best[0] else None,
                    'peak': hr[0][0] if hr else None, 'ops': ops[pid].most_common(3)}
    full = sorted(d for d, s in cov.items() if s >= 18 * 3600)
    summary = {'asof': datetime.datetime.now(PT).strftime('%Y-%m-%d %H:%M PT'), 'hours': round(tot_h, 1),
               'days': len(cov), 'full_days': len(full), 'first': min(cov) if cov else None, 'props': res}
    json.dump(summary, open(os.path.join(out, 'overfly.json'), 'w'), separators=(',', ':'))
    return summary

if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--index', default='index.html'); ap.add_argument('--out', default='fd')
    ap.add_argument('--minutes', type=float, default=54); ap.add_argument('--interval', type=float, default=15)
    ap.add_argument('--summary-only', action='store_true'); a = ap.parse_args()
    props = load_props(a.index)
    if not props:
        sys.exit('no properties found in ' + a.index)
    os.makedirs(os.path.join(a.out, 'runs'), exist_ok=True)
    if not a.summary_only:
        r = run(props, a.minutes, a.interval)
        name = datetime.datetime.fromtimestamp(r['start'], datetime.timezone.utc).strftime('%Y%m%dT%H%M')
        json.dump(r, open(os.path.join(a.out, 'runs', name + '.json'), 'w'), separators=(',', ':'))
        print(json.dumps({'polls': r['polls'], 'fails': r['fails'], 'passes': len(r['passes']), 'sources': r['sources']}))
    s = summarize(a.out, props)
    print(json.dumps({'hours': s['hours'], 'days': s['days']}))
