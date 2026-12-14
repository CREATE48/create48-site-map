#!/usr/bin/env python3
"""Adds site-condition data for properties missing from the site map's COND block.

Usage: python3 conditions_tool.py --html <saved site map HTML>   (edits the file in place)
For each PROPS entry with lat/lon that has no COND.p entry, it computes:
  nz  ambient noise, energy average over a 1/4-mile circle (US DOT BTS 2020 noise map tiles, road+rail+aviation)
  cl  12 months of [mean temp F, mean high, mean low, feels-like high, rain in, wet days] (Open-Meteo ERA5, 2016-2025)
  aq  12 months of [AQI, PM2.5 ug/m3, % days PM2.5 AQI>100, ozone AQI] (EPA AirData daily files 2021-2025)
  ht  Landsat summer surface temperature, 1/4-mile mean, and its difference from the other sites on the same days
  el  [elevation ft, min ft, max ft within 1/4 mile] (AWS terrain tiles, z12)
  tr  WSDOT 2025 state-route AADT within 1/4 mile and 1 mile
Properties that leave the map are moved to COND.arch (kept for future use, not shown). When a new property is
within 1 mile of a current or archived one, its regional data (climate, air) is reused from it; within 0.1 mile,
everything is reused.
Needs: pip install numpy pandas pillow rasterio pyproj --break-system-packages
"""
import argparse, collections, glob, io, json, math, os, re, statistics as st, sys, urllib.parse, urllib.request
import numpy as np
from PIL import Image

UA = {'User-Agent': 'create48-site-map-conditions/1.0'}
def get(url, timeout=120, data=None, headers=None):
    h = dict(UA); h.update(headers or {})
    return urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout).read()

# ---------- noise ----------
NZ_TILE = 'https://geo.dot.gov/server/rest/services/Hosted/NTAD_Noise_2020_CONUS_Aviation_Road_Rail/MapServer/tile/{z}/{y}/{x}'
NZ_COLS = [((255,193,7),47.5),((255,128,0),52.5),((255,0,0),57.5),((255,51,153),65.0),((163,0,204),75.0),((82,0,204),85.0),((0,0,255),92.0)]
_tiles = {}
def nz_tile(z, x, y):
    k = (z, x, y)
    if k not in _tiles:
        try:
            _tiles[k] = Image.open(io.BytesIO(get(NZ_TILE.format(z=z, x=x, y=y)))).convert('RGBA')
        except urllib.error.HTTPError as e:
            if e.code != 404: raise
            _tiles[k] = None
    return _tiles[k]
def merc_px(lat, lon, z):
    n = 2 ** z
    return (lon + 180) / 360 * n * 256, (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n * 256
def noise(lat, lon, z=12):
    cx, cy = merc_px(lat, lon, z); mpp = 156543.033928 / 2 ** z * math.cos(math.radians(lat)); r = 402.336 / mpp
    bands = collections.Counter(); tot = 0; e = 0.0
    for py in range(int(cy - r), int(cy + r) + 1):
        for px in range(int(cx - r), int(cx + r) + 1):
            if (px + .5 - cx) ** 2 + (py + .5 - cy) ** 2 > r * r: continue
            t = nz_tile(z, px // 256, py // 256); tot += 1
            p = t.getpixel((px % 256, py % 256)) if t else (0, 0, 0, 0)
            v = None if p[3] < 128 else min(NZ_COLS, key=lambda cv: sum((a - b) ** 2 for a, b in zip(cv[0], p[:3])))[1]
            bands[v] += 1; e += 10 ** ((v or 40.0) / 10)
    ge = lambda th: round(100 * sum(k for b, k in bands.items() if b is not None and b >= th) / tot)
    return {'avg': round(10 * math.log10(e / tot), 1), 'p55': ge(55), 'p65': ge(65), 'q45': round(100 * bands[None] / tot), 'px': tot}

# ---------- climate ----------
def climate(lat, lon):
    V = 'temperature_2m_mean,temperature_2m_max,temperature_2m_min,apparent_temperature_max,precipitation_sum'
    q = dict(latitude=round(lat * 20) / 20, longitude=round(lon * 20) / 20, start_date='2016-01-01', end_date='2025-12-31', daily=V,
             timezone='America/Los_Angeles', temperature_unit='fahrenheit', precipitation_unit='inch')
    dl = json.loads(get('https://archive-api.open-meteo.com/v1/archive?' + urllib.parse.urlencode(q), 300))['daily']
    m = collections.defaultdict(lambda: collections.defaultdict(list)); pr = collections.defaultdict(float); wet = collections.Counter(); yrs = set()
    for j, ts in enumerate(dl['time']):
        mo = int(ts[5:7]); yrs.add(ts[:4])
        for v in V.split(',')[:4]:
            if dl[v][j] is not None: m[mo][v].append(dl[v][j])
        x = dl['precipitation_sum'][j]
        if x is not None:
            pr[mo] += x; wet[mo] += x >= 0.04
    a = lambda mo, v: round(sum(m[mo][v]) / len(m[mo][v]), 1)
    return [[a(mo, 'temperature_2m_mean'), a(mo, 'temperature_2m_max'), a(mo, 'temperature_2m_min'), a(mo, 'apparent_temperature_max'),
             round(pr[mo] / len(yrs), 2), round(wet[mo] / len(yrs), 1)] for mo in range(1, 13)]

# ---------- air ----------
_aq = None
def aq_tables(work):
    global _aq
    if _aq: return _aq
    import pandas as pd
    os.makedirs(work, exist_ok=True)
    def load(param):
        fs = []
        for y in range(2021, 2026):
            f = os.path.join(work, f'daily_{param}_{y}.zip')
            if not os.path.exists(f): open(f, 'wb').write(get(f'https://aqs.epa.gov/aqsweb/airdata/daily_{param}_{y}.zip', 600))
            d = pd.read_csv(f, usecols=['State Code','County Code','Site Num','Latitude','Longitude','Date Local','Arithmetic Mean','1st Max Value','AQI','Sample Duration','Local Site Name'], low_memory=False)
            fs.append(d[(d['State Code'].astype(str) == '53') & (d['County Code'].isin({33, 53, 61, 35}))])
        d = pd.concat(fs); d['site'] = d['County Code'].astype(str) + '-' + d['Site Num'].astype(str); return d
    def daily(d, col):
        return d.groupby(['site', 'Date Local']).agg(v=(col, 'mean' if col == 'Arithmetic Mean' else 'max'), aqi=('AQI', 'max'), lat=('Latitude', 'first'), lon=('Longitude', 'first'), n=('Local Site Name', 'first')).reset_index()
    def monthly(d):
        d['mo'] = d['Date Local'].str[5:7].astype(int)
        g = d.groupby(['site', 'mo']).agg(v=('v', 'mean'), aqi=('aqi', 'mean'), usg=('aqi', lambda s: (s > 100).mean() * 100)).reset_index()
        s = d.groupby('site').agg(lat=('lat', 'first'), lon=('lon', 'first'), n=('n', 'first'), days=('v', 'size')); s = s[s.days >= 730]
        return g[g.site.isin(s.index)], s
    pm = load('88101'); pm = pm[pm['Sample Duration'].str.contains('24') | pm['Sample Duration'].str.contains('1 HOUR')]
    _aq = (monthly(daily(pm, 'Arithmetic Mean')), monthly(daily(load('44201'), '1st Max Value')))
    return _aq
def mi(a, b, c, d):
    return math.hypot((b - d) * 69.17 * math.cos(math.radians(47.5)), (a - c) * 69.0)
def air(lat, lon, work):
    (pmm, pms), (o3m, o3s) = aq_tables(work)
    dp = [x for x in sorted((mi(lat, lon, r.lat, r.lon), s) for s, r in pms.iterrows()) if x[0] <= 25][:3]
    do = sorted((mi(lat, lon, r.lat, r.lon), s) for s, r in o3s.iterrows())[:1]
    rows = []
    for mo in range(1, 13):
        w = v = a = u = 0
        for d, s in dp:
            r = pmm[(pmm.site == s) & (pmm.mo == mo)]
            if r.empty: continue
            wt = 1 / max(d, 0.5) ** 2; w += wt; v += wt * r.v.iloc[0]; a += wt * r.aqi.iloc[0]; u += wt * r.usg.iloc[0]
        r = o3m[(o3m.site == do[0][1]) & (o3m.mo == mo)] if do else None
        oa = None if r is None or r.empty else round(float(r.aqi.iloc[0])); pa = round(a / w) if w else None
        rows.append([max([x for x in (pa, oa) if x is not None], default=None), round(v / w, 1) if w else None, round(u / w, 1) if w else None, oa])
    return rows, [[[str(pms.loc[s].n), round(d, 1)] for d, s in dp], [str(o3s.loc[do[0][1]].n), round(do[0][0], 1)] if do else None]

# ---------- heat ----------
def heat_scenes():
    body = json.dumps({"collections": ["landsat-c2-l2"], "bbox": [-122.47, 47.245, -121.70, 47.80], "datetime": "2021-06-15/2025-09-10",
                       "query": {"eo:cloud_cover": {"lt": 3}, "platform": {"in": ["landsat-8", "landsat-9"]}, "landsat:wrs_row": {"eq": "027"}}, "limit": 100}).encode()
    d = json.loads(get('https://planetarycomputer.microsoft.com/api/stac/v1/search', data=body, headers={'content-type': 'application/json'}))
    return [f for f in d['features'] if f['properties']['datetime'][5:7] in ('06', '07', '08', '09')]
def lst_means(points):
    """points: {id:(lat,lon)} -> {id: {date: mean F}}"""
    import rasterio
    from rasterio.windows import from_bounds
    from pyproj import Transformer
    tok = json.loads(get('https://planetarycomputer.microsoft.com/api/sas/v1/token/landsat-c2-l2'))['token']
    out = collections.defaultdict(dict)
    for f in heat_scenes():
        try:
            with rasterio.open(f['assets']['lwir11']['href'] + '?' + tok) as ds:
                tr = Transformer.from_crs(4326, ds.crs, always_xy=True)
                for pid, (lat, lon) in points.items():
                    x, y = tr.transform(lon, lat); r = 402
                    a = ds.read(1, window=from_bounds(x - r, y - r, x + r, y + r, ds.transform), boundless=True, fill_value=0).astype(float)
                    n = a.shape[0]; yy, xx = np.mgrid[:n, :a.shape[1]]; m = ((yy - n / 2 + .5) ** 2 + (xx - a.shape[1] / 2 + .5) ** 2) <= (n / 2) ** 2
                    v = a[m]; v = v[v > 0]
                    if len(v) >= 0.8 * m.sum():
                        out[pid][f['properties']['datetime'][:10]] = float(((v * 0.00341802 + 149.0 - 273.15) * 9 / 5 + 32).mean())
        except Exception as e:
            print('heat scene failed', f['id'], e, file=sys.stderr)
    return out

# ---------- elevation ----------
def elevation(lat, lon, z=12):
    cx, cy = merc_px(lat, lon, z); mpp = 156543.033928 / 2 ** z * math.cos(math.radians(lat)); r = 402.336 / mpp
    vals = []; cache = {}; here = None
    for py in range(int(cy - r), int(cy + r) + 1):
        for px in range(int(cx - r), int(cx + r) + 1):
            if (px + .5 - cx) ** 2 + (py + .5 - cy) ** 2 > r * r: continue
            k = (px // 256, py // 256)
            if k not in cache:
                a = np.asarray(Image.open(io.BytesIO(get(f'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{k[0]}/{k[1]}.png'))).convert('RGB')).astype(float)
                cache[k] = a[:, :, 0] * 256 + a[:, :, 1] + a[:, :, 2] / 256 - 32768
            v = max(-30.0, cache[k][py % 256, px % 256]) * 3.28084; vals.append(v)
            if px == int(cx) and py == int(cy): here = v
    return [round(here if here is not None else vals[len(vals) // 2]), round(min(vals)), round(max(vals))]

# ---------- traffic ----------
def traffic(lat, lon):
    U = 'https://data.wsdot.wa.gov/arcgis/rest/services/Shared/TrafficData/MapServer/1/query?'
    res = {}
    for rad in (402, 1609):
        q = dict(geometry=f'{lon},{lat}', geometryType='esriGeometryPoint', inSR=4326, distance=rad, units='esriSRUnit_Meter', spatialRel='esriSpatialRelIntersects',
                 outFields='StateRouteNumber,Location,AADT,ReportingYear', returnGeometry='false', f='json')
        best = {}
        for f in json.loads(get(U + urllib.parse.urlencode(q))).get('features', []):
            a = f['attributes']; sr = a['StateRouteNumber']
            if a['AADT'] and (sr not in best or a['AADT'] > best[sr]['AADT']): best[sr] = a
        res[rad] = best
    nm = lambda k: ('I-' if k in ('005', '405', '090') else 'SR ') + k.lstrip('0')
    return {'q': [[nm(k), v['AADT'], v['ReportingYear'], v['Location']] for k, v in sorted(res[402].items(), key=lambda kv: -kv[1]['AADT'])],
            'mi': [[nm(k), v['AADT'], v['ReportingYear']] for k, v in sorted(res[1609].items(), key=lambda kv: -kv[1]['AADT'])]}

if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--html', required=True); ap.add_argument('--work', default='cond_work'); a = ap.parse_args()
    h = open(a.html, encoding='utf-8').read()
    props = json.loads(re.search(r'const PROPS=(\[.*?\]);\n', h, re.S).group(1))
    m = re.search(r'/\*COND-DATA-START\*/const COND=(.*?);/\*COND-DATA-END\*/', h, re.S)
    if not m: sys.exit('COND data block not found')
    C = json.loads(m.group(1))
    C.setdefault('arch', {})
    ids = {p['id'] for p in props}
    gone = [k for k in C['p'] if k not in ids]
    for k in gone:  # keep for future use with its location
        C['arch'][k] = C['p'].pop(k)
    todo = [p for p in props if 'lat' in p and p['id'] not in C['p']]
    loc = {p['id']: (p['lat'], p['lon']) for p in props if 'lat' in p}
    def near(lat, lon):
        """closest stored entry (current or archived) with its distance in miles"""
        best = None
        for pool in (C['p'], C['arch']):
            for k, v in pool.items():
                ll = loc.get(k) or tuple(v.get('ll') or ())
                if len(ll) != 2: continue
                d = mi(lat, lon, ll[0], ll[1])
                if best is None or d < best[0]: best = (d, v)
        return best
    for k in C['p']:
        if k in loc: C['p'][k]['ll'] = list(loc[k])
    reused = []
    if todo:
        need_heat = []
        for p in todo:
            nb = near(p['lat'], p['lon'])
            if nb and nb[0] <= 0.1 and nb[1].get('ht', {}).get('m') is not None:
                C['p'][p['id']] = dict(nb[1], ll=[p['lat'], p['lon']]); reused.append(p['id'] + ':all')
            else:
                need_heat.append(p)
        L = lst_means({p['id']: (p['lat'], p['lon']) for p in props if 'lat' in p}) if need_heat else {}
        days = [d for d in set(d for v in L.values() for d in v) if sum(d in v for v in L.values()) >= 0.9 * len(L or [1])]
        for p in need_heat:
            i = p['id']; lat, lon = p['lat'], p['lon']
            nb = near(lat, lon)
            if nb and nb[0] <= 1.0:
                cl, rows, sites = nb[1]['cl'], nb[1]['aq'], nb[1]['aqs']; reused.append(i + ':climate+air')
            else:
                cl = climate(lat, lon); rows, sites = air(lat, lon, a.work)
            mine = [L[i][d] for d in days if d in L.get(i, {})]
            diff = [L[i][d] - st.mean(v[d] for v in L.values() if d in v) for d in days if d in L.get(i, {})]
            C['p'][i] = {'nz': noise(lat, lon), 'cl': cl, 'aq': rows, 'aqs': sites,
                         'ht': {'m': round(st.mean(mine), 1) if mine else None, 'p90': None, 'd': round(st.mean(diff), 1) if diff else 0.0, 'n': len(mine)},
                         'el': elevation(lat, lon), 'tr': traffic(lat, lon), 'll': [lat, lon]}
    print(json.dumps({'added': [p['id'] for p in todo], 'archived': gone, 'reused': reused}))
    h = h[:m.start(1)] + json.dumps(C, separators=(',', ':')) + h[m.end(1):]
    open(a.html, 'w', encoding='utf-8').write(h)
