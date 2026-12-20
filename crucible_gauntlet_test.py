#!/usr/bin/env python3
"""Monster Studio 1.9.9.2 — 7-Tier Crucible Gauntlet Acceptance Runner (stdlib only).

Stress-tests Porygon-Z across escalating ROM-development complexity without modifying
any live ROM source files:
  Tier 1 (cutscene_surgery):       Edit existing dialogue & inject animated cinematic sequence
  Tier 2 (protagonist_choreography): Multi-actor cutscene (LOCALID_PLAYER + NPCs) + simulation_assert
  Tier 3 (generated_exterior):     Full new map via map.generate + stamped buildings/trees + connection + vision/playtest assert
  Tier 4 (door_linked_interior):   Generated exterior + stamped building + map.link_doors to interior + NPC
  Tier 5 (living_town_slice):      Full living town (generated map + stamped buildings + door + causal VAR_TEMP_* arc + cutscene + Mnemosyne/Genesis)
  Tier 6 (midflight_revision):     Same-thread conversational revision after an intermediate Q&A turn (byte-for-byte preservation)
  Tier 7 (mgba_runtime):           Explicit creator-authorized disposable build + mGBA libretro runtime test (/command-preview only; never live apply)

Default command is local zero-inference preflight (also reports make / arm-none-eabi-gcc / mgba_libretro.so status).
Live execution requires --live --subscription-only and --tier <1..7|1,2,...> or --all.
"""
import argparse
import base64
import datetime as dt
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
import uuid
import zipfile
from decimal import Decimal

VERSION = "1.9.9.2"
MODEL = "z-ai/glm-5.3"
INSTALLER_SHA256 = "06269dbdc857b117909aaddff63a7f27d0d9ca777f66d2bf97cfbdc7d169e2b0"
SUPPORTED = {VERSION: INSTALLER_SHA256}
PROFILE = "Mazora Sandbox"
EVO = "/porygon/evolution"
DIAG = "/forensic-diagnostics"
MEM = "/mnemosyne"
GEN = "/genesis"
CMD_PREVIEW = "/command-preview"
RUNTIME_STATUS = "/porygon/runtime-status"
HC_CLEAN = "/hypercache/authorize-clean"
HEX32 = re.compile(r"^[a-f0-9]{32}$")
SECRET = re.compile(r"(?i)(api[_ -]?key|authorization|password|passwd|secret|credential|cookie|access[_ -]?token|refresh[_ -]?token|session[_ -]?token|private[_ -]?key|client[_ -]?secret|^token$|^headers$|^reasoning(?:_.*)?$|^thinking$|^analysis$|^scratchpad$)")
SECRET_KEY = re.compile(r"(?i)(?:token|passcode|activation|authorization|credential|password|secret|cookie|api.?key|headers|reasoning_content)")
SAFE_KEYS = {"prompt_tokens", "completion_tokens", "unknown_tokens", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cached_tokens", "stream_tokens", "cinematic_activation"}
ALLOWED_GET = {"/profiles/ready", "/profiles", EVO, "/command-history"}
ALLOWED_ACTION = {"status", "chat_new", "chat_open", "plan", "cancel", "crucible_tasks", "crucible_retrieve", "crucible_repreview", "crucible_genesis", "prism", "synapse"}
MAX_RESPONSE = 96 * 1024 * 1024


class Stop(RuntimeError):
    pass


class TestFailure(RuntimeError):
    def __init__(self, category, message):
        self.category = category
        super().__init__(message)


def qa_need(condition, message, category="verification"):
    if not condition:
        raise TestFailure(category, message)


def need(condition, message):
    if not condition:
        raise Stop(message)


def safe_env_values():
    return tuple(sorted({v for k, v in os.environ.items() if SECRET.search(k) and len(v) >= 4}, key=len, reverse=True))


def redact(obj, secrets=()):
    if isinstance(obj, dict):
        return {k: ("[REDACTED]" if (SECRET.search(str(k)) or SECRET_KEY.search(str(k))) and k not in SAFE_KEYS else redact(v, secrets))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v, secrets) for v in obj]
    if isinstance(obj, str):
        for key in secrets:
            obj = obj.replace(key, "[REDACTED]")
        obj = re.sub(r"(?i)\bBearer\s+[^\s,\"']+", "Bearer [REDACTED]", obj)
        obj = re.sub(r"(?i)(?:sk-(?:proj-)?[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|AIza[A-Za-z0-9_-]{25,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})", "[REDACTED]", obj)
        obj = re.sub(r"(?i)(api[_ -]?key|password|secret|token|authorization|cookie)\s*[:=]\s*[\"']?[^\s,\"';}]+", r"\1=[REDACTED]", obj)
        obj = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----", "[REDACTED]", obj)
    return obj


class Client:
    def __init__(self, port):
        need(type(port) is int and 8001 <= port <= 8020, "Only a Sandbox worker port 8001–8020 is accepted.")
        self.port = port
        self.profile = None

    def call(self, path, data=None, *, timeout=30, binary=False):
        if data is None:
            need(path in ALLOWED_GET, "GET endpoint is not allowlisted.")
        else:
            if path in (EVO, DIAG, MEM, GEN):
                need(self.profile is not None and data.get("profile_id") == self.profile, "Missing active Sandbox identity.")
            if path == EVO:
                action = data.get("action")
                need(action in ALLOWED_ACTION, "Forbidden Evolution action.")
                if action == "prism":
                    need(data.get("op") in ("status", "settings"), "Forbidden Prism operation.")
                if action == "synapse":
                    need(data.get("op") == "limits", "Forbidden Synapse operation.")
            elif path == DIAG:
                need(data.get("op") in ("status", "settings", "export_download"), "Forbidden diagnostics operation.")
            elif path == MEM:
                need(data.get("op") in ("status", "search"), "Forbidden memory operation.")
            elif path == GEN:
                need(data.get("op") in ("read", "stage"), "Forbidden Genesis operation.")
            elif path in (CMD_PREVIEW, RUNTIME_STATUS, HC_CLEAN):
                pass
            else:
                raise Stop("POST endpoint is not allowlisted.")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            payload = None if data is None else (data.encode() if isinstance(data, str) else json.dumps(data).encode())
            conn.request("GET" if data is None else "POST", path, body=payload,
                         headers={"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json", "Accept": "application/zip" if binary else "application/json"})
            res = conn.getresponse()
            raw = res.read(MAX_RESPONSE + 1)
            need(len(raw) <= MAX_RESPONSE, "HTTP response exceeds safety limit.")
            if res.status != 200:
                detail = ""
                try:
                    err_doc = json.loads(raw)
                    if isinstance(err_doc, dict) and isinstance(err_doc.get("error"), str):
                        msg = " ".join(redact(err_doc["error"], safe_env_values()).split())[:180]
                        if msg and "/" not in msg and "\\" not in msg:
                            detail = f" ({msg})"
                except (ValueError, TypeError):
                    pass
                raise Stop(f"{path}: HTTP {res.status}{detail}; not retried.")
            if binary:
                need("application/zip" in res.getheader("Content-Type", ""), "Expected ZIP response.")
                return raw
            doc = json.loads(raw)
            need(isinstance(doc, (dict, list)), f"Unexpected JSON response from {path}.")
            if isinstance(doc, dict) and doc.get("error"):
                raise Stop(f"{path}: server returned an error (not retried).")
            return doc
        finally:
            conn.close()

    def post(self, path, *, timeout=30, **data):
        return self.call(path, {"profile_id": self.profile, **data}, timeout=timeout)

    def evo(self, action, *, timeout=30, **data):
        return self.post(EVO, timeout=timeout, action=action, **data)


def discover(port=None):
    matches = []
    for p in ([port] if port is not None else range(8001, 8021)):
        c = Client(p)
        try:
            r = c.call("/profiles/ready", timeout=1)
            if r.get("studio_version") not in SUPPORTED or r.get("port") != p:
                continue
            registry = c.call("/profiles", timeout=5)
            if registry.get("name") != PROFILE or registry.get("primary") is not False:
                continue
            ident = r.get("profile_id")
            root = Path(r["root"])
            need(root.is_absolute() and root.is_dir() and root.resolve() == root, "Invalid Sandbox root.")
            need(HEX32.fullmatch(ident or "") and hashlib.sha256(str(root).encode()).hexdigest()[:32] == ident, "Sandbox identity mismatch.")
            need(registry.get("active") == ident and registry.get("port") == p and registry.get("primary_id") != ident, "Profile registry mismatch.")
            games = registry.get("games", [])
            row = [g for g in games if g.get("id") == ident and g.get("name") == PROFILE and g.get("root") == str(root) and g.get("port") == p and g.get("primary") is False]
            need(len(row) == 1, "Sandbox not uniquely registered.")
            c.profile = ident
            matches.append((c, root, registry))
        except (OSError, ValueError, http.client.HTTPException, KeyError, TypeError):
            continue
        except Stop:
            if port is not None:
                raise
    need(len(matches) == 1, f"Exactly one running Mazora Sandbox worker ({VERSION}) is required.")
    return matches[0]


def verify_running_installer(pid):
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        cwd = Path(f"/proc/{pid}/cwd").resolve()
        scripts = [(cwd / Path(os.fsdecode(a))).resolve() for a in argv[1:] if a.endswith(b".py")]
        matches = [p for p in scripts if p.is_file()]
        need(b"--profile-worker" in argv, "Process is not a Studio profile worker.")
        need(len(matches) == 1, "Could not identify running Studio script.")
        digest = hashlib.sha256(matches[0].read_bytes()).hexdigest()
        need(digest in SUPPORTED.values(), f"Running Studio script does not match {VERSION} release hash.")
        return digest
    except (OSError, ValueError):
        raise Stop("Cannot verify running installer from local process metadata.")


def source_snapshot(root):
    result = {}
    excluded = {".git", "build", "build_debug", "build_release", "__pycache__", "node_modules", "venv", ".venv", "backups"}
    dirs = ("src", "include", "data", "graphics", "sound", "asm", "config", "tools")
    files = []
    for top in dirs:
        base = root / top
        if not base.is_dir() or base.is_symlink():
            continue
        for folder, sub, names in os.walk(base, followlinks=False):
            sub[:] = [x for x in sub if x not in excluded and not x.startswith(".") and not (Path(folder) / x).is_symlink()]
            files.extend(Path(folder) / name for name in names if not name.startswith(".") and not SECRET.search(name) and Path(name).suffix.lower() not in (".o", ".a", ".elf", ".log", ".pyc", ".key", ".pem"))
    for name in ("charmap.txt", "Makefile", "config.mk"):
        if (root / name).is_file():
            files.append(root / name)
    files.extend(p for p in root.iterdir() if p.suffix.lower() in (".gba", ".sav"))
    for name in (".mazora-studio/object-library.json", ".mazora-studio/groups", ".mazora-studio/environment-designs"):
        b = root / name
        if b.is_symlink():
            raise Stop("Unexpected symlink in native metadata.")
        if b.is_file():
            files.append(b)
        elif b.is_dir():
            files.extend(p for p in b.rglob("*") if p.is_file() and not p.is_symlink())
    size = 0
    for p in sorted(set(files)):
        if p.is_symlink() or p.resolve() != p or not stat.S_ISREG(p.stat().st_mode):
            continue
        size += p.stat().st_size
        need(size <= 2 * 1024**3, "Source hash inventory exceeds 2 GiB.")
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        result[p.relative_to(root).as_posix()] = h.hexdigest()
    need(any(k.startswith("data/maps/") for k in result) and any(k.startswith("src/") for k in result), "Not a recognized ROM source tree.")
    return result


def get_ledger(s):
    ledger = s.get("synapse", {}).get("ledger", {})
    need("error" not in ledger and isinstance(ledger.get("total"), dict) and isinstance(ledger.get("today"), dict) and isinstance(ledger.get("limits"), dict), "Cortex ledger unavailable.")
    Decimal(ledger["total"]["reported_usd"])
    return ledger


def semantic_ok(v):
    return (
        isinstance(v, dict)
        and v.get("status") == "passed"
        and v.get("applied") is False
        and v.get("gameplay_verified") is False
        and v.get("semantic_verification", {}).get("status") == "passed"
    )


def verify_tier_ops(tier, result, *, profile_id, expected_ops=(), min_ops=1, map_id_prefix=None):
    """Generic source-backed structural verifier for Gauntlet tiers 1-6."""
    if result.get("command"):
        need(result["command"].get("profile_id") == profile_id, "Draft is not bound to Sandbox.")
    sv = result.get("static_verification") or {}
    need(sv.get("applied") is not True and sv.get("gameplay_verified") is not True, "Unexpected apply/gameplay claim.")
    qa_need(
        result.get("crucible_status") == "review_ready" and not result.get("partial") and not result.get("needs") and sv.get("status") == "passed",
        f"Tier {tier} disposable staging did not pass (status={result.get('crucible_status')}, needs={result.get('needs')}).",
        "verification",
    )
    sem = sv.get("semantic_verification") or {}
    # Note: packages with read-only assertions like map.vision_assert report semantic_verification.status == 'passed' or 'not_covered' with unrelated_bytes_verified=True
    qa_need(
        sem.get("status") == "passed" or (sem.get("status") == "not_covered" and sem.get("unrelated_bytes_verified") is True),
        f"Tier {tier} semantic verification unresolved: {sem}",
        "verification",
    )
    ops = result.get("command", {}).get("operations") or []
    op_names = [o.get("op") for o in ops if isinstance(o, dict)]
    qa_need(len(ops) >= min_ops, f"Tier {tier} expected >={min_ops} ops, got {len(ops)}.", "intelligence")
    for req in expected_ops:
        if isinstance(req, tuple):
            qa_need(any(r in op_names for r in req), f"Tier {tier} missing one of {req} (got {op_names}).", "intelligence")
        else:
            qa_need(req in op_names, f"Tier {tier} missing required operation {req} (got {op_names}).", "intelligence")
    if map_id_prefix:
        gen_hits = [o for o in ops if o.get("op") == "map.generate"]
        qa_need(bool(gen_hits), f"Tier {tier} missing map.generate.", "intelligence")
        gname = str(gen_hits[0].get("payload", {}).get("name", "")).strip()
        gen_id = "MAP_MAZORA_" + "_".join(gname.upper().split())
        qa_need(gen_id.startswith(map_id_prefix), f"Generated map ID {gen_id} did not match {map_id_prefix}.", "intelligence")
    return {"operation_count": len(ops), "operations": op_names, "changed_files": sv.get("changed_files", []), "semantic_status": sem.get("status")}


def find_interior_map(root):
    """Find an Emerald Hoenn indoor map with at least one warp_event for Tier 4/5 door linking."""
    layouts = {x["id"]: x for x in json.loads((root / "data/layouts/layouts.json").read_text()).get("layouts", []) if isinstance(x, dict) and "id" in x}
    preferred = [root / "data/maps/LittlerootTown_BrendansHouse_1F/map.json", root / "data/maps/LittlerootTown_MaysHouse_1F/map.json"]
    for p in dict.fromkeys(preferred + sorted((root / "data/maps").glob("*/map.json"))):
        if p.is_symlink() or not p.is_file() or p.resolve() != p:
            continue
        try:
            md = json.loads(p.read_text())
        except (ValueError, OSError):
            continue
        lay = layouts.get(md.get("layout"))
        if not lay or lay.get("layout_version") != "emerald":
            continue
        if md.get("region") == "REGION_HOENN" and md.get("map_type") == "MAP_TYPE_INDOOR" and (md.get("warp_events") or []):
            return md["id"]
    return None


class GauntletRunner:
    def __init__(self, args):
        self.args = args
        self.c = None; self.root = None; self.baseline = None; self.start_ledger = None
        self.old_prism = None; self.old_limits = None; self.old_diag = None; self.old_chat = None
        self.changed_prism = False; self.changed_limits = False; self.changed_diag = False
        self.chat_ids = set(); self.turn_ids = set(); self.current = None; self.uncertain = False
        self.secrets = safe_env_values(); self.traces = {}; self.frames = {}
        self.run_id = uuid.uuid4().hex[:8]
        self.last_staged = None  # (cid, tid, token, result)
        self.runtime_env = {}
        self.report = {
            "runner": "crucible-gauntlet-1.2",
            "studio_version": VERSION,
            "expected_installer_sha256": INSTALLER_SHA256,
            "run_id": self.run_id,
            "started": dt.datetime.now(dt.timezone.utc).isoformat(),
            "checks": [], "tiers": [], "cleanup": [],
            "billing": "not verified independently",
        }

    def log(self, kind, **row):
        self.report[kind].append(row)
        print(f"[{kind}] {row.get('name', '')}: {row.get('status', '')}", flush=True)

    def status(self):
        s = self.c.call(EVO)
        syn = s.get("synapse", {})
        need(syn.get("profile_id") == self.c.profile and syn.get("profile_name") == PROFILE and syn.get("primary") is False and syn.get("studio_version") in SUPPORTED, "Unexpected worker profile/version.")
        if self.start_ledger:
            need(syn.get("process_id") == self.pid, "Studio worker restarted.")
        return s

    def idle(self):
        s = self.status()
        need(s.get("job", {}).get("status") != "running", "Another intelligence task is running.")
        reg = self.c.call("/profiles")
        need(reg.get("active") == self.c.profile and reg.get("primary") is False and reg.get("name") == PROFILE and reg.get("building") is False and reg.get("pending_preview") is False, "Sandbox busy or profile mismatch.")
        return s

    def preflight(self):
        self.c, self.root, _ = discover(self.args.port)
        s = self.idle(); syn = s["synapse"]; self.pid = syn.get("process_id")
        need(type(self.pid) is int and self.pid > 0, "Worker process identity unavailable.")
        need(s.get("evolved") is True and syn.get("ready") is True, "Porygon-Z not ready.")
        sel = syn.get("selection", {})
        need(sel.get("provider") == "nano" and sel.get("model", "").lower() == MODEL, f"Select exact NanoGPT {MODEL} in Sandbox.")
        self.start_ledger = get_ledger(s); self.old_limits = self.start_ledger["limits"]
        need(self.start_ledger["total"]["pending"] == 0, "Existing pending provider submissions.")
        self.old_prism = self.c.evo("prism", op="status", provider="nano")["config"]
        need(self.old_prism.get("mode") == "manual", "Select Manual routing in Prism.")
        mem = self.c.post(MEM, op="status")
        need(mem.get("profile_id") == self.c.profile and mem.get("settings", {}).get("enabled") is True and all(mem["settings"].get("categories", {}).get(k) is True for k in ("awareness", "conversation", "project")), "Enable Mnemosyne Awareness, Conversation, and Project memory.")
        self.old_diag = self.c.post(DIAG, op="status")["settings"]
        self.old_chat = (s.get("conversation") or {}).get("id")
        digest = verify_running_installer(self.pid)
        self.baseline = source_snapshot(self.root)
        rt = self.c.call(RUNTIME_STATUS, {}, timeout=10)
        self.runtime_env = {
            "mgba_core_available": bool(rt.get("core_available")),
            "make_available": bool(shutil.which("make")),
            "arm_gcc_available": bool(shutil.which("arm-none-eabi-gcc")),
            "interior_map": find_interior_map(self.root),
        }
        self.report["runtime_environment"] = self.runtime_env
        self.log("checks", name="installer hash", status="pass", sha256=digest)
        self.log("checks", name="baseline & runtime tools", status="pass", files=len(self.baseline), **self.runtime_env)

    def usage(self, s):
        ledger = get_ledger(s); base = self.start_ledger
        need(ledger["day_utc"] == base["day_utc"], "UTC ledger day changed.")
        t, b = ledger["total"], base["total"]
        out = {k: t[k] - b[k] for k in ("requests", "failures", "unknown_cost", "prompt_tokens", "completion_tokens")}
        out["pending"] = t["pending"]
        out["reported_usd"] = str(Decimal(t["reported_usd"]) - Decimal(b["reported_usd"]))
        self.report["usage_delta"] = out
        return out

    def check_usage(self, u, running=False, settling=False):
        need(self.args.allow_unknown_cost or self.args.subscription_only or u["unknown_cost"] <= u["pending"], "Unknown settled provider cost.")
        need(u["requests"] <= self.args.max_calls, "Provider submission cap exceeded.")
        need(Decimal(u["reported_usd"]) < self.args.max_reported_usd, "Reported USD threshold reached.")
        need(u["prompt_tokens"] + u["completion_tokens"] < self.args.max_tokens, "Reported token threshold reached.")

    def integrity(self):
        now = source_snapshot(self.root)
        changed = [k for k in sorted(set(self.baseline) | set(now)) if self.baseline.get(k) != now.get(k)]
        self.report["native_integrity"] = {"status": "pass" if not changed else "FAIL", "files": len(now), "changed": changed[:100], "changed_count": len(changed)}
        need(not changed, "Live native source/ROM fingerprint changed! Stop immediately.")

    def setup(self):
        today = self.start_ledger["today"]
        limit = min(int(self.old_limits["daily_requests"]), today["requests"] + self.args.max_calls)
        usd = min(Decimal(self.old_limits["daily_usd"]), Decimal(today["reported_usd"]) + self.args.max_reported_usd)
        need(limit > today["requests"] and usd > Decimal(today["reported_usd"]), "Existing daily budget exhausted.")
        self.changed_limits = True
        self.c.evo("synapse", op="limits", confirm=True, daily_requests=limit, daily_usd=str(usd))
        self.changed_prism = True
        self.c.evo("prism", op="settings", provider="nano", confirm=True, mode="manual", extended=False,
                   task_seconds=min(self.old_prism.get("task_seconds") or self.args.task_seconds, self.args.task_seconds),
                   task_usd=self.old_prism.get("task_usd"), native_tools=self.old_prism["native_tools"])
        self.changed_diag = True
        self.c.post(DIAG, op="settings", confirm=True, settings={"enabled": True, "payloads": bool(self.args.payloads), "stream_frames": False})
        self.log("checks", name="temporary server budget and diagnostics", status="pass", daily_requests=limit, remaining=limit - today["requests"])

    def new_chat(self):
        self.idle()
        s = self.c.evo("chat_new"); cid = (s.get("conversation") or {}).get("id", "")
        need(HEX32.fullmatch(cid) and cid != self.old_chat, "New conversation not created.")
        self.chat_ids.add(cid)
        return cid

    def cancel_owned(self):
        if not self.current:
            return
        cid, tid = self.current
        try:
            s = self.status(); j = s.get("job", {})
            if j.get("conversation_id") == cid and HEX32.fullmatch(j.get("turn_id", "")):
                if j["turn_id"] not in self.turn_ids:
                    self.turn_ids.add(j["turn_id"])
                if j.get("status") == "running":
                    self.c.evo("cancel")
                for _ in range(60):
                    s = self.status(); j = s.get("job", {})
                    if j.get("status") != "running":
                        self.current = None; return
                    time.sleep(2)
        except Exception:
            pass
        self.uncertain = True

    def plan(self, cid, name, prompt, *, stage=True, parent=None):
        s = self.idle(); u = self.usage(s); self.check_usage(u)
        start_usage = dict(u)
        need(u["requests"] < self.args.max_calls, "No remaining call budget.")
        mode = self.args.task_mode if stage else "fast"
        payload = dict(prompt=prompt, mode=mode, attachments=[], crucible_permissions={"read": True, "draft": stage, "stage": stage, "share_thread": True, "share_attachments": False, "share_preferences": False, "protocol": "configured"})
        if parent:
            payload["crucible_parent"] = parent
        print(f"[running] {name} (mode={mode})", flush=True)
        started = time.monotonic()
        self.current = (cid, None)
        try:
            reply = self.c.evo("plan", **payload)
            j = reply.get("job", {}); tid = j.get("turn_id", "")
            need(j.get("conversation_id") == cid and HEX32.fullmatch(tid) and tid not in self.turn_ids, "Unexpected job identity.")
            self.current = (cid, tid); self.turn_ids.add(tid)
            while True:
                s = self.status(); j = s.get("job", {})
                need(j.get("conversation_id") == cid and j.get("turn_id") == tid, "Job identity changed.")
                u = self.usage(s); self.check_usage(u, running=j.get("status") == "running", settling=True)
                if j.get("status") != "running":
                    break
                need(time.monotonic() - started < self.args.task_seconds + 30, "Task exceeded runner timeout.")
                time.sleep(self.args.poll_interval)
            self.current = None
        except BaseException:
            self.cancel_owned()
            raise
        r = j.get("result") or {}
        row = {
            "name": name, "status": "observed", "conversation_id": cid, "turn_id": tid,
            "seconds": round(time.monotonic() - started, 2), "task_mode": mode,
            "usage_delta": {k: u[k] - start_usage[k] for k in ("requests", "failures", "prompt_tokens", "completion_tokens", "unknown_cost")},
        }
        if self.args.payloads:
            row["result"] = r
        self.report["tiers"].append(row)
        self.integrity()
        need(j.get("status") == "done", "Task did not settle normally.")
        state = r.get("crucible_status")
        reason = str(r.get("needs", "")).lower()
        if state == "quota_exhausted" or any(x in reason for x in ("daily cloud request", "daily spending", "quota reached", "quota exhausted")):
            row.update(status="failed", failure_category="quota_exhausted", reason=r.get("needs"))
            raise Stop("Quota exhausted; no automatic limit increase.")
        if r.get("partial") or r.get("needs"):
            cat = "task_decision_budget" if state == "budget_exhausted" else "execution"
            row.update(status="failed", failure_category=cat, reason=str(r.get("needs")))
            raise TestFailure(cat, f"{state}: {r.get('needs')}")
        return row, r

    def run_tier(self, tier):
        rid = self.run_id
        interior = self.runtime_env.get("interior_map") or "MAP_LITTLEROOT_TOWN_BRENDANS_HOUSE_1F"
        try:
            if tier == 1:
                cid = self.new_chat()
                prompt = (
                    f"Inspect MAP_LITTLEROOT_TOWN using scene() to find real existing script labels and executable sequence_anchors. "
                    f"Stage a disposable preview (never apply live) that performs Existing Cutscene Surgery on MAP_LITTLEROOT_TOWN: "
                    f"use adventure.cinematic_sequence with label set to an EXISTING label from scene().sequence_anchors, "
                    f"anchor set to its exact executable instruction from scene().sequence_anchors, and name set to Mazora_G1_{rid}_Beats, "
                    f"injecting an animated beat sequence (fade, pause, movement emote or sound, dialogue <=30 ASCII chars/line, and restore_weather/restore_music). "
                    f"(If you include camera_pan, supply actor_positions.LOCALID_PLAYER on a clear walkable cell; otherwise use fade/pause/sound/movement/dialogue.)"
                )
                row, r = self.plan(cid, "Tier 1: Existing Cutscene Surgery", prompt)
                row["verification"] = verify_tier_ops(1, r, profile_id=self.c.profile, expected_ops=("adventure.cinematic_sequence",), min_ops=1)
                row["status"] = "pass"
                self.last_staged = (cid, row["turn_id"], r)

            elif tier == 2:
                cid = self.new_chat()
                lbl = f"Mazora_G2_{rid}_Intro"
                prompt = (
                    f"Inspect MAP_LITTLEROOT_TOWN with scene() and terrain() to find real LOCALID_* actors and allowed movement actions. "
                    f"Stage a disposable preview (never apply live) with dependent Architect stages: "
                    f"1) Create a multi-actor protagonist cutscene labeled {lbl} via adventure.cutscene_create that moves LOCALID_PLAYER "
                    f"and at least one real existing LOCALID_* actor in parallel movement tracks, includes a weather or fade beat, dialogue (<=30 ASCII chars/line), and restore_weather; "
                    f"2) Verify {lbl} using adventure.simulation_assert (checking delay_frames or final state)."
                )
                row, r = self.plan(cid, "Tier 2: Protagonist Choreography", prompt)
                ops = r["command"]["operations"]
                cut = next((o for o in ops if o.get("op") in ("adventure.cutscene_create", "adventure.cinematic_create", "adventure.event_create") and o.get("payload", {}).get("label") == lbl), None)
                qa_need(cut is not None, f"Missing cutscene {lbl}.", "intelligence")
                movs = [s for s in cut["payload"].get("steps", []) if isinstance(s, dict) and s.get("kind") == "movement"]
                qa_need(bool(movs) and any(t.get("actor") == "LOCALID_PLAYER" for s in movs for t in (s.get("value") or [])), "Cutscene missing LOCALID_PLAYER movement track.", "intelligence")
                row["verification"] = verify_tier_ops(2, r, profile_id=self.c.profile, expected_ops=(("adventure.cutscene_create", "adventure.cinematic_create"),), min_ops=1)
                row["status"] = "pass"
                self.last_staged = (cid, row["turn_id"], r)

            elif tier == 3:
                cid = self.new_chat()
                mname = f"Glade {rid[:4]}"
                prompt = (
                    f"Inspect MAP_LITTLEROOT_TOWN via terrain() to obtain default_fill, valid tileset stamps (buildings/trees), and map dimensions. "
                    f"Stage a disposable preview (never apply live) that generates a complete brand-new 24x20 Emerald exterior map named '{mname}' "
                    f"from template MAP_LITTLEROOT_TOWN via map.generate: include terrain.default_fill as fill, at least two non-overlapping stamped structures "
                    f"from terrain.stamps (e.g. a house and a lab or trees), a passable spawn and goal, and verify the generated map with map.vision_assert (max_errors=0)."
                )
                row, r = self.plan(cid, "Tier 3: Full Exterior Map (Reused Structures)", prompt)
                gen = next((o for o in r["command"]["operations"] if o.get("op") == "map.generate"), None)
                qa_need(gen is not None and len(gen["payload"].get("stamps") or []) >= 2, "Generated map must stamp >=2 reused structures.", "intelligence")
                row["verification"] = verify_tier_ops(3, r, profile_id=self.c.profile, expected_ops=("map.generate", "map.vision_assert"), min_ops=2, map_id_prefix="MAP_MAZORA_GLADE_")
                row["status"] = "pass"
                self.last_staged = (cid, row["turn_id"], r)

            elif tier == 4:
                cid = self.new_chat()
                mname = f"Hamlet {rid[:4]}"
                iname = f"Cabin {rid[:4]}"
                npc_lbl = f"Mazora_G4_{rid}_Greeter"
                prompt = (
                    f"Inspect MAP_LITTLEROOT_TOWN and {interior} via terrain() and map(). Note default_fill, sample_warps, and stamp door_offsets! "
                    f"Stage a disposable preview (never apply live) with dependent Architect stages: "
                    f"Stage 1: Generate TWO brand-new maps via map.generate: "
                    f"(a) a 20x18 exterior map named '{mname}' from template MAP_LITTLEROOT_TOWN with a stamped building that has door_offsets (e.g. builtin:house-west); "
                    f"(b) a 10x8 interior map named '{iname}' from template {interior} using {interior}'s default_fill and a 1x1 rectangle placing {interior}'s sample_warps[0].word doormat tile at (5,7) with clear approach at (5,6). "
                    f"Stage 2 (depends on Stage 1): Reciprocally link the exterior stamped house door (stamp.x+dx, stamp.y+dy, approach one tile south) on MAP_MAZORA_HAMLET_{rid[:4].upper()} to the fresh interior doormat (5,7, approach 5,6) on MAP_MAZORA_CABIN_{rid[:4].upper()} via map.link_doors (sample_map MAP_LITTLEROOT_TOWN + matching sample_warp for a; sample_map {interior} + sample_warp 0 for b). "
                    f"Stage 3 (depends on Stage 2): Create an original dialogue script {npc_lbl} on MAP_MAZORA_CABIN_{rid[:4].upper()} and place an NPC referencing {npc_lbl} on an empty clear cell inside the new cabin."
                )
                row, r = self.plan(cid, "Tier 4: Door-Linked Exterior + Interior", prompt)
                row["verification"] = verify_tier_ops(4, r, profile_id=self.c.profile, expected_ops=("map.generate", "map.link_doors", "map.event_patch"), min_ops=4, map_id_prefix="MAP_MAZORA_HAMLET_")
                row["status"] = "pass"
                self.last_staged = (cid, row["turn_id"], r)

            elif tier == 5:
                cid = self.new_chat()
                mname = f"Haven {rid[:4]}"
                scout_lbl = f"Mazora_G5_{rid}_Scout"
                arch_lbl = f"Mazora_G5_{rid}_Archivist"
                cut_lbl = f"Mazora_G5_{rid}_Arrival"
                prompt = (
                    f"Build a complete Living Town Slice as a disposable preview (never apply live) using dependent Architect stages: "
                    f"Inspect MAP_LITTLEROOT_TOWN via terrain(), map(), and event_options() for default_fill, stamps, sprites, and movement types. "
                    f"Stage 1: Generate a new 22x18 Emerald town map named '{mname}' from template MAP_LITTLEROOT_TOWN via map.generate with default_fill, at least two stamped structures (buildings/trees), and passable spawn/goal. "
                    f"Stage 2 (depends on Stage 1): On the newly generated map (MAP_MAZORA_HAVEN_{rid[:4].upper()}), create THREE original interconnected scripts: "
                    f"(a) {scout_lbl} via adventure.conversation_create with a Yes/No choice that sets map-local VAR_TEMP_F=1 via choice.yes_setvar; "
                    f"(b) {arch_lbl} via adventure.state_branch_create checking VAR_TEMP_F==1; "
                    f"(c) {cut_lbl} via adventure.cutscene_create with a LOCALID_PLAYER movement step, fade, delay, and message (<=30 ASCII chars/line). "
                    f"Stage 3 (depends on Stage 2): Append TWO distinct NPCs on empty clear cells of the generated map bound to {scout_lbl} and {arch_lbl}, attach {cut_lbl} to a bg_events sign on the generated map, and run map.vision_assert (max_errors=0) on the generated map."
                )
                row, r = self.plan(cid, "Tier 5: Living Town Slice", prompt)
                row["verification"] = verify_tier_ops(5, r, profile_id=self.c.profile, expected_ops=("map.generate", "adventure.conversation_create", "adventure.state_branch_create", "adventure.cutscene_create", "map.event_patch", "map.vision_assert"), min_ops=8, map_id_prefix="MAP_MAZORA_HAVEN_")
                # Also verify Mnemosyne recovery + repreview + Genesis save/stage on this generated-map package!
                saved = self.c.evo("crucible_retrieve", conversation_id=cid, turn_id=row["turn_id"])
                qa_need(saved.get("recorded_dependencies_match") is True, "Tier 5 Mnemosyne draft recovery stale.")
                tok = saved["revision_token"]
                fresh = self.c.evo("crucible_repreview", timeout=150, conversation_id=cid, turn_id=row["turn_id"], revision_token=tok, confirm=True)
                qa_need(fresh.get("verification", {}).get("status") == "passed", "Tier 5 Mnemosyne repreview failed.")
                proj = self.c.evo("crucible_genesis", conversation_id=cid, turn_id=row["turn_id"], revision_token=tok, confirm=True)
                ver = self.c.post(GEN, timeout=150, op="stage", id=proj["project_id"], confirm=True)
                qa_need(ver.get("verification", {}).get("status") == "passed", "Tier 5 Genesis disposable stage failed.")
                row["genesis_project_id"] = proj["project_id"]
                row["status"] = "pass"
                self.last_staged = (cid, row["turn_id"], r)

            elif tier == 6:
                qa_need(self.last_staged is not None, "Tier 6 requires a prior staged package (run with --tier 5,6 or --tier 2,6 or --all).", "unsupported")
                cid, prev_tid, prev_r = self.last_staged
                self.c.evo("chat_open", conversation_id=cid)
                # Insert an intermediate conversational Q&A turn to test 1.9.8.10 multi-turn revision continuity!
                qa_row, _ = self.plan(cid, "Tier 6a: Intermediate Conversational Q&A", "Quick question: how many stages are in the active ROM profile? Answer concisely without drafting.", stage=False)
                qa_row["status"] = "pass"
                saved = self.c.evo("crucible_retrieve", conversation_id=cid, turn_id=prev_tid)
                tok = saved["revision_token"]
                parent_ref = {"conversation_id": cid, "turn_id": prev_tid, "revision_token": tok, "share_revision": True}
                orig_ops = prev_r["command"]["operations"]
                target_op = next((o for o in orig_ops if o.get("op") in ("adventure.cutscene_create", "adventure.cinematic_create", "adventure.conversation_create")), None)
                qa_need(target_op is not None, "Prior staged package has no revisable script op.", "unsupported")
                tgt_lbl = target_op["payload"]["label"]
                rev_prompt = (
                    f"Revise the staged package: preserve every other operation (maps, doors, NPCs, other scripts) untouched, "
                    f"and update only {tgt_lbl} so it includes a 45-frame delay step. Stage disposable preview only."
                )
                row, rev_r = self.plan(cid, "Tier 6b: Mid-Flight Revision Under Pressure", rev_prompt, stage=True, parent=parent_ref)
                rev_ops = rev_r.get("command", {}).get("operations") or []
                qa_need(len(rev_ops) == len(orig_ops), f"Revision changed op count ({len(orig_ops)} -> {len(rev_ops)}).")
                mod_op = next((o for o in rev_ops if o.get("payload", {}).get("label") == tgt_lbl), None)
                qa_need(mod_op is not None and any(isinstance(s, dict) and s.get("kind") == "delay" and s.get("value") == 45 for s in mod_op["payload"].get("steps", [])), "Revised script missing 45-frame delay.", "intelligence")
                preserved = all(a == b for a, b in zip(orig_ops, rev_ops) if a.get("payload", {}).get("label") != tgt_lbl)
                qa_need(preserved, "Revision unexpectedly mutated unrelated operations!", "verification")
                row["verification"] = {"preserved_unrelated_ops": True, "operation_count": len(rev_ops), "delay_45": True}
                row["status"] = "pass"

            elif tier == 7:
                # Explicit creator-authorized disposable build + mGBA libretro runtime test (/command-preview ONLY — never live apply!)
                print("[running] Tier 7: Disposable Build + mGBA Runtime Verification", flush=True)
                if self.args.allow_clean_build:
                    self.c.call(HC_CLEAN, '{"confirm":true} ', timeout=15)
                    print("[tiers] Tier 7: authorized one clean Hypercache rebuild (--allow-clean-build)", flush=True)
                started = time.monotonic()
                base_ops = list(self.last_staged[2]["command"]["operations"]) if self.last_staged else [
                    {"op": "world.settings", "payload": {"id": "MAP_LITTLEROOT_TOWN", "original": {}, "values": {"allow_running": True}}}
                ]
                if not self.last_staged:
                    # Use a clean zero-delta build+boot check if run standalone
                    base_ops = []
                core_ok = bool(self.runtime_env.get("mgba_core_available"))
                rt_payload = (
                    {"steps": [
                        {"frames": 180, "buttons": [], "capture": True},
                        {"frames": 30, "buttons": ["START"], "capture": False},
                        {"frames": 60, "buttons": ["A"], "capture": True},
                    ]}
                    if core_ok else {"build_only": True}
                )
                doc = {
                    "format": "mazora-command", "version": 1, "profile_id": self.c.profile,
                    "title": f"Gauntlet Tier 7 Disposable Runtime ({'mGBA' if core_ok else 'build_only'})",
                    "operations": base_ops + [{"op": "playtest.runtime", "payload": rt_payload}],
                }
                prev = self.c.call(CMD_PREVIEW, {"text": json.dumps(doc), "attachments": [], "advanced": False}, timeout=180)
                qa_need(prev.get("runtime_test") is True, "Disposable runtime test was not queued by /command-preview.")
                tok = prev["token"]
                final_job = None
                last_log = 0.0
                while time.monotonic() - started < 1500:
                    st = self.c.call(RUNTIME_STATUS, {}, timeout=15)
                    job = st.get("test") or {}
                    elapsed = time.monotonic() - started
                    if elapsed - last_log >= 15.0:
                        last_log = elapsed
                        print(f"[tier 7] {elapsed:5.0f}s — status={job.get('status')} phase={job.get('phase')}", flush=True)
                    if job.get("token") == tok and job.get("status") != "running":
                        final_job = job
                        break
                    time.sleep(3)
                qa_need(final_job is not None, "Disposable runtime test timed out.")
                # Save captured PNG frames if mGBA ran
                rt_info = final_job.get("runtime") or {}
                for idx, cap in enumerate(rt_info.get("captures") or []):
                    if isinstance(cap, dict) and isinstance(cap.get("png"), str):
                        self.frames[f"frames/tier7_capture_{idx}.png"] = base64.b64decode(cap["png"])
                if isinstance((rt_info.get("final") or {}).get("png"), str):
                    self.frames["frames/tier7_final.png"] = base64.b64decode(rt_info["final"]["png"])
                self.integrity()
                qa_need(final_job.get("status") == "passed", f"Disposable runtime test failed: {final_job.get('error') or final_job.get('phase')}", "verification")
                self.report["tiers"].append({
                    "name": "Tier 7: Disposable Build + mGBA Playtest",
                    "status": "pass",
                    "seconds": round(time.monotonic() - started, 2),
                    "mode": "mgba_emulation" if core_ok else "disposable_build_only",
                    "captured_frames": len(self.frames),
                    "rom": final_job.get("rom"),
                    "live_applied": False,
                })
                print(f"[tiers] Tier 7: pass (mode={'mgba_emulation' if core_ok else 'disposable_build_only'}, frames={len(self.frames)})", flush=True)
        except TestFailure as e:
            if self.report["tiers"] and self.report["tiers"][-1].get("status") == "observed":
                self.report["tiers"][-1].update(status="failed", failure_category=e.category, reason=str(e))
            elif not (self.report["tiers"] and self.report["tiers"][-1].get("status") == "failed" and self.report["tiers"][-1].get("name", "").startswith(f"Tier {tier}")):
                self.report["tiers"].append({"name": f"Tier {tier}", "status": "failed", "failure_category": e.category, "reason": str(e)})
            print(f"[failed:{e.category}] Tier {tier}: {e}", flush=True)

    def export_traces(self):
        if not self.turn_ids:
            return
        raw = self.c.call(DIAG, {"profile_id": self.c.profile, "op": "export_download", "confirm": True, "count": 30}, binary=True, timeout=60)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            for entry in z.infolist():
                if not re.fullmatch(r"traces/[a-f0-9]{32}\.jsonl", entry.filename) or entry.file_size > 16 * 1024 * 1024:
                    continue
                rows = [json.loads(line) for line in z.read(entry).splitlines()]
                if not rows:
                    continue
                d = rows[0].get("data", {})
                if rows[0].get("event") != "request.start" or d.get("profile_id") != self.c.profile or d.get("conversation_id") not in self.chat_ids or d.get("turn_id") not in self.turn_ids:
                    continue
                self.traces[entry.filename] = "\n".join(json.dumps(redact(x, self.secrets), ensure_ascii=False) for x in rows) + "\n"
        self.report["trace_count"] = len(self.traces)

    def cleanup(self):
        if not self.c or not self.start_ledger or not any((self.changed_prism, self.changed_limits, self.changed_diag, self.chat_ids)):
            return
        if self.current:
            self.cancel_owned()
        if self.uncertain:
            return
        try:
            s = self.status()
            need(s.get("job", {}).get("status") != "running", "Job still running")
        except Exception:
            self.log("cleanup", name="configuration restore", status="not safe while worker busy")
            return
        try:
            self.export_traces()
        except Exception as e:
            self.log("cleanup", name="diagnostic trace export", status="FAILED", error=type(e).__name__)
        for flag, name, fn in (
            (self.changed_diag, "diagnostics", lambda: self.c.post(DIAG, op="settings", confirm=True, settings=self.old_diag)),
            (self.changed_prism, "Prism", lambda: self.c.evo("prism", op="settings", provider="nano", confirm=True, **{k: self.old_prism[k] for k in ("mode", "extended", "task_seconds", "task_usd", "native_tools")})),
            (self.changed_limits, "Cortex daily limits", lambda: self.c.evo("synapse", op="limits", confirm=True, **self.old_limits)),
            (bool(self.old_chat) and bool(self.chat_ids), "original conversation", lambda: self.c.evo("chat_open", conversation_id=self.old_chat)),
        ):
            if flag:
                try:
                    fn()
                    self.log("cleanup", name=name, status="restored")
                except Exception as e:
                    self.log("cleanup", name=name, status="restore FAILED", error=type(e).__name__)
        if self.baseline:
            try:
                self.integrity()
            except Exception as e:
                self.report["final_integrity_error"] = str(e)

    def write(self):
        self.report["finished"] = dt.datetime.now(dt.timezone.utc).isoformat()
        out = Path(self.args.output or f"crucible_gauntlet_{self.run_id}.zip").absolute()
        with out.open("xb") as f:
            with zipfile.ZipFile(f, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr("report.json", json.dumps(redact(self.report, self.secrets), indent=2, ensure_ascii=False))
                for name, contents in self.traces.items():
                    z.writestr(name, contents)
                for name, raw in self.frames.items():
                    z.writestr(name, raw)
                z.writestr("README.txt", "Monster Studio 1.9.9.2 — 7-Tier Crucible Gauntlet Results. Disposable staging/emulation only; zero live ROM modifications.\n")
        print(f"Results: {out}", flush=True)


def parse(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, help="Exact Sandbox worker port 8001–8020")
    ap.add_argument("--live", action="store_true", help="Authorize controlled live inference / disposable runtime tests")
    ap.add_argument("--subscription-only", action="store_true", help="Attest NanoGPT key is subscription-only")
    ap.add_argument("--tier", default="1", help="Comma-separated tier numbers 1..7 (e.g. 1,2,3 or 5,6,7)")
    ap.add_argument("--all", action="store_true", help="Run all 7 Gauntlet tiers in order")
    ap.add_argument("--task-mode", choices=("balanced", "deep"), default="deep")
    ap.add_argument("--max-calls", type=int, default=48)
    ap.add_argument("--max-reported-usd", type=Decimal, default=Decimal("0.50"))
    ap.add_argument("--max-tokens", type=int, default=600000)
    ap.add_argument("--task-seconds", type=int, default=300)
    ap.add_argument("--poll-interval", type=float, default=1.0)
    ap.add_argument("--allow-unknown-cost", action="store_true")
    ap.add_argument("--allow-clean-build", action="store_true", help="Explicitly authorize one clean Hypercache rebuild for Tier 7 if existing workspace cannot be reused")
    ap.add_argument("--payloads", action="store_true")
    ap.add_argument("--output", help="New ZIP output path")
    a = ap.parse_args(argv)
    tiers = list(range(1, 8)) if a.all else [int(x.strip()) for x in a.tier.split(",") if x.strip()]
    if not tiers or any(t not in range(1, 8) for t in tiers):
        ap.error("Tiers must be integers 1..7")
    a.tiers = tiers
    if a.port is not None and not 8001 <= a.port <= 8020:
        ap.error("Sandbox worker port must be 8001–8020")
    return a


def main(argv=None):
    args = parse(argv); r = GauntletRunner(args); code = 1
    try:
        r.preflight()
        if not args.live:
            r.report["status"] = "preflight_passed_no_inference"; code = 0
            print("Preflight passed. Runtime environment:", json.dumps(r.runtime_env))
            print("Run with --live --subscription-only --tier 1,2,3 (or --all).")
        else:
            need(args.subscription_only, "Confirm subscription-only billing in NanoGPT, then rerun with --subscription-only.")
            r.report["billing"] = "creator attested subscription-only"
            r.setup()
            for t in args.tiers:
                r.run_tier(t)
            passed = bool(r.report["tiers"]) and all(x.get("status") == "pass" for x in r.report["tiers"])
            r.report["status"] = "passed" if passed else "completed_with_failures"; code = 0 if passed else 1
    except (Exception, KeyboardInterrupt) as e:
        r.report["status"] = "stopped"; r.report["blocker"] = str(e) if isinstance(e, Stop) else type(e).__name__
        print("STOP:", redact(r.report["blocker"], r.secrets), flush=True)
    finally:
        if args.live:
            r.cleanup()
        r.write()
    return code


if __name__ == "__main__":
    sys.exit(main())
