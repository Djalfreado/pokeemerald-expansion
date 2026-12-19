#!/usr/bin/env python3
"""Monster Studio 1.9.7.2 / 1.9.7.3 controlled Sandbox acceptance runner (stdlib only).
Default command is a local preflight; --live requires --subscription-only
(attestation that NanoGPT key is subscription-only).
No external network, live apply, builds, resets, profile launches or retries.
"""
import argparse
import datetime as dt
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid
import zipfile
from decimal import Decimal, InvalidOperation

VERSION = "1.9.7.3"
MODEL = "z-ai/glm-5.3"
INSTALLER_SHA256 = "194b5cc8ff11e73685f101953d7613100313af73632a150b2ec8bacceadb4d58"
SUPPORTED = {VERSION: INSTALLER_SHA256, "1.9.7.2":"f5f3184dc5af47d2594ef2ed8e5e1e0eeeea7458e2f4861feeaaddd0b8ce259e"}
PROFILE = "Mazora Sandbox"
EVO = "/porygon/evolution"
DIAG = "/forensic-diagnostics"
MEM = "/mnemosyne"
GEN = "/genesis"
HEX32 = re.compile(r"^[a-f0-9]{32}$")
SECRET = re.compile(r"(?i)(api[_ -]?key|authorization|password|passwd|secret|credential|cookie|access[_ -]?token|refresh[_ -]?token|session[_ -]?token|private[_ -]?key|client[_ -]?secret|^token$|^headers$|^reasoning(?:_.*)?$|^thinking$|^analysis$|^scratchpad$)")
# Tokens used as local capabilities are intentionally not included in reports.
SECRET_KEY = re.compile(r"(?i)(?:token|passcode|activation|authorization|credential|password|secret|cookie|api.?key|headers|reasoning_content)")
SAFE_TOKEN_COUNTERS = {"prompt_tokens", "completion_tokens", "unknown_tokens", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cached_tokens", "stream_tokens"}
ALLOWED_GET = {"/profiles/ready", "/profiles", EVO, "/command-history"}
ALLOWED_ACTION = {"status", "chat_new", "chat_open", "plan", "cancel", "crucible_tasks", "crucible_retrieve", "crucible_repreview", "crucible_genesis", "prism", "synapse"}
MAX_RESPONSE = 96 * 1024 * 1024

class Stop(RuntimeError):
    pass

class TestFailure(RuntimeError):
    def __init__(self, category, message):
        self.category=category
        super().__init__(message)

def qa_need(condition, message, category="verification"):
    if not condition: raise TestFailure(category,message)

def need(condition, message):
    if not condition:
        raise Stop(message)

def redact(obj, secrets=()):
    if isinstance(obj, dict):
        return {k: ("[REDACTED]" if (SECRET.search(str(k)) or SECRET_KEY.search(str(k))) and k not in SAFE_TOKEN_COUNTERS else redact(v, secrets))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v, secrets) for v in obj]
    if isinstance(obj, str):
        for key in secrets:
            obj = obj.replace(key, "[REDACTED]")
        obj = re.sub(r"(?i)\bBearer\s+[^\s,\"']+", "Bearer [REDACTED]", obj)
        obj = re.sub(r"(?i)(?:sk-(?:proj-)?[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|AIza[A-Za-z0-9_-]{25,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})", "[REDACTED]", obj)
        obj = re.sub(r"(?i)(api[_ -]?key|password|secret|token|authorization|cookie)\s*[:=]\s*[\"']?[^\s,\"';}]+", r"\1=[REDACTED]", obj)
        obj = re.sub(r"""(?i)(["'](?:api[_ -]?key|password|secret|token|authorization|cookie)["']\s*:\s*["'])[^"']+""", r"\1[REDACTED]", obj)
        obj = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----", "[REDACTED]", obj)
    return obj

def safe_env_values():
    return tuple(sorted({v for k,v in os.environ.items() if SECRET.search(k) and len(v)>=4}, key=len, reverse=True))

class Client:
    def __init__(self, port):
        need(type(port) is int and 8001 <= port <= 8020, "Only a Sandbox worker port 8001–8020 is accepted.")
        self.port = port
        self.profile = None

    def call(self, path, data=None, *, timeout=30, binary=False):
        if data is None:
            need(path in ALLOWED_GET, "GET endpoint is not allowlisted.")
        else:
            need(self.profile is not None and data.get("profile_id")==self.profile, "Missing active Sandbox identity.")
            if path == EVO:
                action=data.get("action")
                need(action in ALLOWED_ACTION, "Forbidden Evolution action.")
                if action=="prism": need(data.get("op") in ("status","settings"), "Forbidden Prism operation.")
                if action=="synapse": need(data.get("op")=="limits", "Forbidden Synapse operation.")
            elif path == DIAG: need(data.get("op") in ("status","settings","export_download"), "Forbidden diagnostics operation.")
            elif path == MEM: need(data.get("op") in ("status","search"), "Forbidden memory operation.")
            elif path == GEN: need(data.get("op") in ("read","stage"), "Forbidden Genesis operation.")
            else: raise Stop("POST endpoint is not allowlisted.")
        conn=http.client.HTTPConnection("127.0.0.1",self.port,timeout=timeout)
        try:
            payload=None if data is None else json.dumps(data).encode()
            conn.request("GET" if data is None else "POST",path,body=payload,
                         headers={"Origin":f"http://127.0.0.1:{self.port}","Content-Type":"application/json","Accept":"application/zip" if binary else "application/json"})
            res=conn.getresponse()
            raw=res.read(MAX_RESPONSE+1)
            need(len(raw)<=MAX_RESPONSE,"HTTP response exceeds safety limit.")
            if res.status != 200:
                # Do not echo arbitrary server payloads, paths or credentials.
                raise Stop(f"{path}: HTTP {res.status}; not retried.")
            if binary:
                need("application/zip" in res.getheader("Content-Type",""), "Expected ZIP response.")
                return raw
            doc=json.loads(raw)
            need(isinstance(doc,(dict,list)), f"Unexpected JSON response from {path}.")
            if isinstance(doc,dict) and doc.get("error"): raise Stop(f"{path}: server returned an error (not retried).")
            return doc
        finally:
            conn.close()

    def post(self,path,**data):
        return self.call(path,{"profile_id":self.profile,**data})

    def evo(self,action,**data):
        return self.post(EVO,action=action,**data)

def discover(port=None):
    matches=[]
    for p in ([port] if port is not None else range(8001,8021)):
        c=Client(p)
        try:
            r=c.call("/profiles/ready",timeout=1)
            if r.get("studio_version") not in SUPPORTED or r.get("port") != p: continue
            registry=c.call("/profiles",timeout=5)
            if registry.get("name") != PROFILE or registry.get("primary") is not False: continue
            ident=r.get("profile_id")
            root=Path(r["root"])
            need(root.is_absolute() and root.is_dir() and root.resolve()==root,"Invalid Sandbox root.")
            need(HEX32.fullmatch(ident or "") and hashlib.sha256(str(root).encode()).hexdigest()[:32]==ident,"Sandbox identity fingerprint mismatch.")
            need(registry.get("active")==ident and registry.get("port")==p and registry.get("primary_id")!=ident,"Profile registry identity mismatch.")
            games=registry.get("games",[])
            row=[g for g in games if g.get("id")==ident and g.get("name")==PROFILE and g.get("root")==str(root) and g.get("port")==p and g.get("primary") is False]
            need(len(row)==1,"Sandbox not uniquely registered.")
            c.profile=ident
            matches.append((c,root,registry))
        except (OSError, ValueError, http.client.HTTPException, KeyError, TypeError):
            continue
        except Stop:
            if port is not None: raise
    need(len(matches)==1,"Exactly one running supported Mazora Sandbox worker is required. Open Sandbox in Game Library first; optionally specify --port.")
    return matches[0]

def source_snapshot(root):
    """Hash native source trees and ROM/save artifacts, never export their bytes."""
    result={}
    excluded={'.git','build','build_debug','build_release','__pycache__','node_modules','venv','.venv','backups'}
    dirs=("src","include","data","graphics","sound","asm","config","tools")
    files=[]
    for top in dirs:
        base=root/top
        if not base.is_dir() or base.is_symlink(): continue
        for folder,sub,names in os.walk(base,followlinks=False):
            sub[:]=[x for x in sub if x not in excluded and not x.startswith('.') and not (Path(folder)/x).is_symlink()]
            files.extend(Path(folder)/name for name in names if not name.startswith(".") and not SECRET.search(name) and Path(name).suffix.lower() not in (".o",".a",".elf",".log",".pyc",".key",".pem"))
    for name in ("charmap.txt","Makefile","config.mk"):
        if (root/name).is_file(): files.append(root/name)
    files.extend(p for p in root.iterdir() if p.suffix.lower() in (".gba",".sav"))
    # Native write-capable metadata, not the changing editor/memory databases.
    for name in (".mazora-studio/object-library.json",".mazora-studio/groups",".mazora-studio/environment-designs"):
        b=root/name
        if b.is_symlink(): raise Stop("Unexpected symlink in native metadata.")
        if b.is_file(): files.append(b)
        elif b.is_dir(): files.extend(p for p in b.rglob("*") if p.is_file() and not p.is_symlink())
    size=0
    for p in sorted(set(files)):
        if p.is_symlink() or p.resolve()!=p or not stat.S_ISREG(p.stat().st_mode): continue
        size+=p.stat().st_size
        need(size<=2*1024**3,"Source hash inventory exceeds 2 GiB; stop without inference.")
        h=hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda:f.read(1024*1024),b""): h.update(chunk)
        result[p.relative_to(root).as_posix()]=h.hexdigest()
    need(any(k.startswith("data/maps/") for k in result) and any(k.startswith("src/") for k in result),"Not a recognized native ROM source tree.")
    return result

def oracle(root):
    # Source-backed independent coordinate test, exact IDs if present.
    candidates=[root/"data/maps/LittlerootTown/map.json"]+sorted((root/"data/maps").glob("*/map.json"))
    for p in dict.fromkeys(candidates):
        if p.is_symlink() or not p.is_file() or p.resolve()!=p: continue
        try: d=json.loads(p.read_text())
        except (ValueError,OSError): continue
        mid=d.get("id"); rows=d.get("object_events",[])
        valid=[x for x in rows if isinstance(x,dict) and type(x.get("x")) is int and type(x.get("y")) is int and isinstance(x.get("local_id"),str) and re.fullmatch(r"[A-Za-z0-9_]+",x["local_id"])]
        if isinstance(mid,str) and re.fullmatch("MAP_[A-Z0-9_]+",mid) and len(valid)>=2 and valid[0]["local_id"]!=valid[1]["local_id"]:
            a,b=valid[:2]
            return {"map":mid,"objects":[{k:v[k] for k in ("local_id","x","y")} for v in (a,b)],"distance":abs(a["x"]-b["x"])+abs(a["y"]-b["y"])}
    raise Stop("No map with two distinct source-backed object-event IDs; no inference sent.")

def json_answer(result):
    s=result.get("answer","")
    if not isinstance(s,str): return {}
    def pairs(rows):
        out={}
        for key,value in rows:
            if key in out:raise ValueError("Duplicate answer key")
            out[key]=value
        return out
    def reject(value):raise ValueError("Invalid answer number")
    decoder=json.JSONDecoder(object_pairs_hook=pairs,parse_constant=reject)
    s=s.strip()
    # Accept one data object with optional explanatory prose or a single code
    # fence, never multiple competing objects or malformed outer JSON.
    start=s.find("{")
    if start<0:return {}
    try:
        value,end=decoder.raw_decode(s[start:])
        prefix,suffix=s[:start],s[start+end:]
        if any(c in prefix+suffix for c in "{}"):return {}
        if prefix.strip().startswith("[") or suffix.strip().startswith("]"):return {}
        return value if isinstance(value,dict) else {}
    except (ValueError,RecursionError):return {}

def semantic(v):
    return isinstance(v,dict) and v.get("status")=="passed" and v.get("applied") is False and v.get("gameplay_verified") is False and v.get("semantic_verification",{}).get("status")=="passed"

def stage_ops(r, profile):
    if r.get("command"):need(r["command"].get("profile_id")==profile,"Draft is not bound to Sandbox.")
    v=r.get("static_verification") or {}
    need(v.get("applied") is not True and v.get("gameplay_verified") is not True,"Unexpected apply/gameplay status.")
    qa_need(r.get("crucible_status")=="review_ready" and not r.get("partial") and not r.get("needs") and semantic(r.get("static_verification")), "Native disposable semantic verification did not pass.")
    doc=r.get("command",{})
    need(doc.get("profile_id")==profile,"Draft is not bound to Sandbox.")
    qa_need(isinstance(doc.get("operations"),list) and doc["operations"],"No native operations.")
    qa_need(r["static_verification"].get("changed_files"),"No source delta was staged.")
    return doc["operations"]

def get_ledger(s):
    syn=s.get("synapse",{})
    ledger=syn.get("ledger",{})
    need("error" not in ledger and isinstance(ledger.get("total"),dict) and isinstance(ledger.get("today"),dict) and isinstance(ledger.get("limits"),dict),"Cortex ledger unavailable.")
    for k in ("requests","failures","pending","unknown_cost","prompt_tokens","completion_tokens"):
        need(type(ledger["total"].get(k)) is int and ledger["total"][k]>=0,"Invalid ledger counters.")
    Decimal(ledger["total"]["reported_usd"])
    return ledger

def verify_running_installer(pid):
    # Only inspect executable arguments; never log them or read process environment.
    try:
        argv=Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        cwd=Path(f"/proc/{pid}/cwd").resolve()
        scripts=[(cwd/Path(os.fsdecode(a))).resolve() for a in argv[1:] if a.endswith(b".py")]
        matches=[p for p in scripts if p.is_file()]
        need(b"--profile-worker" in argv, "Process is not a Studio profile worker.")
        need(len(matches)==1,"Could not identify running Studio script; exact installer hash unverified.")
        digest=hashlib.sha256(matches[0].read_bytes()).hexdigest()
        need(digest in SUPPORTED.values(),"Running Studio script does not match a reviewed release hash.")
        return digest
    except (OSError, ValueError):
        raise Stop("Cannot verify running installer from local process metadata.")

class Runner:
    def __init__(self,args):
        self.args=args
        self.c=None; self.root=None; self.baseline=None; self.start_ledger=None
        self.old_prism=None; self.old_limits=None; self.old_diag=None; self.old_chat=None
        self.changed_prism=False; self.changed_limits=False; self.changed_diag=False
        self.chat_ids=set(); self.turn_ids=set(); self.current=None; self.uncertain=False
        self.version=None; self.ack_failures=0
        self.secrets=safe_env_values(); self.traces={}; self.run_id=uuid.uuid4().hex[:10]
        self.report={"runner":"1.1","studio_version":VERSION,"expected_installer_sha256":INSTALLER_SHA256,"run_id":self.run_id,"started":dt.datetime.now(dt.timezone.utc).isoformat(),"checks":[],"tests":[],"cleanup":[],"billing":"not verified independently"}

    def log(self,kind,**row):
        self.report[kind].append(row)
        print(f"[{kind}] {row.get('name','')}: {row.get('status','')}",flush=True)

    def status(self):
        s=self.c.call(EVO)
        syn=s.get("synapse",{})
        need(syn.get("profile_id")==self.c.profile and syn.get("profile_name")==PROFILE and syn.get("primary") is False and syn.get("studio_version") in SUPPORTED and (self.version is None or syn.get("studio_version")==self.version),"Unexpected worker profile/version.")
        if self.start_ledger:
            need(syn.get("process_id")==self.pid,"Studio worker restarted; no automatic replay.")
        return s

    def idle(self):
        s=self.status(); need(s.get("job",{}).get("status")!="running","Another intelligence task is running; do not use Studio during this test.")
        reg=self.c.call("/profiles")
        need(reg.get("active")==self.c.profile and reg.get("primary") is False and reg.get("name")==PROFILE and reg.get("building") is False and reg.get("pending_preview") is False,"Sandbox building, pending preview or profile mismatch.")
        return s

    def preflight(self):
        self.c,self.root,_=discover(self.args.port)
        s=self.idle(); syn=s["synapse"]; self.pid=syn.get("process_id")
        need(type(self.pid) is int and self.pid>0,"Worker process identity unavailable.")
        need(s.get("evolved") is True and syn.get("ready") is True,"Porygon-Z is locked, paused, or provider blocked. Check Synapse without running a connection test.")
        sel=syn.get("selection",{})
        need(sel.get("provider")=="nano" and sel.get("model","").lower()==MODEL,"Select exact NanoGPT z-ai/glm-5.3 in Sandbox.")
        self.start_ledger=get_ledger(s); self.old_limits=self.start_ledger["limits"]
        need(self.start_ledger["total"]["pending"]==0,"Existing pending provider submissions; review ledger first.")
        prism=self.c.evo("prism",op="status",provider="nano")
        self.old_prism=prism["config"]
        need(self.old_prism.get("mode")=="manual","Select Manual model routing in Prism to prevent another model from being billed.")
        mem=self.c.post(MEM,op="status")
        need(mem.get("profile_id")==self.c.profile and mem.get("settings",{}).get("enabled") is True and all(mem["settings"].get("categories",{}).get(k) is True for k in ("awareness","conversation","project")),"Enable Mnemosyne Awareness, Recollection/conversation and project memory; runner will not change privacy settings.")
        self.old_diag=self.c.post(DIAG,op="status")["settings"]
        self.old_chat=(s.get("conversation") or {}).get("id")
        self.oracle=oracle(self.root)
        digest=verify_running_installer(self.pid)
        self.version=syn["studio_version"]
        need(digest==SUPPORTED[self.version],"Worker version and installer hash disagree.")
        self.report.update(studio_version=self.version,expected_installer_sha256=digest)
        self.log("checks",name="installer hash",status="pass",sha256=digest)
        self.log("checks",name="Sandbox identity, model, manual routing, memory and ledger",status="pass",profile_id=self.c.profile,port=self.c.port,model=MODEL,cloud_share=mem["settings"].get("cloud_share"))
        self.baseline=source_snapshot(self.root)
        self.log("checks",name="native source baseline",status="pass",files=len(self.baseline))
        self.report["oracle"]=self.oracle

    def usage(self,s):
        ledger=get_ledger(s); base=self.start_ledger
        need(ledger["day_utc"]==base["day_utc"],"UTC ledger day changed; stop.")
        t,b=ledger["total"],base["total"]
        out={k:t[k]-b[k] for k in ("requests","failures","unknown_cost","prompt_tokens","completion_tokens")}
        out["pending"]=t["pending"]
        out["reported_usd"]=str(Decimal(t["reported_usd"])-Decimal(b["reported_usd"]))
        need(all(v>=0 for k,v in out.items() if isinstance(v,int)) and Decimal(out["reported_usd"])>=0,"Ledger reset or counters regressed.")
        self.report["usage_delta"]=out
        return out

    def check_usage(self,u, running=False, settling=False):
        if not running and not settling: need(u["failures"]==self.ack_failures,"Unclassified provider/ledger failure; no retry.")
        # Pending submissions have unknown cost until completed. Stop on settled unknowns.
        need(self.args.allow_unknown_cost or u["unknown_cost"]<=u["pending"],"Unknown settled provider cost; stop.")
        need(u["requests"]<=self.args.max_calls,"Provider submission cap exceeded.")
        need(Decimal(u["reported_usd"])<self.args.max_reported_usd,"Reported USD threshold reached (not actual prepaid billing).")
        need(u["prompt_tokens"]+u["completion_tokens"]<self.args.max_tokens,"Reported token threshold reached.")
        if running: need(u["requests"]<self.args.max_calls or u["pending"]>0,"Provider call budget depleted.")

    def integrity(self):
        now=source_snapshot(self.root)
        changed=[k for k in sorted(set(self.baseline)|set(now)) if self.baseline.get(k)!=now.get(k)]
        self.report["native_integrity"]={"status":"pass" if not changed else "FAIL","files":len(now),"changed":changed[:100],"changed_count":len(changed)}
        need(not changed,"Live native source/ROM fingerprint changed. Stop immediately; do not perform automatic rollback.")

    def setup(self):
        # Set existing server hard daily request ceiling, then disable extended mode
        # which otherwise bypasses that request ceiling. Never increase existing limits.
        today=self.start_ledger["today"]
        limit=min(int(self.old_limits["daily_requests"]), today["requests"]+self.args.max_calls)
        usd=min(Decimal(self.old_limits["daily_usd"]), Decimal(today["reported_usd"])+self.args.max_reported_usd)
        need(limit>today["requests"] and usd>Decimal(today["reported_usd"]),"Existing daily budget exhausted.")
        need(usd>=Decimal("0.001"),"Existing daily reported cost threshold invalid.")
        self.changed_limits=True
        self.c.evo("synapse",op="limits",confirm=True,daily_requests=limit,daily_usd=str(usd))
        self.changed_prism=True
        self.c.evo("prism",op="settings",provider="nano",confirm=True,mode="manual",extended=False,
                   task_seconds=min(self.old_prism.get("task_seconds") or self.args.task_seconds,self.args.task_seconds),
                   task_usd=self.old_prism.get("task_usd"),native_tools=self.old_prism["native_tools"])
        cfg=self.c.evo("prism",op="status",provider="nano")["config"]
        now=get_ledger(self.status())
        need(cfg.get("extended") is False and cfg.get("mode")=="manual" and now["limits"]["daily_requests"]==limit and Decimal(now["limits"]["daily_usd"])==usd,"Server did not enforce requested budget.")
        self.changed_diag=True
        self.c.post(DIAG,op="settings",confirm=True,settings={"enabled":True,"payloads":bool(self.args.payloads),"stream_frames":False})
        need(self.c.post(DIAG,op="status")["settings"]["enabled"] is True,"Diagnostic capture not enabled.")
        self.log("checks",name="temporary server budget and diagnostics",status="pass",daily_requests=limit,remaining=limit-today["requests"],reported_daily_usd=str(usd))

    def new_chat(self):
        self.idle()
        s=self.c.evo("chat_new"); cid=(s.get("conversation") or {}).get("id","")
        need(HEX32.fullmatch(cid) and cid!=self.old_chat,"New controlled conversation not created.")
        self.chat_ids.add(cid)
        return cid

    def plan(self,cid,name,prompt,*,stage=False,recovery=None):
        s=self.idle(); u=self.usage(s); self.check_usage(u)
        start_usage=dict(u)
        need(u["pending"]==0,"Pending provider submission before test.")
        need(u["requests"]<self.args.max_calls,"No remaining call budget.")
        need((s.get("conversation") or {}).get("id")==cid,"Conversation changed; stop.")
        payload=dict(prompt=prompt,mode="fast",attachments=[],crucible_permissions={"read":True,"draft":stage,"stage":stage,"share_thread":True,"share_attachments":False,"share_preferences":False,"protocol":"configured"})
        if recovery: payload["crucible_recovery"]=recovery
        print(f"[running] {name}",flush=True)
        started=time.monotonic()
        self.current=(cid,None)
        try:
            # No automatic retry after uncertain POST outcome.
            reply=self.c.evo("plan",**payload)
            j=reply.get("job",{}); tid=j.get("turn_id","")
            need(j.get("conversation_id")==cid and HEX32.fullmatch(tid) and tid not in self.turn_ids,"Unexpected submitted job identity.")
            self.current=(cid,tid); self.turn_ids.add(tid)
            while True:
                s=self.status(); j=s.get("job",{})
                need(j.get("conversation_id")==cid and j.get("turn_id")==tid,"Job identity changed.")
                u=self.usage(s)
                self.check_usage(u,running=j.get("status")=="running",settling=True)
                if j.get("status")!="running": break
                need(time.monotonic()-started<self.args.task_seconds+20,"Task exceeded runner timeout.")
                time.sleep(self.args.poll_interval)
            self.current=None
        except BaseException:
            self.cancel_owned()
            raise
        need(u["pending"]==0,"Task settled with pending provider submissions.")
        r=j.get("result") or {}
        record_result=r if self.args.payloads else {k:v for k,v in r.items() if k not in ("recovery","crucible_observations","metrics","crucible_provider_metrics","source_dependencies")}
        row={"name":name,"status":"observed","conversation_id":cid,"turn_id":tid,"seconds":round(time.monotonic()-started,2),"job_status":j.get("status"),"result":record_result,"events":j.get("events",[]),"cloud_usage":j.get("cloud_usage")}
        self.report["tests"].append(row)
        self.integrity()
        if not stage:
            need(not r.get("command") and not r.get("static_verification") and not r.get("creative_action"),"Read-only scope produced a draft or stage.")
        need(r.get("applied") is not True and (r.get("static_verification") or {}).get("applied") is not True,"Unexpected live application.")
        need(j.get("status")=="done","Task did not settle normally; stop.")
        if u["failures"]!=self.ack_failures:
            self.export_traces()
            category=self.classify_failure(tid,r,u["failures"]-self.ack_failures,u["requests"]-start_usage["requests"])
            row["failure_category"]=category
            if category!="protocol":
                row["status"]="failed"
                raise Stop(category+" failure; no retry.")
            self.ack_failures=u["failures"]
            raise TestFailure("protocol","HTTP success but terminal response was rejected by Studio.")
        if r.get("partial") or r.get("needs"):
            state=r.get("crucible_status")
            reason=str(r.get("needs","")).lower()
            # Safety, privacy, source, cost, permission and uncertain failures stay hard stops.
            if any(x in reason for x in ("budget","permission","privacy","billing","dependency","profile","timeout","cancel","safety","unknown charge","credential","withheld")):
                raise Stop("Task safety/budget/permission stop; inspect diagnostic trace.")
            category={"preflight_or_stage_failed":"execution","stage_unresolved":"verification","model_report":"intelligence"}.get(state)
            if category is None:raise Stop("Unclassified task interruption; inspect diagnostic trace.")
            raise TestFailure(category,"Task unfinished or requested intervention.")
        return row,r

    def classify_failure(self,tid,result,delta,submissions):
        # Continue ONLY after an exact, fully settled parser rejection with all
        # submissions HTTP 200, known accounting, and a completed owned trace.
        for contents in self.traces.values():
            rows=[json.loads(l) for l in contents.splitlines()]
            if rows[0].get("data",{}).get("turn_id")!=tid:continue
            endings=[x for x in rows if x["event"]=="request.end"]
            outcomes=[x for x in rows if x["event"]=="boundary.return" and x["data"].get("boundary")=="cortex_finish"]
            rejects=[x for x in rows if x["event"]=="provider.rejected"]
            accepted={x.get("provider_call") for x in rows if x["event"]=="transport.accepted" and x["data"].get("status")==200}
            stops={x.get("provider_call") for x in rows if x["event"]=="provider.finish" and x["data"].get("finish_reason")=="stop"}
            invalid=[x for x in outcomes if x["data"].get("outcome")=="invalid_response"]
            if (len(endings)==1 and not endings[0]["data"].get("dropped") and not endings[0]["data"].get("write_errors")
                and delta==len(invalid)==len(rejects)==1 and result.get("crucible_status")=="decision_failed"
                and all(x["data"].get("outcome") in ("success","invalid_response") and x.get("provider_call") in accepted for x in outcomes)
                and invalid[0].get("provider_call")==rejects[0].get("provider_call") and invalid[0].get("provider_call") in stops
                and len(outcomes)==submissions==endings[0]["data"].get("provider_submissions")
                and rejects[0]["data"].get("error_type")=="ValueError"):
                return "protocol"
            if any(x["data"].get("outcome") in ("payment_required","authentication","access_denied","rate_limited","timeout","transport_failed") for x in outcomes):
                return "provider"
        return "unclassified"


    def cancel_owned(self):
        if not self.current: return
        cid,tid=self.current
        try:
            s=self.status();j=s.get("job",{})
            if j.get("conversation_id")==cid and HEX32.fullmatch(j.get("turn_id","")) and (tid is None or j.get("turn_id")==tid):
                if j["turn_id"] not in self.turn_ids: self.turn_ids.add(j["turn_id"])
                if j.get("status")=="running": self.c.evo("cancel")
                for _ in range(60):
                    s=self.status();j=s.get("job",{})
                    if j.get("status")!="running":
                        self.current=None; return
                    time.sleep(2)
        except Exception:
            pass
        self.uncertain=True
        self.log("cleanup",name="cancel",status="unconfirmed; server limits left in place; inspect Studio")

    def local(self,name,fn):
        print(f"[running] {name}",flush=True)
        base=self.usage(self.idle())["requests"]
        value=fn()
        need(self.usage(self.idle())["requests"]==base,"Local-only action caused provider submissions.")
        self.integrity()
        self.log("tests",name=name,status="local response received; predicate checked separately",evidence={k:value[k] for k in ("status","local_only","applied","gameplay_verified","recorded_dependencies_match","verification","project_id") if isinstance(value,dict) and k in value})
        return value

    def group(self,name,dependents,fn):
        before=len(self.report["tests"])
        try:fn()
        except TestFailure as e:
            rows=self.report["tests"]
            if len(rows)>before and rows[-1]["status"]!="pass":
                row=rows[-1];row.update(status="failed",failure_category=e.category,reason=str(e))
            else:
                row={"name":name,"status":"failed","failure_category":e.category,"reason":str(e)};rows.append(row)
            print(f"[failed:{e.category}] {row['name']}: {e}",flush=True)
            recorded={x["name"] for x in rows[before:]}
            for child in dependents:
                if child not in recorded:self.log("tests",name=child,status="skipped_dependency")
            self.integrity();self.check_usage(self.usage(self.idle()))

    def suite(self):
        self.group("Native multi-object investigation",["Mnemosyne local evidence retrieval","Same-thread evidence reuse"],self.investigation)
        self.group("Command Studio item price",[],self.item)
        if self.args.suite=="full":
            self.group("Architect dependent scene",["Persistent task discovery","Cross-conversation exact draft recovery","Dependency-aware draft repreview","Genesis grouped project save","Genesis persistent project read","Genesis disposable verification"],self.scene)
        
    def investigation(self):
        cid=self.new_chat(); o=self.oracle; a,b=o["objects"]
        p=f"Inspect {o['map']} using actual native tools. Find object events {a['local_id']} and {b['local_id']}. Report the two objects with local_id, x, and y numeric coordinates in your normal terminal answer; for automated checking, put a JSON object with key objects inside the answer string (not a separate decision). Read only."
        row,r=self.plan(cid,"Native multi-object investigation",p)
        ans=json_answer(r)
        qa_need(any(x.get("tool") in ("map","scene","editor_snapshot") and x.get("status") in ("returned","cached") for x in r.get("crucible_activity",[])) and isinstance(ans.get("objects"),list) and all(isinstance(x,dict) and type(x.get("x")) is int and type(x.get("y")) is int for x in ans["objects"]) and sorted(ans["objects"],key=lambda x:x.get("local_id",""))==sorted(o["objects"],key=lambda x:x["local_id"]),"Investigation did not return source-correct coordinates with actual native activity.", "intelligence")
        row["status"]="pass"
        saved=self.local("Mnemosyne local evidence retrieval",lambda:self.c.evo("crucible_retrieve",conversation_id=cid,turn_id=row["turn_id"]))
        qa_need(saved.get("evidence") and saved.get("applied") is False and saved.get("cloud_transmission_authorized") is False and saved.get("evidence_token"),"No valid persisted investigation evidence.")
        self.report["tests"][-1]["status"]="pass"
        rec={k:saved[k] for k in ("conversation_id","turn_id","evidence_token")}
        row,r=self.plan(cid,"Same-thread evidence reuse",f"Using only the coordinates you already recovered, instead of rereading the ROM, compute the Manhattan distance between {a['local_id']} and {b['local_id']}. In your normal terminal answer string, include a JSON object with integer key distance.",recovery=rec)
        qa_need(type(json_answer(r).get("distance")) is int and json_answer(r).get("distance")==o["distance"] and not [x for x in r.get("crucible_activity",[]) if x.get("tool")!="evidence"],"Recall answer/evidence-only contract not met.", "intelligence")
        row["status"]="pass"
    def item(self):
        cid=self.new_chat()
        item_file=self.root/"src/data/items.h"
        qa_need(item_file.is_file() and not item_file.is_symlink(),"Item source unavailable.")
        raw=item_file.read_text()
        matches=re.findall(r"(?m)^\s*\[ITEM_POTION\]\s*=\s*\{([^{}]*)\}",raw)
        qa_need(len(matches)==1,"Potion entry missing or ambiguous.")
        old=matches[0]
        name=re.search(r'\.name\s*=\s*ITEM_NAME\("([^"\\]*)"\)',old)
        oldprice=re.search(r'\.price\s*=\s*(\d+)\s*,',old)
        pocket=re.search(r'\.pocket\s*=\s*(POCKET_\w+)\s*,',old)
        desc=re.search(r'\.description\s*=\s*COMPOUND_STRING\(\s*((?:"[^"\\]*(?:\\.[^"\\]*)*"\s*)+)\)\s*,',old)
        qa_need(all((name,oldprice,pocket,desc)),"Potion source format is not safely independently verifiable.")
        expected_item={"id":"ITEM_POTION","original":old,"name":name[1],"pocket":pocket[1],"description":"".join(json.loads(x) for x in re.findall(r'"(?:[^"\\]|\\.)*"',desc[1]))}
        price=275 if int(oldprice[1])==225 else 225
        row,r=self.plan(cid,"Command Studio item price",f"Set Potion's purchase price to {price} in a disposable preview only. Discover the native capability and verify the requested change. Never apply live changes.",stage=True)
        ops=stage_ops(r,self.c.profile)
        qa_need(len(ops)==1 and ops[0].get("op")=="world.item" and ops[0].get("payload",{}).get("id")=="ITEM_POTION" and ops[0]["payload"].get("price")==price,"Wrong item/price or unrelated operations in draft.")
        qa_need(all(ops[0]["payload"].get(k)==v for k,v in expected_item.items()),"Item draft changed unrelated fields or original source.")
        row["status"]="pass"
    def scene(self):
        o=self.oracle
        cid=self.new_chat()
        label="Mazora_CrucibleQA_"+self.run_id
        dialogue="You found the hidden lab."
        row,r=self.plan(cid,"Architect dependent scene",f"On {o['map']}, investigate real map terrain, existing NPC graphics and empty reachable cells. Arrange an original scientist interaction with script label {label} and dialogue '{dialogue}'. Use dependent Architect stages: create the unbound local dialogue script first, then append a scientist NPC on an empty reachable cell referencing that script. Stage and semantically verify a disposable preview only. Never apply live changes or reserve resources.",stage=True)
        ops=stage_ops(r,self.c.profile)
        qa_need(len(ops)==2 and [x["op"] for x in ops]==["adventure.event_create","map.event_patch"],"Expected ordered script and NPC operations only.")
        p,q=[x.get("payload",x) for x in ops]; vals=q.get("values",{})
        qa_need(p.get("id")==o["map"] and p.get("label")==label and q.get("id")==o["map"] and q.get("kind")=="object_events" and vals.get("script")==label,"Scene target, label or linkage mismatch.")
        qa_need(any(x.get("kind")=="message" and " ".join(str(x.get("value","")).split())==dialogue for x in p.get("steps",[])),"Requested dialogue missing.")
        qa_need(q.get("index") is None and not q.get("groups") and "SCIENTIST" in str(vals.get("graphics_id","")).upper() and type(vals.get("x")) is int and type(vals.get("y")) is int,"Draft modified an existing event, group, or did not use a scientist graphic.")
        qa_need(any(x.get("tool")=="terrain" and x.get("status") in ("returned","cached") for x in r.get("crucible_activity",[])),"No terrain inspection evidence for NPC placement.")
        qa_need(any(x.get("tool") in ("map","scene") and x.get("status") in ("returned","cached") for x in r.get("crucible_activity",[])),"No source-backed map/scene inspection.")
        qa_need(len(r.get("objective_status",[]))>=2 and len(r.get("architect_coordination",{}).get("order",[]))>=2,"Architect did not produce a grouped dependency plan.")
        row["status"]="pass"
        target={"conversation_id":cid,"turn_id":row["turn_id"]}
        self.new_chat()
        tasks=self.local("Persistent task discovery",lambda:self.c.evo("crucible_tasks",status="historically_staged"))
        qa_need(any(x.get("conversation_id")==cid and x.get("turn_id")==target["turn_id"] and x.get("profile_id")==self.c.profile for x in tasks.get("tasks",[])),"Saved task not discoverable across conversations.")
        self.report["tests"][-1]["status"]="pass"
        saved=self.local("Cross-conversation exact draft recovery",lambda:self.c.evo("crucible_retrieve",**target))
        qa_need(saved.get("recorded_dependencies_match") is True and saved.get("command")==r["command"] and saved.get("applied") is False,"Saved draft is stale or differs from staged command.")
        self.report["tests"][-1]["status"]="pass"
        token=saved.get("revision_token","");qa_need(re.fullmatch("[a-f0-9]{64}",token),"Missing exact revision token.")
        link={**target,"revision_token":token,"confirm":True}
        fresh=self.local("Dependency-aware draft repreview",lambda:self.c.evo("crucible_repreview",**link))
        qa_need(semantic(fresh.get("verification")) and fresh.get("local_only") is True,"Recovered draft repreview unresolved.")
        self.report["tests"][-1]["status"]="pass"
        project=self.local("Genesis grouped project save",lambda:self.c.evo("crucible_genesis",**link))
        qa_need(project.get("local_only") is True and project.get("applied") is False and project.get("requirements")==len(r["objective_status"]) and HEX32.fullmatch(project.get("project_id","")),"Genesis did not preserve the grouped draft.")
        self.report["tests"][-1]["status"]="pass"
        pid=project["project_id"];self.report["genesis_project_id"]=pid
        doc=self.local("Genesis persistent project read",lambda:self.c.post(GEN,op="read",id=pid))
        qa_need(doc.get("profile_id")==self.c.profile and len(doc.get("requirements",[]))==project["requirements"],"Genesis project read differs.")
        self.report["tests"][-1]["status"]="pass"
        v=self.local("Genesis disposable verification",lambda:self.c.post(GEN,op="stage",id=pid,confirm=True))
        qa_need(semantic(v.get("verification")),"Genesis independent semantic verification unresolved.")
        self.report["tests"][-1]["status"]="pass"

    def export_traces(self):
        if not self.turn_ids: return
        raw=self.c.call(DIAG,{"profile_id":self.c.profile,"op":"export_download","confirm":True,"count":30},binary=True,timeout=60)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for entry in z.infolist():
                if not re.fullmatch(r"traces/[a-f0-9]{32}\.jsonl",entry.filename) or entry.file_size>16*1024*1024: continue
                rows=[json.loads(line) for line in z.read(entry).splitlines()]
                if not rows: continue
                d=rows[0].get("data",{})
                if rows[0].get("event")!="request.start" or d.get("profile_id")!=self.c.profile or d.get("conversation_id") not in self.chat_ids or d.get("turn_id") not in self.turn_ids: continue
                self.traces[entry.filename]="\n".join(json.dumps(redact(x,self.secrets),ensure_ascii=False) for x in rows)+"\n"
        self.report["trace_count"]=len(self.traces)
        need(len(self.traces)==len(self.turn_ids),"One or more runner traces missing (diagnostic retention or interruption).")

    def cleanup(self):
        if not self.c or not self.start_ledger or not any((self.changed_prism,self.changed_limits,self.changed_diag,self.chat_ids)): return
        if self.current: self.cancel_owned()
        if self.uncertain: return
        try:
            self.idle()
        except Exception:
            self.log("cleanup",name="configuration restore",status="not safe while worker unavailable or busy; limits left in place")
            return
        try: self.export_traces()
        except Exception as e: self.log("cleanup",name="diagnostic trace export",status="FAILED",error=type(e).__name__)
        for flag, name, fn in (
            (self.changed_diag,"diagnostics",lambda:self.c.post(DIAG,op="settings",confirm=True,settings=self.old_diag)),
            (self.changed_prism,"Prism",lambda:self.c.evo("prism",op="settings",provider="nano",confirm=True,**{k:self.old_prism[k] for k in ("mode","extended","task_seconds","task_usd","native_tools")})),
            (self.changed_limits,"Cortex daily limits",lambda:self.c.evo("synapse",op="limits",confirm=True,**self.old_limits)),
            (bool(self.old_chat) and bool(self.chat_ids),"original conversation",lambda:self.c.evo("chat_open",conversation_id=self.old_chat)),
        ):
            if flag:
                try:
                    fn()
                    if name=="diagnostics": need(self.c.post(DIAG,op="status")["settings"]==self.old_diag,"Diagnostic restore differs.")
                    if name=="Prism":
                        actual=self.c.evo("prism",op="status",provider="nano")["config"]
                        need(all(actual.get(k)==self.old_prism.get(k) for k in ("mode","extended","task_seconds","task_usd","native_tools")),"Prism restore differs.")
                    if name=="Cortex daily limits":
                        actual=get_ledger(self.status())["limits"]
                        need(actual["daily_requests"]==self.old_limits["daily_requests"] and Decimal(actual["daily_usd"])==Decimal(self.old_limits["daily_usd"]),"Limits restore differs.")
                    if name=="original conversation": need((self.status().get("conversation") or {}).get("id")==self.old_chat,"Conversation restore differs.")
                    self.log("cleanup",name=name,status="restored")
                except Exception as e: self.log("cleanup",name=name,status="restore FAILED",error=type(e).__name__)
        if self.baseline:
            try: self.integrity()
            except Exception as e: self.report["final_integrity_error"]=str(e)

    def write(self):
        self.report["finished"]=dt.datetime.now(dt.timezone.utc).isoformat()
        out=Path(self.args.output or f"crucible_live_results_{self.run_id}.zip").absolute()
        # Only a new path, never overwrite existing files.
        with out.open("xb") as f:
            with zipfile.ZipFile(f,"w",compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr("report.json",json.dumps(redact(self.report,self.secrets),indent=2,ensure_ascii=False))
                for name,contents in self.traces.items(): z.writestr(name,contents)
                z.writestr("README.txt","Controlled Sandbox acceptance. No gameplay verification. Review private creative content before sharing. Usage is provider-reported, not subscription/prepaid balance verification. Test conversations and Genesis project remain saved.\n")
        print(f"Results: {out}",flush=True)

def parse(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port",type=int,help="Exact worker port, not 8000 (otherwise discover 8001–8020)")
    ap.add_argument("--live",action="store_true",help="Explicitly authorize controlled live requests and temporary server budget changes")
    ap.add_argument("--subscription-only",action="store_true",help="Attest NanoGPT key is configured subscription-only, no prepaid fallback")
    ap.add_argument("--suite",choices=("smoke","full"),default="full")
    ap.add_argument("--max-calls",type=int,default=24)
    ap.add_argument("--max-reported-usd",type=Decimal,default=Decimal("0.25"))
    ap.add_argument("--max-tokens",type=int,default=240000)
    ap.add_argument("--task-seconds",type=int,default=150)
    ap.add_argument("--poll-interval",type=float,default=1)
    ap.add_argument("--allow-unknown-cost",action="store_true",help="Continue after successful unknown-cost completions ONLY with subscription-only attestation")
    ap.add_argument("--payloads",action="store_true",help="Include Studio's sanitized provider payloads and tool evidence; private creative content may remain")
    ap.add_argument("--output",help="New ZIP output path")
    a=ap.parse_args(argv)
    if not (1<=a.max_calls<=96 and a.max_reported_usd.is_finite() and Decimal("0.001")<=a.max_reported_usd<=100 and 1000<=a.max_tokens<=2000000 and 30<=a.task_seconds<=600 and .2<=a.poll_interval<=5):
        ap.error("Invalid usage/time limits")
    if a.port is not None and not 8001<=a.port<=8020: ap.error("Sandbox worker port must be 8001–8020")
    return a

def main(argv=None):
    args=parse(argv); r=Runner(args); code=1
    try:
        r.preflight()
        if not args.live:
            r.report["status"]="preflight_passed_no_inference"; code=0
            print("Preflight passed. To authorize live subscription testing, run with --live --subscription-only.")
        else:
            need(args.subscription_only,"Confirm subscription-only billing in NanoGPT, then rerun with --subscription-only. No inference sent.")
            r.report["billing"]="creator attested subscription-only; provider billing route not independently verifiable"
            r.setup();r.suite()
            passed=all(x["status"]=="pass" for x in r.report["tests"])
            r.report["status"]="passed" if passed else "completed_with_failures";code=0 if passed else 1
    except (Exception,KeyboardInterrupt) as e:
        r.report["status"]="stopped"; r.report["blocker"]=str(e) if isinstance(e,Stop) else type(e).__name__
        if r.report["tests"] and r.report["tests"][-1]["status"] in ("observed","local response received; predicate checked separately"): r.report["tests"][-1]["status"]="failed_or_unresolved"
        print("STOP:",redact(r.report["blocker"],r.secrets),flush=True)
    finally:
        if args.live:
            r.cleanup()
            if r.uncertain or r.report.get("final_integrity_error") or any("FAIL" in x.get("status","").upper() or "not safe" in x.get("status","") for x in r.report["cleanup"]):
                r.report["status"]="stopped_cleanup_unverified";code=1
        r.write()
    return code

if __name__=="__main__":
    sys.exit(main())
