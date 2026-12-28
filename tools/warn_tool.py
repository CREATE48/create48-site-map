#!/usr/bin/env python3
"""Washington WARN closure notices for the property radar.
  list  : python3 warn_tool.py list --since YYYY-MM-DD   (King County closures received since that date, one JSON object per line)
  apply : python3 warn_tool.py apply --html PAGE.html --items items.json   (replace the map's WARN data block)
Source: Washington Employment Security Department public WARN database. Read only.
Notice letters can carry worker names and home addresses: this tool prints only the sentences that name the work site,
and keeps no copy of a letter."""
import argparse,datetime as D,html,json,os,re,shutil,subprocess,sys,tempfile,time,urllib.parse
U='https://fortress.wa.gov/esd/file/WARN/Public/SearchWARN.aspx'
F='https://fortress.wa.gov/esd/file/WARN/Public/DownloadFile.aspx?file='
KING=('algona','auburn','bellevue','black diamond','bothell','burien','carnation','covington','des moines','duvall','enumclaw','fall city','federal way','issaquah','kenmore','kent','king county','kirkland','lake forest park','maple valley','mercer island','newcastle','normandy park','north bend','pacific','preston','redmond','renton','sammamish','seatac','seattle','shoreline','snoqualmie','tukwila','vashon','woodinville','various','multiple','sites','statewide')
K=('company','location','start','workers','action','term','received')
def curl(tmp,data=None):
    c=['curl','-sS','-m','60','-L','-b',tmp+'/cj','-c',tmp+'/cj',U]
    if data:
        with open(tmp+'/post','w') as f: f.write(urllib.parse.urlencode(data))
        c+=['--data','@'+tmp+'/post']
    return subprocess.run(c,capture_output=True,text=True).stdout
def rows(h):
    out=[]
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>',h,re.S):
        td=re.findall(r'<td[^>]*>(.*?)</td>',tr,re.S)
        t=[html.unescape(re.sub(r'<[^>]+>','',x)).strip() for x in td]
        if len(t)>=8 and re.match(r'\d+/\d+/\d{4}$',t[6]):
            r=dict(zip(K,t)); m=re.search(r'file=([0-9a-fA-F-]+\.pdf)',td[7]); r['notice']=F+m.group(1) if m else ''
            out.append(r)
    return out
iso=lambda s:D.datetime.strptime(s,'%m/%d/%Y').strftime('%Y-%m-%d') if re.match(r'\d+/\d+/\d{4}$',s) else s
def site_lines(url,tmp):
    p=tmp+'/n.pdf'
    subprocess.run(['curl','-sS','-m','90','-o',p,url],capture_output=True)
    t=subprocess.run(['pdftotext','-l','2',p,'-'],capture_output=True,text=True).stdout
    if len(t.strip())<200 and shutil.which('tesseract'):
        subprocess.run(['pdftoppm','-r','200','-gray','-png','-l','2',p,tmp+'/pg'],capture_output=True)
        for f in sorted(x for x in os.listdir(tmp) if x.startswith('pg')):
            t+=subprocess.run(['tesseract',tmp+'/'+f,'-'],capture_output=True,text=True).stdout; os.remove(tmp+'/'+f)
    if os.path.exists(p): os.remove(p)
    if len(t.strip())<200: return None
    t=re.sub(r'\s+',' ',t); keep=[]
    for m in re.finditer(r'(located at|facility address|facilities? at|site at|at the following)',t,re.I):
        keep.append(t[max(0,m.start()-60):m.end()+140].strip())
    return keep[:4]
def do_list(a):
    tmp=tempfile.mkdtemp()
    try:
        h=curl(tmp); R=rows(h)
        if not R: sys.exit('WARN database unreadable')
        for p in range(2,60):
            if iso(R[-1]['received'])<a.since: break
            d={k:html.unescape(v) for k,v in re.findall(r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"',h)}
            d['__EVENTTARGET']='ucPSW$gvMain'; d['__EVENTARGUMENT']='Page$%d'%p
            time.sleep(1); h=curl(tmp,d); n=[x for x in rows(h) if x not in R]
            if not n: break
            R+=n
        hit=[r for r in R if r['action']=='Closure' and iso(r['received'])>=a.since and any(k in r['location'].lower() for k in KING)]
        for r in hit:
            for k in ('start','received'): r[k]=iso(r[k])
            if r['notice']:
                time.sleep(1); s=site_lines(r['notice'],tmp)
                r['site_text']=s if s is not None else 'notice file unreadable'
            print(json.dumps(r))
        print(json.dumps({'checked':len(R),'king_county_closures':len(hit),'newest_received':iso(R[0]['received'])}),file=sys.stderr)
    finally: shutil.rmtree(tmp,ignore_errors=True)
NEED=('id','co','site','addr','city','area','la','lo','start','recv','use','sf','specs','av','avd','src','fly')
def do_apply(a):
    d=json.load(open(a.items,encoding='utf8'))
    assert re.match(r'\d{4}-\d\d-\d\d$',d['asof'])
    for w in d['items']:
        m=[k for k in NEED if k not in w]
        if m: sys.exit('%s is missing %s'%(w.get('id'),m))
        if not(47.05<w['la']<47.85 and -122.6<w['lo']<-121.0): sys.exit(w['id']+' is not in King County')
    s=open(a.html,encoding='utf8').read(); A,B='/*WARN-DATA-START*/','/*WARN-DATA-END*/'
    if s.count(A)!=1 or s.count(B)!=1: sys.exit('closures layer missing')
    i,j=s.index(A)+len(A),s.index(B)
    v='const WARN='+json.dumps(d,ensure_ascii=False,separators=(',',':')).replace('</','<\\/')+';'
    changed=s[i:j]!=v
    if changed: open(a.html,'w',encoding='utf8').write(s[:i]+v+s[j:])
    print(json.dumps({'items':len(d['items']),'changed':changed}))
P=argparse.ArgumentParser(); S=P.add_subparsers(dest='c',required=True)
x=S.add_parser('list'); x.add_argument('--since',required=True); x.set_defaults(f=do_list)
x=S.add_parser('apply'); x.add_argument('--html',required=True); x.add_argument('--items',required=True); x.set_defaults(f=do_apply)
a=P.parse_args(); a.f(a)
