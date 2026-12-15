#!/usr/bin/env python3
import re, json, os, threading, subprocess, tempfile, shutil, time
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
ROOT=Path(__file__).resolve().parent
DATA=ROOT/'src/data/pokemon'
ROM=ROOT/'pokeemerald.gba'
FIELDS=['baseHP','baseAttack','baseDefense','baseSpAttack','baseSpDefense','baseSpeed']
START=re.compile(r'\[(SPECIES_[A-Z0-9_]+)\]\s*=\s*\{')
LOCK=threading.RLock(); state={'status':'idle','log':''}; dirty=False

def field_pattern(f):
    if f=='speciesName': return r'(\.speciesName\s*=\s*_\s*\(\s*")([^"\n]+)("\s*\))'
    if f=='types': return r'(\.types\s*=\s*MON_TYPES\s*\()([^()\n]+)(\))'
    if f=='abilities': return r'(\.abilities\s*=\s*\{)([^{}\n]+)(\})'
    return r'(\.'+f+r'\s*=\s*)(\d+)(\s*,)'

def scan():
    entries={}; duplicates=set()
    for p in DATA.rglob('*.h'):
        s=p.read_text(); starts=list(START.finditer(s))
        for i,m in enumerate(starts):
            end=starts[i+1].start() if i+1<len(starts) else len(s)
            block=s[m.end():end]; vals={}
            for f in ['speciesName','types','abilities']+FIELDS:
                matches=list(re.finditer(field_pattern(f),block))
                if len(matches)!=1: break
                vals[f]=matches[0].group(2).strip()
            else:
                key=m.group(1)
                if key in entries: duplicates.add(key)
                entries[key]=(p,m.end(),end,vals)
    return {k:v for k,v in entries.items() if k not in duplicates}

def constants(path,prefix):
    if not path.is_file(): return []
    source=re.sub(r'/\*.*?\*/|//[^\n]*','',path.read_text(),flags=re.S)
    pattern=r'^\s*(?:#define\s+)?('+prefix+r'[A-Z0-9_]+)\s*(?=[=,}]|\s+[^\n]|$)'
    return sorted(set(re.findall(pattern,source,re.M)))

def choices():
    # Species entries provide a reliable fallback for enum-based headers.
    observed_types=set(); observed_abilities=set()
    for _,_,_,v in scan().values():
        observed_types.update(re.findall(r'\bTYPE_[A-Z0-9_]+\b',v['types']))
        observed_abilities.update(re.findall(r'\bABILITY_[A-Z0-9_]+\b',v['abilities']))
    standard={'TYPE_'+t for t in 'NORMAL FIGHTING FLYING POISON GROUND ROCK BUG GHOST STEEL FIRE WATER GRASS ELECTRIC PSYCHIC ICE DRAGON DARK FAIRY'.split()}
    types=sorted((set(constants(ROOT/'include/constants/pokemon.h','TYPE_')) | observed_types) & standard)
    # Only offer abilities demonstrated in species data; avoids enum sentinels.
    abilities=sorted(observed_abilities | {'ABILITY_NONE'})
    return types,abilities

def save(d):
    global dirty
    if state['status']=='building': raise ValueError('Wait for the build to finish.')
    p,a,b,old=scan()[d['id']]; name=d['speciesName']
    if not re.fullmatch(r'[A-Za-z0-9 -]{1,10}',name): raise ValueError('Use 1–10 letters, digits, spaces or hyphens.')
    types,abilities=choices(); new={'speciesName':name}
    for f in FIELDS:
        n=int(d[f]);
        if not 1<=n<=255: raise ValueError('Stats must be 1–255.')
        new[f]=str(n)
    for f,allowed,limit in [('types',types,2),('abilities',abilities,3)]:
        v=d[f]; original=[x.strip() for x in old[f].split(',') if x.strip()]
        if v==original: continue
        if not isinstance(v,list) or not 1<=len(v)<=limit or any(x not in allowed for x in v): raise ValueError('Invalid '+f)
        if f=='abilities' and len(v)!=3: raise ValueError('Three ability slots required.')
        new[f]=', '.join(v)
    s=p.read_text(); block=s[a:b]
    for f,v in new.items():
        block,n=re.subn(field_pattern(f),lambda m:m[1]+v+m[3],block)
        if n!=1: raise ValueError('Ambiguous field '+f)
    backup=Path.home()/'.monster-studio-backups'/str(time.time_ns())/p.relative_to(ROOT)
    backup.parent.mkdir(parents=True); shutil.copy2(p,backup)
    tmp=p.with_name(p.name+'.studio-tmp'); tmp.write_text(s[:a]+block+s[b:]); os.replace(tmp,p)
    dirty=True; state['status']='edited'; return {'message':'Saved. Backup created outside repository.'}

def build():
    global dirty
    try:
        proc=subprocess.Popen(['make','-j2'],cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors='replace')
        for line in proc.stdout:
            with LOCK: state['log']=(state['log']+line)[-16000:]
        rc=proc.wait()
        with LOCK:
            state['status']='success' if rc==0 and ROM.is_file() else 'failed'
            if state['status']=='success': dirty=False
    except Exception as e:
        with LOCK: state.update(status='failed',log=str(e))

HTML='''<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>Monster Studio</title><style>
*{box-sizing:border-box}body{background:#101821;color:#e9f1f5;font:17px system-ui;margin:auto;max-width:900px;padding:22px}h1{margin-bottom:0}small{color:#9eb2c4}section{background:#1c2935;padding:20px;border-radius:16px;margin:18px 0}input,select,button,a{font:inherit;padding:12px;border-radius:9px;border:1px solid #52677a;background:#111e29;color:white;min-height:46px}input,select{width:100%}label{display:block;margin:10px 0}button,a{background:#236d58;display:inline-block;text-decoration:none;margin:5px 0}button:disabled{opacity:.4}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto;font-size:12px}#msg{white-space:pre-wrap;color:#a5e9c8} @media(max-width:500px){.grid{grid-template-columns:1fr}}</style>
<h1>Monster Studio</h1><small>v0.1.1 · Emerald Expansion source editor</small><section><label>Search species<input id="search" placeholder="Redeye or Treecko"></label><select id="species" size="5"></select><p id="count"></p></section><section id="editor" hidden><h2 id="heading"></h2><label>Species name<input id="speciesName" maxlength="10"></label><div class="grid" id="stats"></div><p id="total"></p><div class="grid"><label>Primary type<select id="t0"></select></label><label>Secondary type<select id="t1"></select></label></div><div id="abilities"></div><button id="save">Save monster</button></section><section><h2>Build & play</h2><button id="build">Build ROM</button> <a id="download" href="/rom" hidden>Download ROM</a><p id="status"></p><pre id="log"></pre></section><p id="msg"></p><script>
const $=id=>document.getElementById(id), fields=['baseHP','baseAttack','baseDefense','baseSpAttack','baseSpDefense','baseSpeed'], labels=['HP','Attack','Defense','Sp. Attack','Sp. Defense','Speed'];let data,selected;
function opt(v,t){let o=document.createElement('option');o.value=v;o.textContent=t;return o}function pretty(s){return s.replace(/^(SPECIES|TYPE|ABILITY)_/,'').replaceAll('_',' ')}
async function api(url,body){let r=await fetch(url,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});let d=await r.json();if(!r.ok)throw Error(d.error);return d}
function message(s){$('msg').textContent=s}function filter(){let q=$('search').value.toLowerCase();$('species').replaceChildren(...data.species.filter(x=>(x.id+' '+x.speciesName).toLowerCase().includes(q)).map(x=>opt(x.id,x.speciesName+' · '+pretty(x.id))));$('count').textContent=$('species').options.length+' editable entries';if(selected)$('species').value=selected}
function fill(id,values,value,empty=false){let e=$(id);e.replaceChildren(...(empty?[opt('','None')]:[]),...values.map(x=>opt(x,pretty(x))));if(value&&!values.includes(value))e.append(opt(value,pretty(value)+' (original)'));e.value=value||''}
function total(){$('total').textContent='Base stat total: '+fields.reduce((a,f)=>a+Number($(f).value),0)}
function load(){selected=$('species').value;let x=data.species.find(x=>x.id===selected);if(!x)return;$('editor').hidden=false;$('heading').textContent=pretty(x.id);$('speciesName').value=x.speciesName;fields.forEach(f=>$(f).value=x[f]);let t=x.types.split(',').map(s=>s.trim()).filter(Boolean),a=x.abilities.split(',').map(s=>s.trim()).filter(Boolean);fill('t0',data.types,t[0]);fill('t1',data.types,t[1],true);for(let i=0;i<3;i++)fill('a'+i,data.abilities,a[i]||'ABILITY_NONE');total()}
fields.forEach((f,i)=>{let l=document.createElement('label');l.textContent=labels[i];let n=document.createElement('input');n.id=f;n.type='number';n.min=1;n.max=255;n.oninput=total;l.append(n);$('stats').append(l)});['Primary ability','Secondary ability','Hidden ability'].forEach((s,i)=>{let l=document.createElement('label');l.textContent=s;let n=document.createElement('select');n.id='a'+i;l.append(n);$('abilities').append(l)});
async function refresh(){data=await api('/data');filter()}$('search').oninput=filter;$('species').onchange=load;$('save').onclick=async()=>{try{let d={id:selected,speciesName:$('speciesName').value,types:[$('t0').value,$('t1').value].filter(Boolean),abilities:[0,1,2].map(i=>$('a'+i).value)};fields.forEach(f=>d[f]=$(f).value);message((await api('/save',d)).message);await refresh();load()}catch(e){message(e.message)}};$('build').onclick=async()=>{try{await api('/build',{});await poll()}catch(e){message(e.message)}};async function poll(){try{let s=await api('/status');$('status').textContent=s.status;$('log').textContent=s.log;$('build').disabled=$('save').disabled=s.status==='building';$('download').hidden=!s.download}catch(e){message(e.message)}}refresh().catch(e=>message(e.message));poll();setInterval(poll,2000);
</script>'''
class Handler(BaseHTTPRequestHandler):
    def send(self,body,ctype='application/json',code=200):
        if not isinstance(body,bytes): body=json.dumps(body).encode()
        self.send_response(code); self.send_header('Content-Type',ctype); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        try:
            with LOCK:
                if self.path=='/': return self.send(HTML.encode(),'text/html; charset=utf-8')
                if self.path=='/data':
                    t,a=choices(); return self.send({'species':[dict(id=k,**v[3]) for k,v in scan().items()],'types':t,'abilities':a})
                if self.path=='/status': return self.send(dict(state,download=state['status']=='success' and ROM.is_file()))
                if self.path=='/rom' and state['status']=='success':
                    self.send_response(200); self.send_header('Content-Type','application/octet-stream'); self.send_header('Content-Disposition','attachment; filename="monster-studio.gba"'); self.send_header('Content-Length',str(ROM.stat().st_size)); self.end_headers();
                    with ROM.open('rb') as f: shutil.copyfileobj(f,self.wfile)
                    return
                return self.send({'error':'Not found'},code=404)
        except Exception as e: self.send({'error':str(e)},code=400)
    def do_POST(self):
        try:
            if self.headers.get('Content-Type')!='application/json': raise ValueError('JSON required')
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<16000: raise ValueError('Invalid request size')
            d=json.loads(self.rfile.read(n))
            with LOCK:
                if self.path=='/save': return self.send(save(d))
                if self.path=='/build':
                    if state['status']=='building': raise ValueError('Already building')
                    state.update(status='building',log=''); threading.Thread(target=build,daemon=True).start(); return self.send({'ok':True})
                return self.send({'error':'Not found'},code=404)
        except Exception as e: self.send({'error':str(e)},code=400)
if __name__=='__main__':
    if not DATA.is_dir(): raise SystemExit('Put studio.py in the repository root.')
    print('Monster Studio v0.1.1 running on port 8000. Keep port visibility PRIVATE.',flush=True)
    ThreadingHTTPServer(('0.0.0.0',8000),Handler).serve_forever()
