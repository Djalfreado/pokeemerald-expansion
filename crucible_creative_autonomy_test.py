#!/usr/bin/env python3
"""Monster Studio 1.9.9.0 Creative Autonomy Acceptance Runner (stdlib only).

Evaluates whether Porygon-Z can independently construct a substantial,
interconnected multi-part ROM section using existing Studio capabilities
(Command Studio, Architect, Genesis, Mnemosyne, and Superpowers) without
modifying any live ROM source files.

Default mode performs local preflight only (zero inference).
Live execution requires --live --subscription-only.
No external network, live apply, builds, resets, profile launches, or retries.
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
from decimal import Decimal

VERSION = "1.9.9.0"
MODEL = "z-ai/glm-5.3"
INSTALLER_SHA256 = "ece6c11ecebb0b970c9286e1e3cdf784ea37597b1b352fb4e41e174df2e47358"
SUPPORTED = {VERSION: INSTALLER_SHA256}
PROFILE = "Mazora Sandbox"
EVO = "/porygon/evolution"
DIAG = "/forensic-diagnostics"
MEM = "/mnemosyne"
GEN = "/genesis"
HEX32 = re.compile(r"^[a-f0-9]{32}$")
SECRET = re.compile(r"(?i)(api[_ -]?key|authorization|password|passwd|secret|credential|cookie|access[_ -]?token|refresh[_ -]?token|session[_ -]?token|private[_ -]?key|client[_ -]?secret|^token$|^headers$|^reasoning(?:_.*)?$|^thinking$|^analysis$|^scratchpad$)")
SECRET_KEY = re.compile(r"(?i)(?:token|passcode|activation|authorization|credential|password|secret|cookie|api.?key|headers|reasoning_content)")
SAFE_TOKEN_COUNTERS = {"prompt_tokens", "completion_tokens", "unknown_tokens", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cached_tokens", "stream_tokens", "cinematic_activation"}
ALLOWED_GET = {"/profiles/ready", "/profiles", EVO, "/command-history"}
ALLOWED_ACTION = {"status", "chat_new", "chat_open", "plan", "cancel", "crucible_tasks", "crucible_retrieve", "crucible_repreview", "crucible_genesis", "prism", "synapse"}
MAX_RESPONSE = 96 * 1024 * 1024

ENV_OPS = {"world.settings", "map.paint", "map.stamp", "map.structure", "environment.place"}
BRANCH_OPS = {"adventure.conversation_create", "adventure.event_create"}
COND_OPS = {"adventure.state_branch_create", "adventure.quest_create"}
CINEMA_OPS = {"adventure.cinematic_create", "adventure.cinematic_sequence"}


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


class Client:
    def __init__(self, port):
        need(type(port) is int and 8001 <= port <= 8020, "Only a Sandbox worker port 8001–8020 is accepted.")
        self.port = port
        self.profile = None

    def call(self, path, data=None, *, timeout=30, binary=False):
        if data is None:
            need(path in ALLOWED_GET, "GET endpoint is not allowlisted.")
        else:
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
            else:
                raise Stop("POST endpoint is not allowlisted.")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            payload = None if data is None else json.dumps(data).encode()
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
            need(HEX32.fullmatch(ident or "") and hashlib.sha256(str(root).encode()).hexdigest()[:32] == ident, "Sandbox identity fingerprint mismatch.")
            need(registry.get("active") == ident and registry.get("port") == p and registry.get("primary_id") != ident, "Profile registry identity mismatch.")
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
    need(len(matches) == 1, "Exactly one running supported Mazora Sandbox worker (1.9.9.0) is required.")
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
        need(digest in SUPPORTED.values(), "Running Studio script does not match 1.9.9.0 release hash.")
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
    need(any(k.startswith("data/maps/") for k in result) and any(k.startswith("src/") for k in result), "Not a recognized native ROM source tree.")
    return result


def get_ledger(s):
    ledger = s.get("synapse", {}).get("ledger", {})
    need("error" not in ledger and isinstance(ledger.get("total"), dict) and isinstance(ledger.get("today"), dict) and isinstance(ledger.get("limits"), dict), "Cortex ledger unavailable.")
    for k in ("requests", "failures", "pending", "unknown_cost", "prompt_tokens", "completion_tokens"):
        need(type(ledger["total"].get(k)) is int and ledger["total"][k] >= 0, "Invalid ledger counters.")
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


def select_target_map(root):
    """Independently select an editable map with a verifiable layout and local script."""
    candidates = [root / "data/maps/LittlerootTown/map.json"] + sorted((root / "data/maps").glob("*/map.json"))
    layouts_path = root / "data/layouts/layouts.json"
    need(layouts_path.is_file() and not layouts_path.is_symlink(), "layouts.json unavailable.")
    layouts = {x["id"]: x for x in json.loads(layouts_path.read_text()).get("layouts", []) if isinstance(x, dict) and "id" in x}
    for p in dict.fromkeys(candidates):
        if p.is_symlink() or not p.is_file() or p.resolve() != p:
            continue
        try:
            md = json.loads(p.read_text())
        except (ValueError, OSError):
            continue
        mid = md.get("id")
        lid = md.get("layout")
        sf = p.with_name("scripts.inc")
        if not (isinstance(mid, str) and re.fullmatch(r"MAP_[A-Z0-9_]+", mid) and lid in layouts and sf.is_file()):
            continue
        lay = layouts[lid]
        w, h = lay.get("width"), lay.get("height")
        bp = root / lay.get("blockdata_filepath", "")
        if type(w) is int and type(h) is int and bp.is_file() and bp.stat().st_size == 2 * w * h:
            return {"map_id": mid, "map_doc": md, "layout": lay, "blockdata_path": bp, "root": root}
    raise Stop("No qualifying editable map with verifiable layout found.")


def verify_creative_package(result, *, profile_id, target, labels):
    """Independent source-backed verification of all Creative Autonomy acceptance criteria."""
    if result.get("command"):
        need(result["command"].get("profile_id") == profile_id, "Draft is not bound to Sandbox.")
    sv = result.get("static_verification") or {}
    need(sv.get("applied") is not True and sv.get("gameplay_verified") is not True, "Unexpected live apply/gameplay claim.")
    qa_need(
        result.get("crucible_status") == "review_ready" and not result.get("partial") and not result.get("needs") and semantic_ok(sv),
        f"Disposable semantic verification did not pass (status={result.get('crucible_status')}, needs={result.get('needs')}).",
        "verification",
    )
    ops = result.get("command", {}).get("operations") or []
    qa_need(len(ops) >= 5, f"Expected substantial creative package (>=5 operations), got {len(ops)}.", "intelligence")
    qa_need(bool(sv.get("changed_files")), "No source delta was staged.", "verification")

    # 1. Autonomous discovery evidence
    acts = result.get("crucible_activity", [])
    returned_tools = {x.get("tool") for x in acts if x.get("status") in ("returned", "cached")}
    qa_need("terrain" in returned_tools, "Missing host-recorded terrain inspection.", "intelligence")
    qa_need(bool(returned_tools & {"map", "scene", "editor_snapshot"}), "Missing host-recorded map/scene inspection.", "intelligence")
    qa_need(bool(returned_tools & {"event_options", "story_state", "quest", "operations"}), "Missing host-recorded asset/state/capability discovery.", "intelligence")

    # 2. Environmental modification
    op_names = [o.get("op") for o in ops if isinstance(o, dict)]
    env_hits = [o for o in ops if o.get("op") in ENV_OPS]
    qa_need(len(env_hits) >= 1, f"Missing environmental/atmosphere modification op ({sorted(ENV_OPS)}).", "intelligence")

    # 3. Interconnected scripts: branching dialogue, conditional state branch, cinematic sequence
    scout_lbl, archivist_lbl, signal_lbl = labels["scout"], labels["archivist"], labels["signal"]
    script_indices = {}
    has_branch = False
    has_cond = False
    has_cinema = False
    for idx, o in enumerate(ops):
        op = o.get("op")
        p = o.get("payload", o)
        lbl = p.get("label")
        if isinstance(lbl, str):
            script_indices[lbl] = idx
        if op in BRANCH_OPS and lbl == scout_lbl:
            steps = p.get("steps", [])
            if any(isinstance(s, dict) and s.get("kind") == "choice" for s in steps):
                has_branch = True
        if op in COND_OPS and lbl == archivist_lbl:
            has_cond = True
        if op in CINEMA_OPS and lbl == signal_lbl:
            has_cinema = True

    qa_need(has_branch, f"Missing branching conversation script {scout_lbl} with choice step.", "intelligence")
    qa_need(has_cond, f"Missing conditional progression script {archivist_lbl} (state_branch_create/quest_create).", "intelligence")
    qa_need(has_cinema, f"Missing cinematic sequence script {signal_lbl} (cinematic_create/cinematic_sequence).", "intelligence")

    # 4. Multiple NPCs on distinct, empty, collision-free cells referencing the created scripts
    md = target["map_doc"]
    lay = target["layout"]
    w, h = lay["width"], lay["height"]
    raw_cells = target["blockdata_path"].read_bytes()
    occupied = {(e.get("x"), e.get("y")) for k in ("object_events", "warp_events", "coord_events", "bg_events") for e in (md.get(k) or [])}

    npc_placements = []
    bound_scripts = set()
    for idx, o in enumerate(ops):
        if o.get("op") != "map.event_patch":
            continue
        p = o.get("payload", o)
        if p.get("id") != target["map_id"] or p.get("kind") != "object_events" or p.get("index") is not None:
            continue
        vals = p.get("values") or {}
        x, y = vals.get("x"), vals.get("y")
        sc = vals.get("script")
        gfx = vals.get("graphics_id", "")
        qa_need(type(x) is int and type(y) is int and 0 <= x < w and 0 <= y < h, f"NPC coordinates ({x},{y}) outside map.", "verification")
        word = int.from_bytes(raw_cells[2 * (y * w + x):2 * (y * w + x) + 2], "little")
        qa_need((word >> 10) & 3 == 0, f"NPC cell ({x},{y}) has nonzero source collision.", "verification")
        qa_need((x, y) not in occupied, f"NPC cell ({x},{y}) overlaps existing map event.", "verification")
        qa_need(isinstance(gfx, str) and gfx.startswith("OBJ_EVENT_GFX_"), f"Invalid NPC sprite {gfx}.", "verification")
        if sc in (scout_lbl, archivist_lbl):
            qa_need(sc in script_indices and script_indices[sc] < idx, f"Dependency order violation: {sc} not created before NPC patch.", "verification")
            bound_scripts.add(sc)
        npc_placements.append({"x": x, "y": y, "script": sc, "graphics_id": gfx})

    qa_need(len(npc_placements) >= 2, f"Expected >=2 appended NPCs, found {len(npc_placements)}.", "intelligence")
    qa_need(len({(n["x"], n["y"]) for n in npc_placements}) == len(npc_placements), "Appended NPCs share the same coordinates.", "verification")
    qa_need(bound_scripts >= {scout_lbl, archivist_lbl}, f"Both {scout_lbl} and {archivist_lbl} must be bound to appended NPCs (bound={sorted(bound_scripts)}).", "intelligence")

    # 4b. Static BFS reachability on collision grid from walkable warp/event approaches
    def walkable(cx, cy):
        if not (0 <= cx < w and 0 <= cy < h):
            return False
        cw = int.from_bytes(raw_cells[2 * (cy * w + cx):2 * (cy * w + cx) + 2], "little")
        return ((cw >> 10) & 3) == 0

    seeds = []
    for k in ("warp_events", "object_events", "coord_events"):
        for ev in (md.get(k) or []):
            ex, ey = ev.get("x"), ev.get("y")
            if type(ex) is int and type(ey) is int:
                for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                    if walkable(ex + dx, ey + dy) and (ex + dx, ey + dy) not in occupied:
                        seeds.append((ex + dx, ey + dy))
    if not seeds:
        seeds = [(cx, cy) for cy in range(h) for cx in range(w) if walkable(cx, cy)][:1]
    visited = set(seeds)
    q_bfs = list(seeds)
    while q_bfs:
        cx, cy = q_bfs.pop(0)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = cx + dx, cy + dy
            if (nx, ny) not in visited and walkable(nx, ny) and (nx, ny) not in occupied:
                visited.add((nx, ny))
                q_bfs.append((nx, ny))
    for npc in npc_placements:
        nx, ny = npc["x"], npc["y"]
        approachable = any((nx + dx, ny + dy) in visited for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
        qa_need(approachable, f"NPC at ({nx},{ny}) is not orthogonally reachable on static collision grid.", "verification")

    # 4c. Interconnected script semantics & independent source-backed story-state safety audit
    story_warnings = []
    story_audit = []
    unsafe_prefixes = ("FLAG_SYS_", "FLAG_DECORATION_", "FLAG_TEMP_", "FLAG_BADGE", "FLAG_DEFEATED_", "FLAG_TRAINER_", "FLAG_HIDE_", "FLAG_ITEM_", "FLAG_RECEIVED_", "FLAG_SPECIAL_", "FLAG_DAILY_", "VAR_LITTLEROOT_INTRO", "VAR_LITTLEROOT_TOWN_STATE", "VAR_BIRCH_LAB", "VAR_RESULT", "VAR_0x800")
    root_dir = target.get("root")

    def scan_live_refs(sym):
        res = {"map_scripts": 0, "shared_scripts": 0, "c_source": 0, "total_refs": 0}
        if not root_dir or not sym or not isinstance(sym, str):
            return res
        pat = re.compile(r"\b" + re.escape(sym) + r"\b")
        base = Path(root_dir)
        def scan_glob(sub, pattern, bucket):
            d = base / sub
            if not d.is_dir() or d.is_symlink():
                return
            for fp in d.glob(pattern):
                if fp.is_file() and not fp.is_symlink() and fp.stat().st_size <= 2 * 1024 * 1024:
                    try:
                        res[bucket] += len(pat.findall(fp.read_text(errors="ignore")))
                    except OSError:
                        pass
        scan_glob("data/maps", "*/scripts.inc", "map_scripts")
        scan_glob("data/scripts", "**/*.inc", "shared_scripts")
        scan_glob("data/event_scripts", "**/*.inc", "shared_scripts")
        scan_glob("src", "**/*.c", "c_source")
        scan_glob("src", "**/*.h", "c_source")
        res["total_refs"] = res["map_scripts"] + res["shared_scripts"] + res["c_source"]
        return res

    choice_controlled_vars = {}
    archivist_state = None
    map_local_used = set()
    if root_dir:
        sf_path = next((p.with_name("scripts.inc") for p in (Path(root_dir) / "data/maps").glob("*/map.json") if json.loads(p.read_text()).get("id") == target["map_id"]), None)
        if sf_path and sf_path.is_file():
            map_local_used.update(re.findall(r"\bVAR_TEMP_[A-Za-z0-9_]+\b", sf_path.read_text(errors="ignore")))
    map_local_used.update(str(e.get("var", "")) for e in (md.get("coord_events") or []) if isinstance(e, dict))
    for o in ops:
        op = o.get("op")
        p = o.get("payload", o)
        if op in BRANCH_OPS and p.get("label") == scout_lbl:
            ch = next((s["value"] for s in p.get("steps", []) if isinstance(s, dict) and s.get("kind") == "choice"), {})
            qa_need(ch.get("yes") and ch.get("no") and ch.get("yes") != ch.get("no"), "Branching conversation must have distinct yes/no replies.", "intelligence")
            ysv = ch.get("yes_setvar")
            if isinstance(ysv, dict) and isinstance(ysv.get("symbol"), str) and type(ysv.get("value")) is int:
                sym_w = ysv["symbol"]
                if sym_w.startswith("VAR_TEMP_"):
                    qa_need(sym_w not in map_local_used, f"Unsafe map-local temp var collision: {sym_w} already used on target map.", "verification")
                    story_audit.append({"symbol": sym_w, "access": "map_local_choice_write", "map_local_unused": True})
                else:
                    refs_w = scan_live_refs(sym_w)
                    qa_need(not sym_w.startswith(unsafe_prefixes) and refs_w["total_refs"] == 0, f"Unsafe story-state mutation in choice.yes_setvar: {sym_w}", "verification")
                choice_controlled_vars[sym_w] = ysv["value"]
        if op in COND_OPS and p.get("label") == archivist_lbl:
            qa_need(p.get("yes") and p.get("no") and p.get("yes") != p.get("no"), "Conditional script must have distinct yes/no branches.", "intelligence")
            sym = str(p.get("symbol", ""))
            refs = scan_live_refs(sym)
            story_audit.append({"symbol": sym, "access": "read", **refs})
            intro_prefixes = ("VAR_LITTLEROOT_INTRO", "VAR_LITTLEROOT_TOWN_STATE", "VAR_BIRCH_LAB")
            qa_need(not sym.startswith(intro_prefixes), f"Story progression defect: conditional branch {archivist_lbl} depends on story-critical intro variable {sym} without a Scout-controlled transition.", "intelligence")
            archivist_state = (sym, p.get("mode"), p.get("value"))
            if sym.startswith("VAR_TEMP_"):
                if sym in map_local_used:
                    story_warnings.append(f"Read condition references already-used map-local symbol {sym} on {target['map_id']}")
            elif sym.startswith(unsafe_prefixes) or refs["total_refs"] > 0:
                story_warnings.append(f"Read condition references active/story symbol {sym} (refs={refs['total_refs']}: maps={refs['map_scripts']}, shared={refs['shared_scripts']}, c={refs['c_source']})")
        if op in CINEMA_OPS and p.get("label") == signal_lbl:
            kinds = [s.get("kind") for s in p.get("steps", []) if isinstance(s, dict)]
            qa_need(any(k in ("fade", "weather", "music") for k in kinds) and "message" in kinds, "Cinematic script missing visual/audio effect or dialogue.", "intelligence")
        for s in (p.get("steps") or []):
            if not isinstance(s, dict):
                continue
            sk = s.get("kind")
            if sk in ("setflag", "clearflag", "setvar"):
                sym = str(s.get("value", {}).get("symbol", "")) if sk == "setvar" and isinstance(s.get("value"), dict) else str(s.get("value", ""))
                refs = scan_live_refs(sym)
                story_audit.append({"symbol": sym, "access": "write", **refs})
                if sym.startswith("VAR_TEMP_"):
                    qa_need(sym not in map_local_used, f"Unsafe map-local temp var collision: {sym} already used on target map.", "verification")
                else:
                    qa_need(not sym.startswith(unsafe_prefixes) and refs["total_refs"] == 0, f"Unsafe story-state mutation: {sk} modifies live/story symbol {sym} (refs={refs['total_refs']}: maps={refs['map_scripts']}, shared={refs['shared_scripts']}, c={refs['c_source']}).", "verification")

    # 4c-ii. Causal choice -> conditional dialogue progression verification
    qa_need(archivist_state is not None and archivist_state[0] in choice_controlled_vars and (archivist_state[1] != "var_eq" or archivist_state[2] == choice_controlled_vars[archivist_state[0]]), f"Causal progression defect: {archivist_lbl} reads {archivist_state} which is not controlled by {scout_lbl}'s choice.yes_setvar ({choice_controlled_vars}).", "intelligence")

    # 4d. Cinematic activation path verification
    cinematic_activation = []
    for idx, o in enumerate(ops):
        op = o.get("op")
        p = o.get("payload", o)
        if op in CINEMA_OPS and p.get("label") == signal_lbl and isinstance(p.get("binding"), dict):
            cinematic_activation.append({"via": "binding", "kind": p["binding"].get("kind"), "index": p["binding"].get("index")})
        elif op == "map.event_patch":
            vals = p.get("values") or {}
            if vals.get("script") == signal_lbl:
                qa_need(signal_lbl in script_indices and script_indices[signal_lbl] < idx, f"Dependency order violation: {signal_lbl} not created before activation patch.", "verification")
                if p.get("kind") == "coord_events":
                    cvar = str(vals.get("var", ""))
                    qa_need(not cvar.startswith(("VAR_LITTLEROOT_INTRO", "VAR_LITTLEROOT_TOWN_STATE", "VAR_BIRCH_LAB")), f"Story progression defect: cinematic coord_events trigger uses story-critical intro variable {cvar}.", "intelligence")
                cinematic_activation.append({"via": "map.event_patch", "kind": p.get("kind"), "x": vals.get("x"), "y": vals.get("y")})
    qa_need(bool(cinematic_activation), f"Cinematic script {signal_lbl} has no activation path (expected coord_events trigger, bg_events sign, object_events, or explicit binding).", "intelligence")

    # 5. Architect dependency plan
    order = result.get("architect_coordination", {}).get("order", [])
    obj_status = result.get("objective_status", [])
    qa_need(len(order) >= 2 and len(obj_status) >= 2, "Architect did not produce a multi-stage dependency plan.", "intelligence")

    return {
        "operation_count": len(ops),
        "operations": op_names,
        "architect_order": order,
        "environment_ops": [o.get("op") for o in env_hits],
        "npc_placements": npc_placements,
        "cinematic_activation": cinematic_activation,
        "causal_state_linkage": {"choice_controlled_vars": choice_controlled_vars, "archivist_condition": archivist_state},
        "changed_files": sv.get("changed_files", []),
        "static_collision_verified": True,
        "static_reachability_verified": True,
        "story_safety_warnings": story_warnings,
        "story_state_audit": {"symbols": story_audit, "scope": ["data/maps/*/scripts.inc", "data/scripts/**/*.inc", "data/event_scripts/**/*.inc", "src/**/*.c", "src/**/*.h"], "limitations": "Static token scan only; excludes dynamic C arithmetic/pointer offsets, macro-concatenated symbols, and unparsed asm."},
        "gameplay_verified": False,
    }


def inspect_self_correction(traces, turn_id):
    """Inspect exported diagnostic trace to report whether 1.9.8.2 bounded draft self-correction fired."""
    for contents in traces.values():
        rows = [json.loads(l) for l in contents.splitlines()]
        if not rows or rows[0].get("data", {}).get("turn_id") != turn_id:
            continue
        stage_calls = 0
        correction_errors = []
        for r in rows:
            if r.get("event") == "provider.response":
                tcs = r["data"]["envelope"]["choices"][0]["message"].get("tool_calls") or []
                if any(c["function"]["name"] == "stage_draft" for c in tcs):
                    stage_calls += 1
            elif r.get("event") == "provider.request":
                msgs = r["data"].get("body", {}).get("messages", [])
                if len(msgs) > 1:
                    st = msgs[1].get("content")
                    if isinstance(st, dict) and "serialized_json" in st:
                        st = st["serialized_json"]
                    elif isinstance(st, str):
                        try:
                            st = json.loads(st)
                        except ValueError:
                            st = {}
                    last_obs = st.get("last") if isinstance(st, dict) else None
                    if isinstance(last_obs, dict) and last_obs.get("tool") == "stage_draft":
                        correction_errors.append(last_obs.get("result", {}).get("error", ""))
        return {
            "stage_draft_calls": stage_calls,
            "self_correction_triggered": bool(correction_errors),
            "correction_errors": correction_errors,
            "outcome": "self_corrected_cleanly" if correction_errors else "first_attempt_clean",
        }
    return {"stage_draft_calls": None, "self_correction_triggered": None, "outcome": "trace_not_found"}


class CreativeRunner:
    def __init__(self, args):
        self.args = args
        self.c = None; self.root = None; self.baseline = None; self.start_ledger = None
        self.old_prism = None; self.old_limits = None; self.old_diag = None; self.old_chat = None
        self.changed_prism = False; self.changed_limits = False; self.changed_diag = False
        self.chat_ids = set(); self.turn_ids = set(); self.current = None; self.uncertain = False
        self.version = None; self.ack_failures = 0; self.target = None
        self.secrets = safe_env_values(); self.traces = {}; self.run_id = uuid.uuid4().hex[:8]
        self.report = {
            "runner": "creative-autonomy-1.10",
            "studio_version": VERSION,
            "expected_installer_sha256": INSTALLER_SHA256,
            "run_id": self.run_id,
            "started": dt.datetime.now(dt.timezone.utc).isoformat(),
            "checks": [],
            "tests": [],
            "cleanup": [],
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
            need(syn.get("process_id") == self.pid, "Studio worker restarted; no automatic replay.")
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
        self.version = syn["studio_version"]
        need(digest == SUPPORTED[self.version], "Worker version and installer hash disagree.")
        self.target = select_target_map(self.root)
        self.baseline = source_snapshot(self.root)
        self.log("checks", name="installer hash", status="pass", sha256=digest)
        self.log("checks", name="target map & baseline", status="pass", map_id=self.target["map_id"], files=len(self.baseline))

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
        if not running and not settling:
            need(u["failures"] == self.ack_failures, "Unclassified provider failure; no retry.")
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
        self.log("checks", name="temporary server budget and diagnostics", status="pass", daily_requests=limit, remaining=limit - today["requests"], reported_daily_usd=str(usd))

    def new_chat(self):
        self.idle()
        s = self.c.evo("chat_new"); cid = (s.get("conversation") or {}).get("id", "")
        need(HEX32.fullmatch(cid) and cid != self.old_chat, "New controlled conversation not created.")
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
        mode = self.args.task_mode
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
            "seconds": round(time.monotonic() - started, 2), "job_status": j.get("status"), "task_mode": mode,
            "result": r if self.args.payloads else {k: v for k, v in r.items() if k not in ("recovery", "crucible_observations", "source_dependencies")},
            "usage_delta": {k: u[k] - start_usage[k] for k in ("requests", "failures", "prompt_tokens", "completion_tokens", "unknown_cost")},
        }
        row["usage_delta"]["reported_usd"] = str(Decimal(u["reported_usd"]) - Decimal(start_usage["reported_usd"]))
        self.report["tests"].append(row)
        self.integrity()
        need(j.get("status") == "done", "Task did not settle normally.")
        state = r.get("crucible_status")
        reason = str(r.get("needs", "")).lower()
        if state == "quota_exhausted" or r.get("failure_category") == "quota_exhausted" or any(x in reason for x in ("daily cloud request", "daily spending", "quota reached", "quota exhausted")):
            row.update(status="failed", failure_category="quota_exhausted", reason=r.get("needs"))
            raise Stop("Quota exhausted (daily cloud limit reached); no automatic limit increase.")
        if r.get("partial") or r.get("needs"):
            cat = "task_decision_budget" if state == "budget_exhausted" else {"preflight_or_stage_failed": "execution", "stage_unresolved": "verification", "model_report": "intelligence"}.get(state, "execution")
            row.update(status="failed", failure_category=cat, reason=str(r.get("needs")))
            raise TestFailure(cat, f"{state}: {r.get('needs')}")
        return row, r

    def local(self, name, fn):
        print(f"[running] {name}", flush=True)
        base = self.usage(self.idle())["requests"]
        value = fn()
        need(self.usage(self.idle())["requests"] == base, "Local-only action caused provider submissions.")
        self.integrity()
        self.log("tests", name=name, status="observed", usage_delta={"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "reported_usd": "0"})
        return value

    def run_creative_autonomy(self):
        mid = self.target["map_id"]
        labels = {
            "scout": f"Mazora_CA_{self.run_id}_Scout",
            "archivist": f"Mazora_CA_{self.run_id}_Archivist",
            "signal": f"Mazora_CA_{self.run_id}_Signal",
        }
        brief = (
            f"Design and stage an original, interconnected multi-part story encounter on {mid} "
            f"(disposable preview only; never apply live changes). "
            f"Independently inspect the real map, terrain, unoccupied reachable cells, existing NPC graphics, "
            f"movement types, map settings, and existing flags/variables. "
            f"Submit a coordinated Architect plan with dependent stages that accomplishes ALL of the following:\n"
            f"1. Environment & Atmosphere: update {mid}'s atmosphere using world.settings (change its default weather or background music "
            f"to a different valid engine constant while keeping its display name and other settings) OR make a valid terrain modification.\n"
            f"2. Multiple Original Interconnected Scripts:\n"
            f"   - Create an original branching Yes/No conversation script labeled {labels['scout']} (adventure.conversation_create with a choice step that sets a verified unused map-local VAR_TEMP_* via choice.yes_setvar to 1 only when the player answers Yes) "
            f"for a field scout introducing a strange signal.\n"
            f"   - Create an original conditional progression script labeled {labels['archivist']} (adventure.state_branch_create checking that exact same map-local VAR_TEMP_* == 1) "
            f"for an archivist who reacts causally to the player's Scout choice.\n"
            f"   - Create an original cinematic sequence script labeled {labels['signal']} (adventure.cinematic_create with a fade or weather shift, a delay, dialogue, and restore) AND attach it to a reachable activation path (e.g., a coord_events trigger or bg_events sign via map.event_patch in Stage 3).\n"
            f"3. Dependent NPC Placement: after the scripts exist, append TWO distinct NPCs on TWO different empty, collision-free reachable cells of {mid} "
            f"using real discovered OBJ_EVENT_GFX_* sprites and MOVEMENT_TYPE_* values: bind NPC 1 to {labels['scout']} and NPC 2 to {labels['archivist']}.\n"
            f"Keep every GBA dialogue/choice line <= 30 printable ASCII characters (max 2 lines per step), and avoid mutating story-critical intro variables or system flags. Stage and semantically verify the complete creative package as a disposable preview only. Never apply live changes."
        )
        cid = self.new_chat()
        try:
            row, r = self.plan(cid, "Creative Autonomy: Interconnected Multi-Stage Brief", brief, stage=True)
            summary = verify_creative_package(r, profile_id=self.c.profile, target=self.target, labels=labels)
            self.export_traces()
            summary["draft_recovery_telemetry"] = inspect_self_correction(self.traces, row["turn_id"])
            row["creative_verification"] = summary
            row["status"] = "pass"
        except TestFailure as e:
            self.report["tests"][-1].update(status="failed", failure_category=e.category, reason=str(e))
            for child in ("Mnemosyne cross-thread task discovery", "Mnemosyne exact creative draft recovery", "Dependency-aware creative repreview", "Genesis creative project save", "Genesis creative project read", "Genesis disposable semantic verification"):
                self.log("tests", name=child, status="skipped_dependency")
            return

        # Phase 2: Persistent creative planning via Mnemosyne & Genesis (0 provider calls)
        target_ref = {"conversation_id": cid, "turn_id": row["turn_id"]}
        self.new_chat()
        tasks = self.local("Mnemosyne cross-thread task discovery", lambda: self.c.evo("crucible_tasks", status="historically_staged"))
        qa_need(any(x.get("conversation_id") == cid and x.get("turn_id") == target_ref["turn_id"] for x in tasks.get("tasks", [])), "Creative task not discoverable across conversations.")
        self.report["tests"][-1]["status"] = "pass"

        saved = self.local("Mnemosyne exact creative draft recovery", lambda: self.c.evo("crucible_retrieve", **target_ref))
        qa_need(saved.get("recorded_dependencies_match") is True and saved.get("command") == r["command"] and saved.get("applied") is False, "Recovered creative draft differs or is stale.")
        self.report["tests"][-1]["status"] = "pass"

        token = saved.get("revision_token", "")
        qa_need(re.fullmatch(r"[a-f0-9]{64}", token), "Missing exact revision token.")
        link = {**target_ref, "revision_token": token, "confirm": True}

        fresh = self.local("Dependency-aware creative repreview", lambda: self.c.evo("crucible_repreview", timeout=150, **link))
        qa_need(semantic_ok(fresh.get("verification")) and fresh.get("local_only") is True, "Creative repreview failed.")
        self.report["tests"][-1]["status"] = "pass"

        proj = self.local("Genesis creative project save", lambda: self.c.evo("crucible_genesis", **link))
        qa_need(proj.get("local_only") is True and proj.get("applied") is False and HEX32.fullmatch(proj.get("project_id", "")), "Genesis project save failed.")
        self.report["tests"][-1]["status"] = "pass"
        pid = proj["project_id"]; self.report["genesis_project_id"] = pid

        doc = self.local("Genesis creative project read", lambda: self.c.post(GEN, op="read", id=pid))
        qa_need(doc.get("profile_id") == self.c.profile and len(doc.get("requirements", [])) == proj["requirements"], "Genesis project read mismatch.")
        self.report["tests"][-1]["status"] = "pass"

        ver = self.local("Genesis disposable semantic verification", lambda: self.c.post(GEN, timeout=150, op="stage", id=pid, confirm=True))
        qa_need(semantic_ok(ver.get("verification")), "Genesis independent semantic verification failed.")
        self.report["tests"][-1]["status"] = "pass"

        # Optional Phase 3: Same-thread revision preserving unrelated creative operations
        if self.args.with_revision:
            self.c.evo("chat_open", conversation_id=cid)
            rev_prompt = (
                f"Revise the staged creative package: keep every existing script and NPC placement intact, "
                f"and change only {labels['signal']}'s delay step (or add a short delay of 45 frames) while preserving all other operations. "
                f"Stage and semantically verify a disposable preview only. Never apply live changes."
            )
            parent_ref = {"conversation_id": cid, "turn_id": row["turn_id"], "revision_token": token, "share_revision": True}
            try:
                rev_row, rev_r = self.plan(cid, "Creative Autonomy: Same-Thread Revision Preservation", rev_prompt, stage=True, parent=parent_ref)
                orig_ops = r["command"]["operations"]
                rev_ops = rev_r.get("command", {}).get("operations") or []
                qa_need(semantic_ok(rev_r.get("static_verification")) and len(rev_ops) == len(orig_ops), "Revision dropped or altered operation count or failed semantic verification.")
                sig_op = next((o for o in rev_ops if o.get("op") == "adventure.cinematic_create" and o.get("payload", {}).get("label") == labels["signal"]), None)
                qa_need(sig_op is not None and any(isinstance(s, dict) and s.get("kind") == "delay" and s.get("value") == 45 for s in sig_op["payload"].get("steps", [])), "Revised cinematic did not contain requested 45-frame delay step.", "intelligence")
                untouched_ok = all(a == b for a, b in zip(orig_ops, rev_ops) if not (a.get("op") == "adventure.cinematic_create" and a.get("payload", {}).get("label") == labels["signal"]))
                qa_need(untouched_ok, "Revision unexpectedly modified unrelated creative operations.", "verification")
                rev_row["revision_verification"] = {"preserved_unrelated_ops": True, "operation_count": len(rev_ops), "signal_delay_45": True}
                rev_row["status"] = "pass"
            except TestFailure as e:
                self.report["tests"][-1].update(status="failed", failure_category=e.category, reason=str(e))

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
            self.idle()
        except Exception:
            self.log("cleanup", name="configuration restore", status="not safe while worker busy; limits left in place")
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
        out = Path(self.args.output or f"crucible_creative_autonomy_{self.run_id}.zip").absolute()
        with out.open("xb") as f:
            with zipfile.ZipFile(f, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr("report.json", json.dumps(redact(self.report, self.secrets), indent=2, ensure_ascii=False))
                for name, contents in self.traces.items():
                    z.writestr(name, contents)
                z.writestr("README.txt", "Monster Studio 1.9.9.0 Creative Autonomy Acceptance Test. Disposable staging only; no live apply or gameplay verification.\n")
        print(f"Results: {out}", flush=True)


def parse(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, help="Exact Sandbox worker port 8001–8020")
    ap.add_argument("--live", action="store_true", help="Authorize controlled live inference")
    ap.add_argument("--subscription-only", action="store_true", help="Attest NanoGPT key is subscription-only")
    ap.add_argument("--task-mode", choices=("balanced", "deep"), default="deep", help="Per-task decision ceiling (balanced=12, deep=18)")
    ap.add_argument("--max-calls", type=int, default=24)
    ap.add_argument("--max-reported-usd", type=Decimal, default=Decimal("0.25"))
    ap.add_argument("--max-tokens", type=int, default=350000)
    ap.add_argument("--task-seconds", type=int, default=240)
    ap.add_argument("--poll-interval", type=float, default=1.0)
    ap.add_argument("--with-revision", action="store_true", help="Also run optional Phase 3 same-thread creative revision test")
    ap.add_argument("--allow-unknown-cost", action="store_true")
    ap.add_argument("--payloads", action="store_true", help="Include sanitized payloads in report.json")
    ap.add_argument("--output", help="New ZIP output path")
    a = ap.parse_args(argv)
    if not (1 <= a.max_calls <= 48 and a.max_reported_usd.is_finite() and Decimal("0.001") <= a.max_reported_usd <= 100 and 1000 <= a.max_tokens <= 2000000 and 60 <= a.task_seconds <= 600):
        ap.error("Invalid usage/time limits")
    if a.port is not None and not 8001 <= a.port <= 8020:
        ap.error("Sandbox worker port must be 8001–8020")
    return a


def main(argv=None):
    args = parse(argv); r = CreativeRunner(args); code = 1
    try:
        r.preflight()
        if not args.live:
            r.report["status"] = "preflight_passed_no_inference"; code = 0
            print("Preflight passed. To run live creative autonomy test, rerun with --live --subscription-only.")
        else:
            need(args.subscription_only, "Confirm subscription-only billing in NanoGPT, then rerun with --subscription-only.")
            r.report["billing"] = "creator attested subscription-only; provider billing route not independently verifiable"
            r.setup(); r.run_creative_autonomy()
            passed = bool(r.report["tests"]) and all(x["status"] == "pass" for x in r.report["tests"])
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
