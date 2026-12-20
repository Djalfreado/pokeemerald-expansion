#!/usr/bin/env python3
"""
diagnose_item_ability_shield.py
===============================
Standalone, strictly read-only diagnostic script for isolating the
ITEM_ABILITY_SHIELD lookup failure in the Monster Studio Mazora Sandbox.

Safeguards:
  1. STRICTLY READ-ONLY: Never writes, modifies, creates, or deletes any files.
     Never starts Monster Studio or imports studio_v*.py at runtime.
  2. ZERO INFERENCE REQUESTS: Uses Python standard library only; zero network
     imports, zero API calls, zero LLM/NanoGPT requests.
  3. SANDBOX-ONLY RESTRICTION: Verifies that the target ROM root is a Sandbox
     path and enforces strict path containment before reading any game files.

Usage:
  python3 diagnose_item_ability_shield.py
  python3 diagnose_item_ability_shield.py --sandbox-root /path/to/sandbox
  python3 diagnose_item_ability_shield.py --sandbox-root /path/to/sandbox --studio-file studio_v19706.py
  python3 diagnose_item_ability_shield.py --json
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Constants & Safeguard Configuration
# ---------------------------------------------------------------------------

TARGET_ITEM = "ITEM_ABILITY_SHIELD"
TARGET_REL_ITEMS_H = Path("src") / "data" / "items.h"
TARGET_REL_CONSTANTS_H = Path("include") / "constants" / "items.h"

COMMON_SIZE_THRESHOLDS = [
    ("64 KB", 64 * 1024),
    ("128 KB", 128 * 1024),
    ("256 KB", 256 * 1024),
    ("512 KB", 512 * 1024),
    ("1 MB", 1024 * 1024),
    ("2 MB", 2 * 1024 * 1024),
]

# Common heuristic keywords that host-level privacy guards (like mn_secret)
# often flag across text files, causing false positives in Pokemon ROM data.
DEFAULT_SECRET_KEYWORDS = [
    "secret",
    "api_key",
    "apikey",
    "token",
    "password",
    "passwd",
    "bearer",
    "private_key",
    "client_secret",
    "access_key",
]

# Known harmless Pokemon game-data patterns that frequently trip naive
# substring checks for "secret" or "key".
KNOWN_GAME_DATA_FALSE_POSITIVES = re.compile(
    r"(?i)\b("
    r"ITEM_SECRET_POTION|ITEM_SECRET_KEY|ITEM_SECRET_POWER|"
    r"SECRET_BASE|SECRET_POWER|SECRET_POTION|SECRET_KEY|"
    r"Secret\s+Potion|Secret\s+Key|Secret\s+Power|Secret\s+Base|"
    r"ITEM_CARD_KEY|ITEM_LIFT_KEY|ITEM_STORAGE_KEY|ITEM_BASEMENT_KEY|"
    r"ITEM_ROOM_\d+_KEY|ITEM_KEY_STONE|ITEM_MEGA_RING|"
    r"MOVE_SECRET_POWER|MOVE_SECRET_SWORD"
    r")\b"
)


# ---------------------------------------------------------------------------
# Read-Only & Sandbox Enforcement Helpers
# ---------------------------------------------------------------------------

def is_sandbox_path(path: Path) -> bool:
    """Return True only if the resolved path explicitly belongs to a Sandbox."""
    resolved_str = str(path.resolve()).lower()
    parts = [p.lower() for p in path.resolve().parts]
    return any("sandbox" in part for part in parts) or "sandbox" in resolved_str


def ensure_contained_in_sandbox(sandbox_root: Path, target_file: Path) -> bool:
    """Verify target_file resolves strictly inside sandbox_root (no traversal)."""
    try:
        root_res = sandbox_root.resolve(strict=True)
        target_res = target_file.resolve(strict=True)
        target_res.relative_to(root_res)
        return True
    except (OSError, ValueError):
        return False


def discover_sandbox_root(cwd: Path) -> Tuple[Optional[Path], List[Path]]:
    """
    Search conservatively (read-only, max depth 3) for Sandbox directories
    containing src/data/items.h.
    """
    candidates: List[Path] = []
    seen = set()

    def _check_dir(d: Path) -> None:
        try:
            res = d.resolve()
        except OSError:
            return
        if res in seen:
            return
        seen.add(res)
        if is_sandbox_path(res) and (res / TARGET_REL_ITEMS_H).is_file():
            candidates.append(res)

    # Check cwd itself first
    _check_dir(cwd)

    # Shallow walk up to depth 3 (skipping .git, node_modules, __pycache__, .venv)
    skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}
    for root, dirs, _files in os.walk(cwd):
        root_path = Path(root)
        try:
            depth = len(root_path.relative_to(cwd).parts)
        except ValueError:
            depth = 0
        dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".git")]
        if depth > 3:
            dirs[:] = []
            continue
        for d in dirs:
            if "sandbox" in d.lower():
                cand = root_path / d
                _check_dir(cand)
                # Also check one level deeper inside sandbox/ (e.g., sandbox/mazora)
                try:
                    for child in cand.iterdir():
                        if child.is_dir():
                            _check_dir(child)
                except OSError:
                    pass

    candidates.sort(key=lambda p: len(str(p)))
    best = candidates[0] if candidates else None
    return best, candidates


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
    execution) to inspect mn_secret and editor_file definitions and extract
    static string/regex patterns.
    """
    info: Dict[str, Any] = {
        "studio_file": str(studio_path),
        "found_mn_secret": False,
        "mn_secret_line": None,
        "mn_secret_end_line": None,
        "mn_secret_string_literals": [],
        "found_editor_file": False,
        "editor_file_line": None,
        "editor_file_calls_mn_secret": False,
        "parse_error": None,
    }

    try:
        source = studio_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(studio_path))
    except Exception as exc:
        info["parse_error"] = f"{type(exc).__name__}: {exc}"
        return info

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "mn_secret":
                info["found_mn_secret"] = True
                info["mn_secret_line"] = node.lineno
                info["mn_secret_end_line"] = getattr(node, "end_lineno", None)
                literals: List[str] = []
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        val = sub.value.strip()
                        if val and val not in literals and len(val) <= 120:
                            literals.append(val)
                info["mn_secret_string_literals"] = literals

            elif node.name == "editor_file":
                info["found_editor_file"] = True
                info["editor_file_line"] = node.lineno
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call):
                        if isinstance(sub.func, ast.Name) and sub.func.id == "mn_secret":
                            info["editor_file_calls_mn_secret"] = True
                        elif isinstance(sub.func, ast.Attribute) and sub.func.attr == "mn_secret":
                            info["editor_file_calls_mn_secret"] = True

    return info


# ---------------------------------------------------------------------------
# items.h Analysis: Structure, Preprocessor Guards & Secret Heuristic Scan
# ---------------------------------------------------------------------------

def analyze_items_header(items_path: Path) -> Dict[str, Any]:
    """Read src/data/items.h strictly read-only and analyze ITEM_ABILITY_SHIELD."""
    raw_bytes = items_path.read_bytes()
    size_bytes = len(raw_bytes)

    encoding_used = "utf-8"
    decode_warnings: List[str] = []
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        encoding_used = "latin-1 (utf-8 fallback)"
        decode_warnings.append(str(exc))
        text = raw_bytes.decode("latin-1", errors="replace")

    lines = text.splitlines()

    # Check size thresholds
    exceeded_thresholds = [
        label for label, limit in COMMON_SIZE_THRESHOLDS if size_bytes > limit
    ]

    # Track preprocessor stack (#if / #ifdef / #ifndef / #elif / #else / #endif)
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
            # Extract C struct block if this looks like `[ITEM_ABILITY_SHIELD] = {`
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
        "line_count": len(lines),
        "encoding": encoding_used,
        "decode_warnings": decode_warnings,
        "exceeded_thresholds": exceeded_thresholds,
        "preprocessor_line_count": preprocessor_line_count,
        "target_found": len(target_occurrences) > 0,
        "target_occurrences": target_occurrences,
        "_text": text,  # internal only; stripped before JSON output
        "_lines": lines,
    }


def emulate_mn_secret_scan(
    lines: List[str],
    studio_literals: List[str],
) -> Dict[str, Any]:
    """
    Emulate mn_secret-style privacy guard checks across src/data/items.h.
    Uses both default secret-guard keywords (notably 'secret') and any short
    keyword/regex literals discovered via AST inspection of studio_v*.py.
    """
    keywords = list(DEFAULT_SECRET_KEYWORDS)
    # Include plausible short lowercase tokens extracted from studio's mn_secret
    for lit in studio_literals:
        low = lit.lower()
        if 3 <= len(low) <= 24 and re.fullmatch(r"[a-z0-9_]+", low):
            if low not in keywords:
                keywords.append(low)

    keyword_hits: Dict[str, List[Dict[str, Any]]] = {}
    total_hits = 0
    false_positive_game_hits = 0

    for kw in keywords:
        pat = re.compile(re.escape(kw), re.IGNORECASE)
        hits_for_kw: List[Dict[str, Any]] = []
        for idx, line in enumerate(lines, start=1):
            if pat.search(line):
                is_known_game_fp = bool(KNOWN_GAME_DATA_FALSE_POSITIVES.search(line))
                total_hits += 1
                if is_known_game_fp:
                    false_positive_game_hits += 1
                if len(hits_for_kw) < 8:
                    # Redact any suspicious long alphanumeric token just in case
                    safe_snippet = re.sub(
                        r"[A-Za-z0-9_\-]{32,}", "<REDACTED_LONG_TOKEN>", line.strip()
                    )
                    hits_for_kw.append({
                        "line": idx,
                        "known_game_data_false_positive": is_known_game_fp,
                        "snippet": safe_snippet[:120],
                    })
        if hits_for_kw:
            keyword_hits[kw] = hits_for_kw

    secret_triggered = "secret" in keyword_hits
    any_triggered = len(keyword_hits) > 0

    return {
        "keywords_tested": keywords,
        "would_trigger_privacy_block": any_triggered,
        "secret_keyword_triggered": secret_triggered,
        "total_matching_lines": total_hits,
        "known_game_data_false_positive_lines": false_positive_game_hits,
        "sample_hits_by_keyword": keyword_hits,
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
    """Synthesize a clear root-cause verdict from all read-only checks."""
    findings: List[str] = []
    likely_root_cause = "UNKNOWN"

    if not items_info["target_found"]:
        likely_root_cause = "ITEM_NOT_FOUND_IN_ITEMS_H"
        findings.append(
            f"{TARGET_ITEM} was NOT found in {TARGET_REL_ITEMS_H}. "
            "Verify the Sandbox branch/commit includes Gen 9 / Expansion items."
        )
    elif secret_info["secret_keyword_triggered"]:
        likely_root_cause = "MN_SECRET_PRIVACY_GUARD_FALSE_POSITIVE"
        findings.append(
            f"{TARGET_ITEM} IS present and readable in {TARGET_REL_ITEMS_H}, "
            "but the file contains harmless Pokemon strings matching 'secret' "
            "(e.g., Secret Potion / Secret Key / Secret Power). A naive mn_secret "
            "substring guard in editor_file will falsely withhold the entire file."
        )
    elif secret_info["would_trigger_privacy_block"]:
        likely_root_cause = "PRIVACY_GUARD_KEYWORD_FALSE_POSITIVE"
        findings.append(
            f"{TARGET_ITEM} IS present, but privacy-guard keywords "
            f"({', '.join(secret_info['sample_hits_by_keyword'].keys())}) "
            "matched game-data lines in items.h."
        )
    else:
        likely_root_cause = "NO_PRIVACY_OR_ACCESS_BLOCK_DETECTED"
        findings.append(
            f"{TARGET_ITEM} is readable and no default mn_secret triggers matched."
        )

    if items_info["exceeded_thresholds"]:
        findings.append(
            f"File size ({items_info['size_kb']} KB) exceeds common read caps: "
            f"{', '.join(items_info['exceeded_thresholds'])}. Check if editor_file "
            "truncates or rejects large headers."
        )

    has_enclosing_pp = any(
        occ["enclosing_preprocessor"] or occ["has_preprocessor_inside_block"]
        for occ in items_info["target_occurrences"]
    )
    if has_enclosing_pp:
        findings.append(
            f"{TARGET_ITEM} is inside or contains C preprocessor (#) directives, "
            "which can break naive regex/brace parsers that do not strip #if blocks."
        )

    if studio_info and studio_info.get("found_mn_secret"):
        if studio_info.get("editor_file_calls_mn_secret"):
            findings.append(
                f"AST inspection confirmed {Path(studio_info['studio_file']).name} "
                f"defines mn_secret (line {studio_info['mn_secret_line']}) and calls "
                f"it from editor_file (line {studio_info['editor_file_line']})."
            )
        else:
            findings.append(
                f"AST inspection found mn_secret (line {studio_info['mn_secret_line']}) "
                f"in {Path(studio_info['studio_file']).name}."
            )

    return {
        "likely_root_cause": likely_root_cause,
        "findings": findings,
    }


def print_human_report(report: Dict[str, Any]) -> None:
    """Print a clean, readable terminal diagnostic report."""
    sep = "=" * 72
    print(sep)
    print("  MONSTER STUDIO DIAGNOSTIC: ITEM_ABILITY_SHIELD (READ-ONLY / SANDBOX)")
    print(sep)
    print("Safeguards:")
    print("  [OK] Mode:            STRICTLY READ-ONLY (0 file writes, 0 mutations)")
    print("  [OK] Inference:       DISABLED (0 network / NanoGPT / LLM calls)")
    print("  [OK] Studio Process:  NOT STARTED (AST-only inspection if present)")
    print(f"  [OK] Sandbox Root:    {report['sandbox_root']}")
    print()

    items = report["items_h"]
    print("-" * 72)
    print("1. PATH ACCESSIBILITY & FILE SIZE (src/data/items.h)")
    print("-" * 72)
    print(f"  Path:                 {items['path']}")
    print(f"  Size:                 {items['size_bytes']:,} bytes ({items['size_kb']} KB)")
    print(f"  Lines:                {items['line_count']:,}")
    print(f"  Encoding:             {items['encoding']}")
    print(f"  Preprocessor (#):     {items['preprocessor_line_count']:,} directive lines")
    if items["exceeded_thresholds"]:
        print(f"  [WARN] Exceeds caps:  {', '.join(items['exceeded_thresholds'])}")
    else:
        print("  [PASS] File size:     Within standard 64 KB cap")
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
    print("3. mn_secret PRIVACY GUARD EMULATION & AST CHECK")
    print("-" * 72)
    studio = report.get("studio_ast")
    if studio:
        print(f"  Studio file:          {studio['studio_file']}")
        print(f"  Found mn_secret:      {studio['found_mn_secret']} (line {studio['mn_secret_line']})")
        print(f"  Found editor_file:    {studio['found_editor_file']} (line {studio['editor_file_line']})")
        print(f"  editor_file->secret:  {studio['editor_file_calls_mn_secret']}")
        if studio.get("parse_error"):
            print(f"  [WARN] AST error:     {studio['parse_error']}")
    else:
        print("  [INFO] No studio_v*.py found in current directory (using default mn_secret rules).")

    sec = report["mn_secret_emulation"]
    status = "[BLOCKED / FALSE POSITIVE]" if sec["would_trigger_privacy_block"] else "[PASS]"
    print(f"  Privacy Guard Check:  {status}")
    print(f"  'secret' triggered:   {sec['secret_keyword_triggered']}")
    print(f"  Total matching lines: {sec['total_matching_lines']}")
    print(f"  Known game-data FPs:  {sec['known_game_data_false_positive_lines']}")
    for kw, hits in sec["sample_hits_by_keyword"].items():
        print(f"    Keyword '{kw}' (showing up to {len(hits)} sample lines):")
        for h in hits[:4]:
            fp_tag = " [GAME-DATA FP]" if h["known_game_data_false_positive"] else ""
            print(f"      L{h['line']}{fp_tag}: {h['snippet']}")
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
            "lookup failures in Monster Studio (zero inference, zero writes)."
        )
    )
    parser.add_argument(
        "--sandbox-root",
        type=Path,
        default=None,
        help="Path to the Mazora Sandbox ROM root (must be a Sandbox path).",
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

    # 1. Resolve & strictly validate Sandbox root
    if args.sandbox_root is not None:
        sandbox_root = args.sandbox_root.expanduser()
        if not sandbox_root.is_dir():
            print(
                f"[ERROR] Sandbox root does not exist or is not a directory: {sandbox_root}",
                file=sys.stderr,
            )
            return 2
        if not is_sandbox_path(sandbox_root):
            print(
                "[BLOCKED] Sandbox-only restriction violated!\n"
                f"  Refusing to inspect non-Sandbox path: {sandbox_root.resolve()}\n"
                "  Pass a directory whose path explicitly contains 'sandbox'.",
                file=sys.stderr,
            )
            return 3
    else:
        sandbox_root, candidates = discover_sandbox_root(cwd)
        if sandbox_root is None:
            print(
                "[ERROR] Could not auto-detect a Sandbox directory containing "
                f"{TARGET_REL_ITEMS_H} under {cwd}.\n"
                "  Re-run with: python3 diagnose_item_ability_shield.py "
                "--sandbox-root <path-to-sandbox>",
                file=sys.stderr,
            )
            return 2

    sandbox_root = sandbox_root.resolve()
    items_path = sandbox_root / TARGET_REL_ITEMS_H

    if not items_path.is_file():
        print(
            f"[ERROR] Target file not found inside Sandbox: {items_path}",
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

    # 3. Analyze src/data/items.h & emulate mn_secret
    items_raw = analyze_items_header(items_path)
    studio_literals = (
        studio_info.get("mn_secret_string_literals", []) if studio_info else []
    )
    secret_info = emulate_mn_secret_scan(items_raw["_lines"], studio_literals)
    const_info = check_constants_header(sandbox_root)

    # Strip internal buffers before building report
    items_clean = {k: v for k, v in items_raw.items() if not k.startswith("_")}
    verdict = compute_verdict(items_clean, secret_info, studio_info)

    report = {
        "safeguards": {
            "read_only": True,
            "zero_inference_requests": True,
            "sandbox_only": True,
            "studio_restarted": False,
        },
        "sandbox_root": str(sandbox_root),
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
