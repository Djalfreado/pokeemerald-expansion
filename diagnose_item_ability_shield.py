#!/usr/bin/env python3
"""
diagnose_item_ability_shield.py
===============================
Standalone, strictly read-only diagnostic script for isolating the
ITEM_ABILITY_SHIELD lookup failure in the Monster Studio Mazora Sandbox.

Safeguards:
  1. STRICTLY READ-ONLY: Never writes, modifies, creates, or deletes any files.
     Never starts Monster Studio or imports studio_v*.py at runtime.
  2. ZERO INFERENCE REQUESTS: Zero external network calls, zero POST requests,
     zero LLM/NanoGPT/Porygon-Z inference requests. Only local loopback
     (127.0.0.1:8001-8020) read-only GET /profiles/ready and GET /profiles
     are used for live Sandbox profile identity verification.
  3. PROFILE-VERIFIED SANDBOX ONLY: Reuses crucible_live_test.py's Sandbox
     discovery and SHA-256 profile identity verification (no brittle folder-name
     checks). Rejects the primary Mazora profile and any unregistered path.

Usage:
  python3 diagnose_item_ability_shield.py
  python3 diagnose_item_ability_shield.py --port 8001
  python3 diagnose_item_ability_shield.py --sandbox-root /workspaces/monster-game-3903a04f319b4a43
  python3 diagnose_item_ability_shield.py --json
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import http.client
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Constants & Safeguard Configuration (aligned with crucible_live_test.py)
# ---------------------------------------------------------------------------

PROFILE = "Mazora Sandbox"
SUPPORTED_VERSIONS = {"1.9.7.6", "1.9.7.5", "1.9.7.4", "1.9.7.3", "1.9.7.2"}
HEX32 = re.compile(r"^[a-f0-9]{32}$")
ALLOWED_GET = {"/profiles/ready", "/profiles"}
MAX_RESPONSE = 2 * 1024 * 1024  # 2 MiB safety cap for local profile JSON

TARGET_ITEM = "ITEM_ABILITY_SHIELD"
TARGET_REL_ITEMS_H = Path("src") / "data" / "items.h"
TARGET_REL_CONSTANTS_H = Path("include") / "constants" / "items.h"
EDITOR_FILE_SIZE_LIMIT = 4 * 1024 * 1024  # studio_v19706 editor_file default (4 MiB)

# Exact mn_secret regex from studio_v19706.py (used as fallback if studio_v*.py
# is not present locally for AST extraction).
DEFAULT_MN_SECRET_REGEX = (
    r"(?i)\b(?:api[ _-]?key|password|access token|bearer\s+[a-z0-9_-]+|"
    r"private key|secret key|nanogpt_api_key)\b"
)

# Known harmless Pokemon game-data patterns that trip mn_secret / privacy guards.
KNOWN_GAME_DATA_FALSE_POSITIVES = re.compile(
    r"(?i)\b("
    r"ITEM_SECRET_POTION|ITEM_SECRET_KEY|ITEM_SECRET_POWER|"
    r"SECRET_BASE|SECRET_POWER|SECRET_POTION|SECRET_KEY|"
    r"Secret\s+Potion|Secret\s+Key|Secret\s+Power|Secret\s+Base|"
    r"ITEM_CARD_KEY|ITEM_LIFT_KEY|ITEM_STORAGE_KEY|ITEM_BASEMENT_KEY|"
    r"MOVE_SECRET_POWER|MOVE_SECRET_SWORD"
    r")\b"
)


class Stop(RuntimeError):
    """Raised on any Sandbox identity or safety contract violation."""


def need(condition: bool, message: str) -> None:
    if not condition:
        raise Stop(message)


def profile_identity(root: Path) -> str:
    """Compute Monster Studio's 32-hex SHA-256 profile identity for a root path."""
    return hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Strictly Read-Only Loopback Profile Client (from crucible_live_test.py)
# ---------------------------------------------------------------------------

class ReadOnlyProfileClient:
    """Loopback-only, GET-only client for Monster Studio worker ports 8001-8020."""

    def __init__(self, port: int) -> None:
        need(
            type(port) is int and 8001 <= port <= 8020,
            "Only a Sandbox worker port 8001-8020 is accepted.",
        )
        self.port = port

    def get_json(self, path: str, *, timeout: float = 3.0) -> Any:
        need(path in ALLOWED_GET, f"GET endpoint is not allowlisted: {path}")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(
                "GET",
                path,
                headers={
                    "Origin": f"http://127.0.0.1:{self.port}",
                    "Accept": "application/json",
                },
            )
            res = conn.getresponse()
            raw = res.read(MAX_RESPONSE + 1)
            need(len(raw) <= MAX_RESPONSE, "HTTP response exceeds safety limit.")
            if res.status != 200:
                raise Stop(f"{path}: HTTP {res.status}; not retried.")
            doc = json.loads(raw)
            need(isinstance(doc, (dict, list)), f"Unexpected JSON response from {path}.")
            if isinstance(doc, dict) and doc.get("error"):
                raise Stop(f"{path}: server returned an error (not retried).")
            return doc
        finally:
            conn.close()


def discover_live_sandbox(
    port: Optional[int] = None,
    profile_name: str = PROFILE,
) -> Dict[str, Any]:
    """
    Reuse crucible_live_test.py's exact Sandbox discovery and verification logic
    against running Monster Studio worker ports (8001-8020).
    """
    matches: List[Dict[str, Any]] = []
    ports = [port] if port is not None else list(range(8001, 8021))

    for p in ports:
        client = ReadOnlyProfileClient(p)
        try:
            ready = client.get_json("/profiles/ready", timeout=1.0)
            if ready.get("studio_version") not in SUPPORTED_VERSIONS or ready.get("port") != p:
                continue
            registry = client.get_json("/profiles", timeout=5.0)
            if registry.get("name") != profile_name or registry.get("primary") is not False:
                continue

            ident = ready.get("profile_id")
            root = Path(ready["root"])
            need(
                root.is_absolute() and root.is_dir() and root.resolve() == root,
                "Invalid Sandbox root.",
            )
            need(
                bool(HEX32.fullmatch(ident or "")) and profile_identity(root) == ident,
                "Sandbox identity fingerprint mismatch.",
            )
            need(
                registry.get("active") == ident
                and registry.get("port") == p
                and registry.get("primary_id") != ident,
                "Profile registry identity mismatch.",
            )
            games = registry.get("games", [])
            row = [
                g
                for g in games
                if g.get("id") == ident
                and g.get("name") == profile_name
                and g.get("root") == str(root)
                and g.get("port") == p
                and g.get("primary") is False
            ]
            need(len(row) == 1, "Sandbox not uniquely registered.")

            matches.append({
                "verification_mode": "live-worker",
                "port": p,
                "studio_version": ready.get("studio_version"),
                "profile_id": ident,
                "profile_name": profile_name,
                "primary_id": registry.get("primary_id"),
                "registry_path": registry.get("registry_path"),
                "root": root,
            })
        except (OSError, ValueError, http.client.HTTPException, KeyError, TypeError):
            continue
        except Stop:
            if port is not None:
                raise

    need(
        len(matches) == 1,
        (
            f"Expected exactly 1 running supported '{profile_name}' worker "
            f"(found {len(matches)}). Open Sandbox in Game Library first or specify --port."
        ),
    )
    return matches[0]


def discover_offline_sandbox_from_registry(
    expected_root: Optional[Path] = None,
    profile_name: str = PROFILE,
) -> Dict[str, Any]:
    """
    Read-only fallback when no live Sandbox worker is listening on 8001-8020:
    verify Sandbox identity directly from Monster Studio's on-disk profile
    registry (~/.monster-studio-profiles/<primary_id>/registry.json) using
    the same SHA-256 identity fingerprint, port 8001-8020, and non-primary
    constraints as studio_v19706.py and crucible_live_test.py.
    """
    profiles_home = Path.home().resolve() / ".monster-studio-profiles"
    need(
        profiles_home.is_dir() and not profiles_home.is_symlink(),
        f"Monster Studio profile registry directory not found: {profiles_home}",
    )

    resolved_expected = expected_root.resolve() if expected_root is not None else None
    matches: List[Dict[str, Any]] = []

    for reg_file in sorted(profiles_home.glob("*/registry.json")):
        if reg_file.is_symlink() or not reg_file.is_file():
            continue
        if reg_file.stat().st_size > 1_000_000:
            continue
        try:
            doc = json.loads(reg_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue

        if not isinstance(doc, dict) or doc.get("format") != "monster-studio-profiles":
            continue
        primary_id = doc.get("primary")
        games = doc.get("games")
        if not isinstance(primary_id, str) or not HEX32.fullmatch(primary_id):
            continue
        if not isinstance(games, list):
            continue

        for g in games:
            if not isinstance(g, dict):
                continue
            ident = g.get("id")
            name = g.get("name")
            raw_root = g.get("root")
            port = g.get("port")
            if not isinstance(ident, str) or not isinstance(raw_root, str):
                continue
            if not isinstance(name, str) or type(port) is not int:
                continue

            # Strictly exclude the primary profile and enforce worker port range.
            if ident == primary_id or not (8001 <= port <= 8020):
                continue
            if name != profile_name:
                continue

            root = Path(raw_root)
            if not root.is_absolute() or not root.is_dir() or root.resolve() != root:
                continue
            if not HEX32.fullmatch(ident) or profile_identity(root) != ident:
                continue
            if resolved_expected is not None and root != resolved_expected:
                continue

            matches.append({
                "verification_mode": "offline-registry",
                "port": port,
                "studio_version": None,
                "profile_id": ident,
                "profile_name": name,
                "primary_id": primary_id,
                "registry_path": str(reg_file),
                "root": root,
            })

    need(
        len(matches) == 1,
        (
            f"Could not uniquely verify '{profile_name}' in {profiles_home}/*/registry.json "
            f"(found {len(matches)} matching non-primary Sandbox profile(s))."
        ),
    )
    return matches[0]


def resolve_verified_sandbox(
    port: Optional[int],
    sandbox_root_arg: Optional[Path],
    profile_name: str,
) -> Dict[str, Any]:
    """
    Verify Sandbox identity via Monster Studio profile verification:
      1. Prefer live worker discovery (exact crucible_live_test.py logic).
      2. If no live worker is reachable (and --port was not forced), fall back
         to read-only verification against ~/.monster-studio-profiles/*/registry.json.
      3. If --sandbox-root is provided, enforce exact match with the verified
         Sandbox profile root (never accepting unverified or primary roots).
    """
    expected_root: Optional[Path] = None
    if sandbox_root_arg is not None:
        expanded = sandbox_root_arg.expanduser()
        need(
            expanded.is_dir(),
            f"Candidate Sandbox root does not exist or is not a directory: {expanded}",
        )
        expected_root = expanded.resolve()

    live_error: Optional[str] = None
    try:
        verified = discover_live_sandbox(port=port, profile_name=profile_name)
    except Stop as exc:
        live_error = str(exc)
        if port is not None:
            raise
        try:
            verified = discover_offline_sandbox_from_registry(
                expected_root=expected_root,
                profile_name=profile_name,
            )
        except Stop as reg_exc:
            raise Stop(
                f"Live Sandbox discovery failed ({live_error}) and offline "
                f"profile registry verification failed ({reg_exc})."
            ) from reg_exc

    if expected_root is not None and verified["root"] != expected_root:
        raise Stop(
            "Candidate --sandbox-root does not match the verified Monster Studio "
            f"'{profile_name}' profile root!\n"
            f"  Provided: {expected_root}\n"
            f"  Verified: {verified['root']} (profile_id={verified['profile_id']})"
        )

    return verified


def ensure_contained_in_sandbox(sandbox_root: Path, target_file: Path) -> bool:
    """Verify target_file resolves strictly inside sandbox_root (no symlink escape)."""
    try:
        root_res = sandbox_root.resolve(strict=True)
        target_res = target_file.resolve(strict=True)
        if target_file.is_symlink():
            return False
        target_res.relative_to(root_res)
        return True
    except (OSError, ValueError):
        return False


def discover_studio_file(cwd: Path) -> Optional[Path]:
    """Find the highest-versioned studio_v*.py in cwd (read-only)."""
    matches = list(cwd.glob("studio_v*.py"))
    if not matches:
        return None

    def _version_key(p: Path) -> Tuple[int, str]:
        m = re.search(r"studio_v(\d+)", p.name)
        return (int(m.group(1)) if m else -1, p.name)

    matches.sort(key=_version_key, reverse=True)
    return matches[0]


# ---------------------------------------------------------------------------
# AST-Only Studio Inspection (Zero Runtime Import / Zero Execution)
# ---------------------------------------------------------------------------

def inspect_studio_privacy_guard(studio_path: Path) -> Dict[str, Any]:
    """
    Parse studio_v*.py with Python's ast module (strictly read-only, zero code
    execution) to inspect mn_secret, integrity_source_sensitive, and editor_file.
    """
    info: Dict[str, Any] = {
        "studio_file": str(studio_path),
        "found_mn_secret": False,
        "mn_secret_line": None,
        "mn_secret_regex_literals": [],
        "found_integrity_source_sensitive": False,
        "integrity_source_sensitive_line": None,
        "integrity_calls_mn_secret": False,
        "found_editor_file": False,
        "editor_file_line": None,
        "editor_file_calls_integrity_source_sensitive": False,
        "editor_file_calls_mn_secret": False,
        "parse_error": None,
    }

    try:
        source = studio_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(studio_path))
    except Exception as exc:
        info["parse_error"] = f"{type(exc).__name__}: {exc}"
        return info

    def _called_names(fn_node: ast.AST) -> set[str]:
        names: set[str] = set()
        for sub in ast.walk(fn_node):
            if isinstance(sub, ast.Call):
                if isinstance(sub.func, ast.Name):
                    names.add(sub.func.id)
                elif isinstance(sub.func, ast.Attribute):
                    names.add(sub.func.attr)
        return names

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "mn_secret":
                info["found_mn_secret"] = True
                info["mn_secret_line"] = node.lineno
                literals: List[str] = []
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        if sub.value and sub.value not in literals:
                            literals.append(sub.value)
                info["mn_secret_regex_literals"] = literals

            elif node.name == "integrity_source_sensitive":
                info["found_integrity_source_sensitive"] = True
                info["integrity_source_sensitive_line"] = node.lineno
                info["integrity_calls_mn_secret"] = "mn_secret" in _called_names(node)

            elif node.name == "editor_file":
                info["found_editor_file"] = True
                info["editor_file_line"] = node.lineno
                calls = _called_names(node)
                info["editor_file_calls_integrity_source_sensitive"] = (
                    "integrity_source_sensitive" in calls
                )
                info["editor_file_calls_mn_secret"] = "mn_secret" in calls

    return info


# ---------------------------------------------------------------------------
# items.h Analysis: Structure, Size Bounds, Preprocessor & mn_secret Scan
# ---------------------------------------------------------------------------

def analyze_items_header(items_path: Path) -> Dict[str, Any]:
    """Read src/data/items.h strictly read-only and analyze ITEM_ABILITY_SHIELD."""
    raw_bytes = items_path.read_bytes()
    size_bytes = len(raw_bytes)
    exceeds_editor_file_limit = size_bytes > EDITOR_FILE_SIZE_LIMIT

    encoding_used = "utf-8"
    utf8_decode_ok = True
    decode_error: Optional[str] = None
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        utf8_decode_ok = False
        encoding_used = "latin-1 (utf-8 fallback)"
        decode_error = str(exc)
        text = raw_bytes.decode("latin-1", errors="replace")

    lines = text.splitlines()

    pp_stack: List[Tuple[int, str]] = []
    target_occurrences: List[Dict[str, Any]] = []
    preprocessor_line_count = 0

    for idx, line in enumerate(lines, start=1):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            preprocessor_line_count += 1
            if re.match(r"^#\s*(if|ifdef|ifndef)\b", stripped):
                pp_stack.append((idx, stripped))
            elif re.match(r"^#\s*(elif|else)\b", stripped) and pp_stack:
                pp_stack[-1] = (idx, stripped)
            elif re.match(r"^#\s*endif\b", stripped) and pp_stack:
                pp_stack.pop()

        if TARGET_ITEM in line:
            block_preview: List[str] = []
            block_end_line = idx
            if "{" in line or (idx < len(lines) and "{" in lines[idx]):
                brace_depth = 0
                started = False
                for b_idx in range(idx, min(len(lines) + 1, idx + 60)):
                    b_line = lines[b_idx - 1]
                    block_preview.append(f"{b_idx:>6}: {b_line}")
                    brace_depth += b_line.count("{") - b_line.count("}")
                    if "{" in b_line:
                        started = True
                    block_end_line = b_idx
                    if started and brace_depth <= 0:
                        break
            else:
                block_preview.append(f"{idx:>6}: {line}")

            target_occurrences.append({
                "line": idx,
                "end_line": block_end_line,
                "enclosing_preprocessor": [
                    {"line": p_line, "directive": p_dir} for p_line, p_dir in pp_stack
                ],
                "has_preprocessor_inside_block": any(
                    l.split(":", 1)[1].lstrip().startswith("#") for l in block_preview
                ),
                "preview": block_preview,
            })

    return {
        "path": str(items_path),
        "size_bytes": size_bytes,
        "size_kb": round(size_bytes / 1024.0, 2),
        "editor_file_limit_bytes": EDITOR_FILE_SIZE_LIMIT,
        "exceeds_editor_file_limit": exceeds_editor_file_limit,
        "line_count": len(lines),
        "utf8_decode_ok": utf8_decode_ok,
        "encoding": encoding_used,
        "decode_error": decode_error,
        "preprocessor_line_count": preprocessor_line_count,
        "target_found": len(target_occurrences) > 0,
        "target_occurrences": target_occurrences,
        "_text": text,
        "_lines": lines,
    }


def emulate_mn_secret_scan(
    text: str,
    lines: List[str],
    studio_info: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Emulate Monster Studio's exact mn_secret() + integrity_source_sensitive()
    privacy guard against src/data/items.h.
    """
    regex_source = "default (studio_v19706)"
    pattern_str = DEFAULT_MN_SECRET_REGEX

    if studio_info and studio_info.get("mn_secret_regex_literals"):
        for cand in studio_info["mn_secret_regex_literals"]:
            try:
                re.compile(cand)
                pattern_str = cand
                regex_source = f"AST ({Path(studio_info['studio_file']).name})"
                break
            except re.error:
                continue

    compiled = re.compile(pattern_str)
    hits: List[Dict[str, Any]] = []
    total_hits = 0
    known_game_fp_hits = 0

    for idx, line in enumerate(lines, start=1):
        m = compiled.search(line)
        if m:
            total_hits += 1
            is_fp = bool(KNOWN_GAME_DATA_FALSE_POSITIVES.search(line))
            if is_fp:
                known_game_fp_hits += 1
            if len(hits) < 12:
                safe_snippet = re.sub(
                    r"[A-Za-z0-9_\-]{32,}", "<REDACTED_LONG_TOKEN>", line.strip()
                )
                hits.append({
                    "line": idx,
                    "matched_text": m.group(0),
                    "known_game_data_false_positive": is_fp,
                    "snippet": safe_snippet[:120],
                })

    # Mirror integrity_source_sensitive env-key check without ever revealing values.
    env_key_matched = False
    for name in ("NANOGPT_API_KEY", "OPENAI_API_KEY", "STUDIO_OPENAI_API_KEY"):
        val = os.environ.get(name, "").strip()
        if len(val) >= 8 and val in text:
            env_key_matched = True
            break

    would_block = (total_hits > 0) or env_key_matched

    return {
        "regex_source": regex_source,
        "regex_pattern": pattern_str,
        "would_trigger_editor_file_block": would_block,
        "mn_secret_triggered": total_hits > 0,
        "env_key_matched": env_key_matched,
        "total_matching_lines": total_hits,
        "known_game_data_false_positive_lines": known_game_fp_hits,
        "sample_hits": hits,
    }


def check_constants_header(sandbox_root: Path) -> Dict[str, Any]:
    """Optional read-only check of include/constants/items.h for ITEM_ABILITY_SHIELD."""
    const_path = sandbox_root / TARGET_REL_CONSTANTS_H
    if not const_path.is_file():
        return {"exists": False, "path": str(const_path), "matches": []}
    if not ensure_contained_in_sandbox(sandbox_root, const_path):
        return {
            "exists": True,
            "path": str(const_path),
            "blocked": "Path escapes Sandbox root",
            "matches": [],
        }

    text = const_path.read_text(encoding="utf-8", errors="replace")
    matches = []
    for idx, line in enumerate(text.splitlines(), start=1):
        if TARGET_ITEM in line:
            matches.append({"line": idx, "text": line.strip()})
    return {
        "exists": True,
        "path": str(const_path),
        "matches": matches,
    }


# ---------------------------------------------------------------------------
# Verdict Synthesis & Formatting
# ---------------------------------------------------------------------------

def compute_verdict(
    items_info: Dict[str, Any],
    secret_info: Dict[str, Any],
    studio_info: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Synthesize a root-cause verdict from all strictly read-only checks."""
    findings: List[str] = []
    likely_root_cause = "UNKNOWN"

    if not items_info["target_found"]:
        likely_root_cause = "ITEM_NOT_FOUND_IN_ITEMS_H"
        findings.append(
            f"{TARGET_ITEM} was NOT found in {TARGET_REL_ITEMS_H}. "
            "Verify the Sandbox branch/commit includes Gen 9 / Expansion items."
        )
    elif secret_info["mn_secret_triggered"]:
        likely_root_cause = "MN_SECRET_PRIVACY_GUARD_FALSE_POSITIVE"
        sample_matches = sorted({h["matched_text"] for h in secret_info["sample_hits"]})
        findings.append(
            f"{TARGET_ITEM} IS present and readable in {TARGET_REL_ITEMS_H}, "
            f"but mn_secret() matched {secret_info['total_matching_lines']} line(s) "
            f"(matched tokens: {', '.join(repr(x) for x in sample_matches)}). "
            "This causes editor_file('src/data/items.h') -> integrity_source_sensitive() "
            "to raise 'Potentially sensitive editor source withheld'."
        )
    elif items_info["exceeds_editor_file_limit"]:
        likely_root_cause = "EDITOR_FILE_SIZE_LIMIT_EXCEEDED"
        findings.append(
            f"{TARGET_REL_ITEMS_H} ({items_info['size_bytes']:,} bytes) exceeds "
            f"editor_file's {items_info['editor_file_limit_bytes']:,}-byte cap."
        )
    elif not items_info["utf8_decode_ok"]:
        likely_root_cause = "UTF8_DECODE_ERROR"
        findings.append(
            f"{TARGET_REL_ITEMS_H} failed strict UTF-8 decoding ({items_info['decode_error']}), "
            "which causes editor_file's raw.decode('utf-8') to raise UnicodeDecodeError."
        )
    else:
        likely_root_cause = "NO_PRIVACY_OR_ACCESS_BLOCK_DETECTED"
        findings.append(
            f"{TARGET_ITEM} is readable and passed editor_file size, UTF-8, and mn_secret checks."
        )

    has_enclosing_pp = any(
        occ["enclosing_preprocessor"] or occ["has_preprocessor_inside_block"]
        for occ in items_info["target_occurrences"]
    )
    if has_enclosing_pp:
        findings.append(
            f"{TARGET_ITEM} is enclosed by or contains C preprocessor (#) directives, "
            "which can also trip naive parsers that do not handle #if blocks."
        )

    if studio_info and studio_info.get("found_mn_secret"):
        chain_parts = [f"mn_secret (L{studio_info['mn_secret_line']})"]
        if studio_info.get("found_integrity_source_sensitive"):
            chain_parts.append(
                f"integrity_source_sensitive (L{studio_info['integrity_source_sensitive_line']})"
            )
        if studio_info.get("found_editor_file"):
            chain_parts.append(f"editor_file (L{studio_info['editor_file_line']})")
        findings.append(
            f"AST inspection of {Path(studio_info['studio_file']).name} confirmed "
            f"guard chain: {' <- '.join(chain_parts)}."
        )

    return {
        "likely_root_cause": likely_root_cause,
        "findings": findings,
    }


def print_human_report(report: Dict[str, Any]) -> None:
    """Print a clean, readable terminal diagnostic report."""
    sep = "=" * 72
    prof = report["sandbox_profile"]
    print(sep)
    print("  MONSTER STUDIO DIAGNOSTIC: ITEM_ABILITY_SHIELD (READ-ONLY / SANDBOX)")
    print(sep)
    print("Safeguards & Profile Identity:")
    print("  [OK] Mode:            STRICTLY READ-ONLY (0 file writes, 0 mutations)")
    print("  [OK] Inference:       DISABLED (0 external network / NanoGPT / LLM calls)")
    print("  [OK] Studio Process:  NOT STARTED / NOT RESTARTED (AST-only inspection)")
    print(f"  [OK] Verification:    {prof['verification_mode']} (non-primary Sandbox)")
    print(f"  [OK] Profile Name:    {prof['profile_name']}")
    print(f"  [OK] Profile ID:      {prof['profile_id']} (SHA-256 verified)")
    print(f"  [OK] Worker Port:     {prof['port']}")
    print(f"  [OK] Sandbox Root:    {prof['root']}")
    print()

    items = report["items_h"]
    print("-" * 72)
    print("1. PATH ACCESSIBILITY, UTF-8 & SIZE BOUNDS (src/data/items.h)")
    print("-" * 72)
    print(f"  Path:                 {items['path']}")
    print(f"  Size:                 {items['size_bytes']:,} bytes ({items['size_kb']} KB)")
    print(f"  editor_file Cap:      {items['editor_file_limit_bytes']:,} bytes "
          f"({'[FAIL EXCEEDED]' if items['exceeds_editor_file_limit'] else '[PASS]'})")
    print(f"  Lines:                {items['line_count']:,}")
    print(f"  UTF-8 Decode:         {'[PASS]' if items['utf8_decode_ok'] else '[FAIL]'} ({items['encoding']})")
    print(f"  Preprocessor (#):     {items['preprocessor_line_count']:,} directive lines")
    print()

    print("-" * 72)
    print(f"2. {TARGET_ITEM} LOOKUP & PREPROCESSOR CONTEXT")
    print("-" * 72)
    if items["target_found"]:
        print(f"  [PASS] Found {len(items['target_occurrences'])} occurrence(s) in items.h:")
        for occ in items["target_occurrences"]:
            print(f"    - Lines {occ['line']}..{occ['end_line']}")
            if occ["enclosing_preprocessor"]:
                pp_str = " -> ".join(
                    f"L{p['line']}: {p['directive']}" for p in occ["enclosing_preprocessor"]
                )
                print(f"      Enclosing #if:    {pp_str}")
            else:
                print("      Enclosing #if:    None (top-level)")
            print(f"      Internal # lines: {occ['has_preprocessor_inside_block']}")
            print("      Snippet:")
            for pl in occ["preview"][:20]:
                print(f"        {pl}")
            if len(occ["preview"]) > 20:
                print(f"        ... ({len(occ['preview']) - 20} more lines)")
    else:
        print(f"  [FAIL] {TARGET_ITEM} not found in src/data/items.h")

    const_h = report["constants_items_h"]
    if const_h["exists"]:
        if const_h["matches"]:
            m0 = const_h["matches"][0]
            print(f"  [PASS] constants/items.h: Line {m0['line']}: {m0['text']}")
        else:
            print("  [WARN] constants/items.h exists, but no ITEM_ABILITY_SHIELD define found.")
    else:
        print("  [INFO] include/constants/items.h not present in Sandbox.")
    print()

    print("-" * 72)
    print("3. mn_secret() / integrity_source_sensitive() EMULATION & AST CHECK")
    print("-" * 72)
    studio = report.get("studio_ast")
    if studio:
        print(f"  Studio file:          {studio['studio_file']}")
        print(f"  mn_secret:            {studio['found_mn_secret']} (line {studio['mn_secret_line']})")
        print(f"  integrity_sensitive:  {studio['found_integrity_source_sensitive']} "
              f"(line {studio['integrity_source_sensitive_line']}, calls mn_secret={studio['integrity_calls_mn_secret']})")
        print(f"  editor_file:          {studio['found_editor_file']} "
              f"(line {studio['editor_file_line']}, calls integrity_sensitive={studio['editor_file_calls_integrity_source_sensitive']})")
        if studio.get("parse_error"):
            print(f"  [WARN] AST error:     {studio['parse_error']}")
    else:
        print("  [INFO] No studio_v*.py found in current directory (using default studio_v19706 regex).")

    sec = report["mn_secret_emulation"]
    status = "[BLOCKED / FALSE POSITIVE]" if sec["would_trigger_editor_file_block"] else "[PASS]"
    print(f"  Regex Source:         {sec['regex_source']}")
    print(f"  Privacy Guard Check:  {status}")
    print(f"  mn_secret triggered:  {sec['mn_secret_triggered']}")
    print(f"  Env key matched:      {sec['env_key_matched']}")
    print(f"  Total matching lines: {sec['total_matching_lines']}")
    print(f"  Known game-data FPs:  {sec['known_game_data_false_positive_lines']}")
    for h in sec["sample_hits"][:8]:
        fp_tag = " [GAME-DATA FP]" if h["known_game_data_false_positive"] else ""
        print(f"    L{h['line']} matched {h['matched_text']!r}{fp_tag}: {h['snippet']}")
    print()

    verdict = report["verdict"]
    print(sep)
    print(f"  VERDICT: {verdict['likely_root_cause']}")
    print(sep)
    for finding in verdict["findings"]:
        print(f"  * {finding}")
    print(sep)


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Strictly read-only Sandbox diagnostic for ITEM_ABILITY_SHIELD "
            "lookup failures in Monster Studio (zero inference, zero writes, "
            "profile-identity verified)."
        )
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Optional Sandbox worker port (8001-8020), matching crucible_live_test.py.",
    )
    parser.add_argument(
        "--sandbox-root",
        type=Path,
        default=None,
        help=(
            "Optional candidate Sandbox root (e.g. /workspaces/monster-game-3903a04f319b4a43). "
            "Must match the verified Monster Studio Sandbox profile identity."
        ),
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=PROFILE,
        help=f"Expected non-primary Sandbox profile name (default: {PROFILE!r}).",
    )
    parser.add_argument(
        "--studio-file",
        type=Path,
        default=None,
        help="Optional path to studio_v*.py for read-only AST inspection of mn_secret.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Output machine-readable JSON to stdout (still strictly read-only).",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    cwd = Path.cwd()

    # 1. Verify Monster Studio Sandbox profile identity (live worker or offline registry)
    try:
        verified = resolve_verified_sandbox(
            port=args.port,
            sandbox_root_arg=args.sandbox_root,
            profile_name=args.profile,
        )
    except Stop as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr)
        return 3

    sandbox_root: Path = verified["root"]
    items_path = sandbox_root / TARGET_REL_ITEMS_H

    if not items_path.is_file():
        print(
            f"[ERROR] Target file not found inside verified Sandbox: {items_path}",
            file=sys.stderr,
        )
        return 2

    if not ensure_contained_in_sandbox(sandbox_root, items_path):
        print(
            f"[BLOCKED] Symlink/path traversal detected: {items_path} resolves outside {sandbox_root}",
            file=sys.stderr,
        )
        return 3

    # 2. Optional read-only AST inspection of studio_v*.py
    studio_path = args.studio_file if args.studio_file else discover_studio_file(cwd)
    studio_info: Optional[Dict[str, Any]] = None
    if studio_path and studio_path.is_file():
        studio_info = inspect_studio_privacy_guard(studio_path.resolve())

    # 3. Analyze src/data/items.h & emulate mn_secret / integrity_source_sensitive
    items_raw = analyze_items_header(items_path)
    secret_info = emulate_mn_secret_scan(
        items_raw["_text"], items_raw["_lines"], studio_info
    )
    const_info = check_constants_header(sandbox_root)

    items_clean = {k: v for k, v in items_raw.items() if not k.startswith("_")}
    verdict = compute_verdict(items_clean, secret_info, studio_info)

    report = {
        "safeguards": {
            "read_only": True,
            "zero_inference_requests": True,
            "profile_verified_sandbox_only": True,
            "studio_restarted": False,
        },
        "sandbox_profile": {
            **{k: v for k, v in verified.items() if k != "root"},
            "root": str(sandbox_root),
        },
        "items_h": items_clean,
        "constants_items_h": const_info,
        "studio_ast": studio_info,
        "mn_secret_emulation": secret_info,
        "verdict": verdict,
    }

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print_human_report(report)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
